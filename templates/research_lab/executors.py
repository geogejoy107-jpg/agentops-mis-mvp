"""Production executor contracts for local processes, OpenSSH, and Slurm.

Commands are always argv sequences and never evaluated through a local shell.
Remote actions use an allowlisted wrapper/scheduler interface.  Credential
values are deliberately absent; only secret-provider reference IDs are legal.
"""

from __future__ import annotations

import hashlib
import ctypes
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Protocol, Sequence

from .contracts import CoreRefs, ResearchError, canonical_hash, require_sha256
from .observability import redact_nested
from .trust import CoreReceiptVerifier, reject_untrusted_payload, require_core_receipt

_SAFE_ATOM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}$")
_SAFE_REMOTE_PATH = re.compile(r"^/[A-Za-z0-9._/-]+$")
_SECRET_REF = re.compile(r"^(?:mis-secret|keychain|vault)://[A-Za-z0-9][A-Za-z0-9._/-]{0,255}$")
_SENSITIVE = re.compile(r"(?:token|secret|password|passwd|api[_-]?key|private[_-]?key)", re.I)
_DANGEROUS_ENV = re.compile(r"^(?:LD_|DYLD_|PYTHONPATH$|PYTHONHOME$|BASH_ENV$|ENV$|PROMPT_COMMAND$)", re.I)
_MACHO_IMAGE_MAGICS = frozenset({
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
})


@dataclass(frozen=True, slots=True)
class LocalProcessIdentity:
    """Kernel-observed identity used to fence PID reuse and restart adoption."""

    pid: int
    ppid: int
    pgid: int
    session_id: int
    start_identity: str
    argv_hash: str
    argv_tail_hash: str
    executable_path: str
    executable_sha256: str
    executable_device: int
    executable_inode: int
    boot_id: str | None = None

    def public_snapshot(self) -> Mapping[str, Any]:
        return {
            "pid": self.pid,
            "ppid": self.ppid,
            "pgid": self.pgid,
            "session_id": self.session_id,
            "process_start_identity": self.start_identity,
            "argv_hash": self.argv_hash,
            "argv_tail_hash": self.argv_tail_hash,
            "executable_path": self.executable_path,
            "executable_sha256": self.executable_sha256,
            "executable_device": self.executable_device,
            "executable_inode": self.executable_inode,
            "boot_id": self.boot_id,
        }


def _linux_process_identity(pid: int) -> LocalProcessIdentity:
    proc = Path("/proc") / str(pid)
    try:
        stat_path = proc / "stat"
        stat_parts = stat_path.read_text(encoding="utf-8").rsplit(") ", 1)[1].split()
        argv = tuple(
            value.decode("utf-8", errors="surrogateescape")
            for value in (proc / "cmdline").read_bytes().split(b"\0")
            if value
        )
        executable = (proc / "exe").resolve(strict=True)
        executable_stat = executable.stat()
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(
            encoding="ascii"
        ).strip()
        confirmed_parts = stat_path.read_text(encoding="utf-8").rsplit(") ", 1)[1].split()
    except (OSError, IndexError, UnicodeError) as exc:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel process identity could not be read",
        ) from exc
    if not argv or not re.fullmatch(r"[0-9a-fA-F-]{16,64}", boot_id):
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel process identity is incomplete",
        )
    # Fields after the closing comm parenthesis begin with state (field 3).
    ppid, pgid, session_id, start_ticks = (
        int(stat_parts[1]), int(stat_parts[2]), int(stat_parts[3]), int(stat_parts[19])
    )
    confirmed = (
        int(confirmed_parts[1]), int(confirmed_parts[2]),
        int(confirmed_parts[3]), int(confirmed_parts[19]),
    )
    if confirmed != (ppid, pgid, session_id, start_ticks):
        raise ResearchError(
            "research.process_identity_unstable",
            "kernel process identity changed while it was captured",
        )
    return LocalProcessIdentity(
        pid=pid, ppid=ppid, pgid=pgid, session_id=session_id,
        start_identity=f"linux:{boot_id}:{start_ticks}",
        argv_hash=canonical_hash(list(_safe_argv(argv))),
        argv_tail_hash=canonical_hash(list(_safe_argv(argv))[1:]),
        executable_path=str(executable),
        executable_sha256=_sha256_file(executable),
        executable_device=int(executable_stat.st_dev),
        executable_inode=int(executable_stat.st_ino),
        boot_id=boot_id.lower(),
    )


def _darwin_process_identity(pid: int) -> LocalProcessIdentity:
    # proc_bsdinfo is a stable public libproc ABI; the trailing start timeval
    # is the PID-reuse fence. argv comes from KERN_PROCARGS2 rather than `ps`.
    class ProcBsdInfo(ctypes.Structure):
        _fields_ = [
            ("pbi_flags", ctypes.c_uint32), ("pbi_status", ctypes.c_uint32),
            ("pbi_xstatus", ctypes.c_uint32), ("pbi_pid", ctypes.c_uint32),
            ("pbi_ppid", ctypes.c_uint32), ("pbi_uid", ctypes.c_uint32),
            ("pbi_gid", ctypes.c_uint32), ("pbi_ruid", ctypes.c_uint32),
            ("pbi_rgid", ctypes.c_uint32), ("pbi_svuid", ctypes.c_uint32),
            ("pbi_svgid", ctypes.c_uint32), ("rfu_1", ctypes.c_uint32),
            ("pbi_comm", ctypes.c_char * 16), ("pbi_name", ctypes.c_char * 32),
            ("pbi_nfiles", ctypes.c_uint32), ("pbi_pgid", ctypes.c_uint32),
            ("pbi_pjobc", ctypes.c_uint32), ("e_tdev", ctypes.c_uint32),
            ("e_tpgid", ctypes.c_uint32), ("pbi_nice", ctypes.c_int32),
            ("pbi_start_tvsec", ctypes.c_uint64),
            ("pbi_start_tvusec", ctypes.c_uint64),
        ]

    libc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    info = ProcBsdInfo()
    read_size = libc.proc_pidinfo(
        pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)
    )
    path_buffer = ctypes.create_string_buffer(4096)
    path_size = libc.proc_pidpath(pid, path_buffer, len(path_buffer))
    if read_size != ctypes.sizeof(info) or path_size <= 0:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel process identity could not be read",
        )
    executable = Path(os.fsdecode(path_buffer.value)).resolve(strict=True)
    executable_stat = executable.stat()
    try:
        session_id = os.getsid(pid)
    except OSError as exc:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel process session could not be read",
        ) from exc
    # CTL_KERN=1, KERN_PROCARGS2=49. Start with ARG_MAX and fail closed.
    sysctl = ctypes.CDLL(None, use_errno=True).sysctl
    mib = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t(max(4096, os.sysconf("SC_ARG_MAX")))
    buffer = ctypes.create_string_buffer(size.value)
    if sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel process argv could not be read",
        )
    raw = buffer.raw[: size.value]
    argc = struct.unpack("=i", raw[:4])[0]
    cursor = 4
    executable_arg, _, remainder = raw[cursor:].partition(b"\0")
    cursor += len(executable_arg) + 1
    while cursor < len(raw) and raw[cursor] == 0:
        cursor += 1
    argv: list[str] = []
    while cursor < len(raw) and len(argv) < argc:
        value, separator, tail = raw[cursor:].partition(b"\0")
        if not separator:
            break
        argv.append(value.decode("utf-8", errors="surrogateescape"))
        cursor = len(raw) - len(tail)
    if argc <= 0 or len(argv) != argc:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel process argv is incomplete",
        )
    confirmed = ProcBsdInfo()
    confirmed_size = libc.proc_pidinfo(
        pid, 3, 0, ctypes.byref(confirmed), ctypes.sizeof(confirmed)
    )
    identity_anchor = (
        int(info.pbi_pid), int(info.pbi_ppid), int(info.pbi_pgid), session_id,
        int(info.pbi_start_tvsec), int(info.pbi_start_tvusec),
    )
    confirmed_anchor = (
        int(confirmed.pbi_pid), int(confirmed.pbi_ppid), int(confirmed.pbi_pgid),
        session_id, int(confirmed.pbi_start_tvsec),
        int(confirmed.pbi_start_tvusec),
    )
    try:
        confirmed_session_id = os.getsid(pid)
    except OSError as exc:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel process session changed during identity capture",
        ) from exc
    confirmed_anchor = (
        confirmed_anchor[0], confirmed_anchor[1], confirmed_anchor[2],
        confirmed_session_id, confirmed_anchor[4], confirmed_anchor[5],
    )
    if confirmed_size != ctypes.sizeof(confirmed) or confirmed_anchor != identity_anchor:
        raise ResearchError(
            "research.process_identity_unstable",
            "kernel process identity changed while it was captured",
        )
    boot_uuid_size = ctypes.c_size_t(0)
    libc_system = ctypes.CDLL(None, use_errno=True)
    if libc_system.sysctlbyname(
        b"kern.bootsessionuuid", None, ctypes.byref(boot_uuid_size), None, 0
    ) != 0 or boot_uuid_size.value <= 1:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel boot session identity could not be read",
        )
    boot_uuid_buffer = ctypes.create_string_buffer(boot_uuid_size.value)
    if libc_system.sysctlbyname(
        b"kern.bootsessionuuid", boot_uuid_buffer,
        ctypes.byref(boot_uuid_size), None, 0,
    ) != 0:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel boot session identity could not be read",
        )
    boot_uuid = boot_uuid_buffer.value.decode("ascii").lower()
    if re.fullmatch(r"[0-9a-f-]{16,64}", boot_uuid) is None:
        raise ResearchError(
            "research.process_identity_unavailable",
            "kernel boot session identity is invalid",
        )
    return LocalProcessIdentity(
        pid=pid, ppid=int(info.pbi_ppid), pgid=int(info.pbi_pgid),
        session_id=session_id,
        start_identity=(f"darwin:{boot_uuid}:{int(info.pbi_start_tvsec)}:"
                        f"{int(info.pbi_start_tvusec)}"),
        argv_hash=canonical_hash(list(_safe_argv(argv))),
        argv_tail_hash=canonical_hash(list(_safe_argv(argv))[1:]),
        executable_path=str(executable), executable_sha256=_sha256_file(executable),
        executable_device=int(executable_stat.st_dev),
        executable_inode=int(executable_stat.st_ino), boot_id=boot_uuid,
    )


def local_process_identity(pid: int) -> LocalProcessIdentity:
    if not isinstance(pid, int) or pid <= 1:
        raise ResearchError("research.process_identity_invalid", "process PID is invalid")
    if sys.platform.startswith("linux"):
        return _linux_process_identity(pid)
    if sys.platform == "darwin":
        return _darwin_process_identity(pid)
    raise ResearchError(
        "research.process_identity_unsupported",
        "local process adoption is unsupported on this operating system",
    )


def _capture_expected_process_identity(
    process: subprocess.Popen[bytes],
    *,
    expected_argv_hash: str,
    expected_argv_tail_hash: str,
    expected_executable_sha256: str,
    timeout_seconds: float = 2.0,
) -> LocalProcessIdentity:
    deadline = time.monotonic() + timeout_seconds
    last_error: ResearchError | None = None
    while time.monotonic() < deadline and process.poll() is None:
        try:
            identity = local_process_identity(process.pid)
        except ResearchError as exc:
            last_error = exc
        else:
            if (
                (
                    identity.argv_hash == expected_argv_hash
                    or identity.argv_tail_hash == expected_argv_tail_hash
                )
                and identity.executable_sha256 == expected_executable_sha256
            ):
                return identity
        time.sleep(0.005)
    raise ResearchError(
        "research.process_identity_mismatch",
        "approved process identity was not observed after launch",
    ) from last_error


def _safe_argv(argv: Sequence[str]) -> tuple[str, ...]:
    if not argv or any(not isinstance(part, str) or not part or "\x00" in part or "\n" in part or "\r" in part for part in argv):
        raise ResearchError("research.unsafe_command", "command must be a non-empty control-character-free argv")
    if any(_SENSITIVE.search(part.split("=", 1)[0].lstrip("-")) and "=" in part for part in argv):
        raise ResearchError("research.secret_literal", "command cannot contain inline secret values")
    return tuple(argv)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _runtime_executable_image(executable_path: Path) -> Path:
    """Resolve the kernel runtime image for framework-style executables."""

    if sys.platform == "darwin":
        candidates = [
            Path(
                "/Library/Developer/CommandLineTools/Library/Frameworks/"
                "Python3.framework/Versions/3.9/Resources/Python.app/"
                "Contents/MacOS/Python"
            ) if executable_path == Path("/usr/bin/python3") else Path("/missing"),
        ]
        if len(executable_path.parents) > 1:
            candidates.insert(
                0,
                executable_path.parents[1]
                / "Resources/Python.app/Contents/MacOS/Python",
            )
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve(strict=True)
        if "python" in executable_path.name.lower():
            try:
                with executable_path.open("rb") as handle:
                    executable_magic = handle.read(4)
            except OSError:
                executable_magic = b""
            if executable_magic in _MACHO_IMAGE_MAGICS:
                # Standalone CPython distributions (including uv-managed
                # builds) are native Mach-O images rather than Framework
                # launchers.  Pin that exact resolved image; the caller still
                # binds its SHA-256, device and inode and compares them with
                # the kernel-observed process identity after launch.
                return executable_path
            raise ResearchError(
                "research.executable_untrusted",
                "Python framework runtime image could not be pinned",
            )
    return executable_path


def _redact_literals(value: Any, literals: Sequence[str]) -> Any:
    value = redact_nested(value)
    if isinstance(value, Mapping):
        return {str(key): _redact_literals(child, literals) for key, child in value.items()}
    if isinstance(value, list):
        return [_redact_literals(child, literals) for child in value]
    if isinstance(value, str):
        for literal in literals:
            if literal:
                value = value.replace(literal, "[REDACTED]")
    return value


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    attempt_id: str
    argv: tuple[str, ...]
    workdir: Path
    environment: Mapping[str, str]
    timeout_seconds: float
    heartbeat_seconds: float = 5.0
    max_memory_bytes: int | None = None
    max_cpu_seconds: int | None = None
    tool_id: str = "research_lab.tool.local_execute"
    prepared_action_id: str = ""
    approval_id: str = ""
    admission_receipt_hash: str = ""

    def __post_init__(self) -> None:
        _safe_argv(self.argv)
        if not self.workdir.is_absolute() or not self.workdir.is_dir():
            raise ResearchError("research.invalid_workdir", "workdir must be an existing absolute directory")
        if self.timeout_seconds <= 0 or self.heartbeat_seconds <= 0:
            raise ResearchError("research.invalid_timeout", "timeouts must be positive")
        if any(_SENSITIVE.search(key) for key in self.environment):
            raise ResearchError("research.secret_literal", "environment must use secret-provider references")
        if any(not isinstance(key, str) or not isinstance(value, str) for key, value in self.environment.items()):
            raise ResearchError("research.invalid_environment", "environment must map strings to strings")
        if any(_DANGEROUS_ENV.search(key) for key in self.environment):
            raise ResearchError("research.unsafe_environment", "dynamic-loader and interpreter environment overrides are forbidden")
        reject_untrusted_payload(self.environment, path="execution.environment")
        if self.admission_receipt_hash:
            require_sha256(self.admission_receipt_hash, "admission_receipt_hash")


class ExecutionAuthorityPort(Protocol):
    def authorize_execute_once(self, *, refs: CoreRefs, tool_id: str, prepared_action_id: str, approval_id: str, request_hash: str) -> Mapping[str, Any]: ...

    def authorize_and_reserve_local_execution(self, *, refs: CoreRefs, attempt_id: str, tool_id: str, prepared_action_id: str, approval_id: str, request_hash: str, spec: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def claim_local_execution_spawn(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, owner_lease_expires_at: str) -> Mapping[str, Any]: ...

    def bind_local_process_identity(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, identity: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def bind_local_output_identity(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, output_identity: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def bind_local_launcher_identity(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, identity: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def bind_local_supervisor_authority(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, supervisor_id: str, supervisor_epoch: str, key_id: str, key_fingerprint_sha256: str, capability_hash: str) -> Mapping[str, Any]: ...

    def mark_local_launcher_release_intent(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str) -> Mapping[str, Any]: ...

    def get_local_execution(self, *, refs: CoreRefs, execution_id: str) -> Mapping[str, Any] | None: ...

    def list_expired_local_executions(self, *, limit: int = 100) -> tuple[Mapping[str, Any], ...]: ...

    def get_expired_local_execution_for_attempt(self, *, refs: CoreRefs, attempt_id: str) -> Mapping[str, Any]: ...

    def get_open_local_execution_for_attempt(self, *, refs: CoreRefs, attempt_id: str) -> Mapping[str, Any]: ...

    def authorize_and_request_local_execution_cancel(self, *, refs: CoreRefs, attempt_id: str, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]: ...

    def verify_local_execution_cancel_intent(self, *, refs: CoreRefs, attempt_id: str, execution_id: str, intent_version: int, cancel_request_hash: str, prepared_action_id: str, approval_id: str, authorization_receipt_hash: str) -> Mapping[str, Any]: ...

    def get_local_recovery_observation(self, *, refs: CoreRefs, execution_id: str, observation_id: str) -> Mapping[str, Any] | None: ...

    def record_local_recovery_observation(self, *, refs: CoreRefs, execution_id: str, observed_version: int, probe_outcome: str, decision: str, detail_code: str, expected_identity_hash: str | None = None, observed_identity_hash: str | None = None) -> Mapping[str, Any]: ...

    def request_local_execution_cancel(self, *, refs: CoreRefs, execution_id: str, expected_version: int, cancel_request_hash: str) -> Mapping[str, Any]: ...

    def claim_local_execution_cancel(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str) -> Mapping[str, Any]: ...

    def reclaim_local_execution_owner(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, owner_lease_expires_at: str, observed_identity: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def heartbeat_local_execution_owner(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, owner_lease_expires_at: str, observed_identity: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def quarantine_expired_local_spawn(self, *, refs: CoreRefs, execution_id: str, expected_version: int) -> Mapping[str, Any]: ...

    def reclaim_expired_local_spawn_owner(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, owner_lease_expires_at: str, observed_identity: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def reclaim_and_bind_expired_local_spawn_target(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, owner_lease_expires_at: str, observed_identity: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def finalize_execution_authorization(self, *, refs: CoreRefs, execution_lease_id: str, request_hash: str, outcome: str, provider_side_effect_id: str, result_summary: str) -> None: ...

    def finalize_local_execution(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, request_hash: str, terminal_state: str, provider_side_effect_id: str, result_summary: str, terminal_receipt: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def consume_local_supervisor_terminal_envelope(self, *, refs: CoreRefs, envelope: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def fail_local_execution_before_bind(self, *, refs: CoreRefs, execution_id: str, expected_version: int, owner_token: str, request_hash: str, provider_side_effect_id: str, result_summary: str) -> Mapping[str, Any]: ...


class SecretResolver(Protocol):
    def resolve_for_process(self, *, secret_ref: str, target_id: str) -> Mapping[str, str]: ...


def _verify_authorization(receipt: Mapping[str, Any], *, trust: CoreReceiptVerifier, refs: CoreRefs, request_hash: str, tool_id: str, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
    receipt = require_core_receipt(receipt, trust=trust, purpose="research.execution-authorization/v1", bindings={**{field: getattr(refs, field) for field in refs.__dataclass_fields__}, "request_hash": request_hash, "tool_id": tool_id, "prepared_action_id": prepared_action_id, "approval_id": approval_id})
    if (
        receipt.get("decision") != "allow"
        or receipt.get("executed_once") is not True
    ):
        raise ResearchError("research.execution_not_authorized", "Core PreparedAction/Approval execute-once readback does not bind the exact request")
    return receipt


@dataclass(frozen=True, slots=True)
class ExecutionPolicy:
    workspace_id: str
    workspace_root: Path
    executable_allowlist: tuple[str, ...]
    tool_allowlist: tuple[str, ...]
    untrusted_code: bool = True
    redaction_values: tuple[str, ...] = ()
    trusted_executable_roots: tuple[Path, ...] = (Path("/usr/bin"), Path("/bin"), Path("/usr/local/bin"), Path("/opt/homebrew/bin"), Path("/opt/homebrew/opt"), Path("/opt/homebrew/Cellar"))

    def validate(self, request: ExecutionRequest) -> Mapping[str, Any]:
        root = self.workspace_root.resolve(strict=True)
        workdir = request.workdir.resolve(strict=True)
        if workdir != root and root not in workdir.parents:
            raise ResearchError("research.workdir_outside_workspace", "workdir escapes governed workspace root")
        requested_executable = Path(request.argv[0])
        if not requested_executable.is_absolute():
            raise ResearchError("research.executable_path_required", "executable must be an exact absolute path")
        lexical_executable = Path(os.path.abspath(requested_executable))
        executable_path = requested_executable.resolve(strict=True)
        if not executable_path.is_file():
            raise ResearchError("research.executable_untrusted", "executable must resolve to a regular file")
        trusted_roots = tuple(path.resolve(strict=True) for path in self.trusted_executable_roots if path.exists())
        lexical_trusted_roots = tuple(Path(os.path.abspath(path)) for path in self.trusted_executable_roots if path.exists())
        lexical_allowed = lexical_executable == root or root in lexical_executable.parents or any(lexical_executable == trusted or trusted in lexical_executable.parents for trusted in lexical_trusted_roots)
        resolved_allowed = executable_path == root or root in executable_path.parents or any(executable_path == trusted or trusted in executable_path.parents for trusted in trusted_roots)
        if not lexical_allowed or not resolved_allowed:
            raise ResearchError("research.executable_untrusted", "executable is outside the workspace and trusted system roots")
        if (
            sys.platform == "darwin"
            and (executable_path == root or root in executable_path.parents)
        ):
            raise ResearchError(
                "research.executable_untrusted",
                "macOS local execution requires an immutable trusted-root executable",
            )
        if sys.platform == "darwin":
            current = executable_path
            while True:
                stat_value = current.stat()
                if (
                    stat_value.st_uid != 0
                    or stat_value.st_mode & 0o022
                    or os.access(current, os.W_OK)
                ):
                    raise ResearchError(
                        "research.executable_untrusted",
                        "macOS executable ancestry must be root-owned and non-writable",
                    )
                if current == current.parent:
                    break
                current = current.parent
        executable = executable_path.name
        if executable not in self.executable_allowlist or request.tool_id not in self.tool_allowlist:
            raise ResearchError("research.command_not_allowlisted", "tool or executable is not allowlisted")
        if executable in {"sh", "bash", "zsh", "dash", "fish", "cmd", "powershell", "pwsh"}:
            raise ResearchError("research.shell_trampoline_forbidden", "shell trampoline execution is forbidden")
        if self.untrusted_code and any(part in {"-c", "-m"} for part in request.argv[1:]):
            raise ResearchError("research.untrusted_dynamic_code", "dynamic interpreter code is forbidden for untrusted workspaces")
        runtime_executable_path = _runtime_executable_image(executable_path)
        runtime_executable_stat = runtime_executable_path.stat()
        return {
            "workspace_id": self.workspace_id, "workspace_root": str(root),
            "executable": executable, "executable_path": str(executable_path),
            "executable_sha256": _sha256_file(executable_path),
            "runtime_executable_path": str(runtime_executable_path),
            "runtime_executable_sha256": _sha256_file(runtime_executable_path),
            "runtime_executable_device": int(runtime_executable_stat.st_dev),
            "runtime_executable_inode": int(runtime_executable_stat.st_ino),
            "tool_id": request.tool_id,
        }

    def redact_file(self, path: Path) -> None:
        if not self.redaction_values:
            return
        raw = path.read_bytes()
        for value in self.redaction_values:
            if value:
                raw = raw.replace(value.encode("utf-8"), b"[REDACTED]")
        path.write_bytes(raw)


class LocalProcessExecutor:
    """Process-group executor with heartbeat, cancellation, limits and adoption."""

    def __init__(self, authority: ExecutionAuthorityPort, policy: ExecutionPolicy, trust: CoreReceiptVerifier, *, refs: CoreRefs) -> None:
        self._authority = authority
        self._policy = policy
        self._trust = trust
        self._refs = refs
        if refs.workspace_id != policy.workspace_id:
            raise ResearchError("research.core_scope_invalid", "executor policy and Core refs use different workspaces")

    def run(
        self,
        request: ExecutionRequest,
        *,
        output_dir: Path,
        heartbeat: Callable[[Mapping[str, Any]], None],
        cancelled: Callable[[], bool] = lambda: False,
    ) -> Mapping[str, Any]:
        policy_snapshot = self._policy.validate(request)
        workdir = request.workdir.resolve(strict=True)
        workdir_descriptor = os.open(
            workdir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        )
        workdir_stat = os.fstat(workdir_descriptor)
        output_path = Path(os.path.abspath(output_dir))
        if output_path.parent != workdir or output_path.name in {"", ".", ".."}:
            os.close(workdir_descriptor)
            raise ResearchError(
                "research.unsafe_output_dir",
                "executor output directory must be one new direct child of workdir",
            )
        launch_environment = {
            "PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C",
            **dict(request.environment),
        }
        prepared_request = {
            "core_refs": {field: getattr(self._refs, field) for field in self._refs.__dataclass_fields__},
            "attempt_id": request.attempt_id,
            "argv": list(request.argv),
            "resolved_executable_path": policy_snapshot["executable_path"],
            "resolved_executable_sha256": policy_snapshot["executable_sha256"],
            "runtime_executable_path": policy_snapshot[
                "runtime_executable_path"
            ],
            "runtime_executable_sha256": policy_snapshot[
                "runtime_executable_sha256"
            ],
            "runtime_executable_device": policy_snapshot[
                "runtime_executable_device"
            ],
            "runtime_executable_inode": policy_snapshot[
                "runtime_executable_inode"
            ],
            "workdir": str(workdir),
            "workdir_device": int(workdir_stat.st_dev),
            "workdir_inode": int(workdir_stat.st_ino),
            "output_dir_name": output_path.name,
            "environment_value_hashes": {key: canonical_hash({"value": value}) for key, value in sorted(launch_environment.items())},
            "timeout_seconds": request.timeout_seconds,
            "heartbeat_seconds": request.heartbeat_seconds,
            "max_memory_bytes": request.max_memory_bytes,
            "max_cpu_seconds": request.max_cpu_seconds,
            "tool_id": request.tool_id,
            "admission_receipt_hash": request.admission_receipt_hash,
        }
        request_hash = canonical_hash(prepared_request)
        output_dir = output_path
        stdout_path = output_dir / "stdout.log"
        stderr_path = output_dir / "stderr.log"
        try:
            reserved = self._authority.authorize_and_reserve_local_execution(
                refs=self._refs, attempt_id=request.attempt_id, tool_id=request.tool_id,
                prepared_action_id=request.prepared_action_id,
                approval_id=request.approval_id, request_hash=request_hash,
                spec={
                "argv_hash": canonical_hash(list(request.argv)),
                "runtime_argv_hash": canonical_hash([
                    policy_snapshot["runtime_executable_path"],
                    *request.argv[1:],
                ]),
                "argv_tail_hash": canonical_hash(list(request.argv[1:])),
                "executable_sha256": policy_snapshot[
                    "runtime_executable_sha256"
                ],
                "executable_path": policy_snapshot["runtime_executable_path"],
                "executable_device": policy_snapshot[
                    "runtime_executable_device"
                ],
                "executable_inode": policy_snapshot[
                    "runtime_executable_inode"
                ],
                "workdir": {
                    "path": prepared_request["workdir"],
                    "device": prepared_request["workdir_device"],
                    "inode": prepared_request["workdir_inode"],
                },
                "workdir_hash": canonical_hash({
                    "path": prepared_request["workdir"],
                    "device": prepared_request["workdir_device"],
                    "inode": prepared_request["workdir_inode"],
                }),
                "output_dir_name": output_path.name,
                "environment_value_hashes": prepared_request["environment_value_hashes"],
                "timeout_seconds": request.timeout_seconds,
                "heartbeat_seconds": request.heartbeat_seconds,
                "max_memory_bytes": request.max_memory_bytes,
                "max_cpu_seconds": request.max_cpu_seconds,
                "admission_receipt_hash": request.admission_receipt_hash,
                },
            )
        except Exception:
            os.close(workdir_descriptor)
            raise
        authorization = dict(reserved["authorization"])
        execution = dict(reserved["execution"])
        try:
            _verify_authorization(authorization, trust=self._trust, refs=self._refs, request_hash=request_hash, tool_id=request.tool_id, prepared_action_id=request.prepared_action_id, approval_id=request.approval_id)
        except Exception:
            os.close(workdir_descriptor)
            raise
        execution_id = str(execution["execution_id"])
        owner_token = "local_supervisor_" + canonical_hash({
            "execution_id": execution_id, "pid": os.getpid(),
            "monotonic_ns": time.monotonic_ns(),
        })[:24]
        try:
            claim = self._authority.claim_local_execution_spawn(
                refs=self._refs, execution_id=execution_id,
                expected_version=int(execution["version"]), owner_token=owner_token,
                owner_lease_expires_at=(
                    datetime.now(timezone.utc)
                    + timedelta(seconds=max(request.timeout_seconds + 30, 60))
                ).isoformat().replace("+00:00", "Z"),
            )
        except Exception:
            os.close(workdir_descriptor)
            raise
        started = time.monotonic()
        output_descriptor = stdout_descriptor = stderr_descriptor = None
        try:
            os.mkdir(output_path.name, mode=0o700, dir_fd=workdir_descriptor)
            output_descriptor = os.open(
                output_path.name,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=workdir_descriptor,
            )
            log_flags = (
                os.O_WRONLY | os.O_CREAT | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
            )
            stdout_descriptor = os.open(
                "stdout.log", log_flags, 0o600, dir_fd=output_descriptor,
            )
            stderr_descriptor = os.open(
                "stderr.log", log_flags, 0o600, dir_fd=output_descriptor,
            )
            output_stat = os.fstat(output_descriptor)
            stdout_stat = os.fstat(stdout_descriptor)
            stderr_stat = os.fstat(stderr_descriptor)
            output_bound = self._authority.bind_local_output_identity(
                refs=self._refs, execution_id=execution_id,
                expected_version=int(claim["version"]), owner_token=owner_token,
                output_identity={
                    "device": int(output_stat.st_dev),
                    "inode": int(output_stat.st_ino),
                    "stdout": {
                        "device": int(stdout_stat.st_dev),
                        "inode": int(stdout_stat.st_ino),
                        "mode": int(stdout_stat.st_mode),
                        "nlink": int(stdout_stat.st_nlink),
                    },
                    "stderr": {
                        "device": int(stderr_stat.st_dev),
                        "inode": int(stderr_stat.st_ino),
                        "mode": int(stderr_stat.st_mode),
                        "nlink": int(stderr_stat.st_nlink),
                    },
                },
            )
        except Exception:
            for descriptor in (
                stdout_descriptor, stderr_descriptor, output_descriptor,
                workdir_descriptor,
            ):
                if descriptor is not None:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
            self._authority.fail_local_execution_before_bind(
                refs=self._refs, execution_id=execution_id,
                expected_version=int(
                    output_bound["version"]
                    if "output_bound" in locals() else claim["version"]
                ), owner_token=owner_token,
                request_hash=request_hash,
                provider_side_effect_id="local_output_failed_" + request.attempt_id,
                result_summary="local output creation failed before process spawn",
            )
            raise

        with os.fdopen(stdout_descriptor, "wb") as stdout_handle, os.fdopen(
            stderr_descriptor, "wb",
        ) as stderr_handle:
            stdout_descriptor = stderr_descriptor = None
            launch_pipe_read, launch_pipe_write = os.pipe()
            os.set_inheritable(launch_pipe_read, True)
            launch_environment["AGENTOPS_LOCAL_LAUNCH_FD"] = str(launch_pipe_read)
            launch_argv: Sequence[str] = (
                sys.executable, "-I",
                str(Path(__file__).with_name("_local_exec_launcher.py")),
            )
            launcher_entry = Path(sys.executable).resolve(strict=True)
            launcher_runtime = _runtime_executable_image(launcher_entry)
            try:
                process = subprocess.Popen(
                    launch_argv,
                    cwd=workdir,
                    env=launch_environment,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout_handle,
                    stderr=stderr_handle,
                    start_new_session=os.name == "posix",
                    close_fds=True,
                    pass_fds=(launch_pipe_read,) if launch_pipe_read is not None else (),
                )
                launcher_identity = _capture_expected_process_identity(
                    process,
                    expected_argv_hash=canonical_hash(list(launch_argv)),
                    expected_argv_tail_hash=canonical_hash(list(launch_argv[1:])),
                    expected_executable_sha256=_sha256_file(launcher_runtime),
                )
                launcher_bound = self._authority.bind_local_launcher_identity(
                    refs=self._refs, execution_id=execution_id,
                    expected_version=int(output_bound["version"]),
                    owner_token=owner_token,
                    identity=launcher_identity.public_snapshot(),
                )
                release_intent = self._authority.mark_local_launcher_release_intent(
                    refs=self._refs, execution_id=execution_id,
                    expected_version=int(launcher_bound["version"]),
                    owner_token=owner_token,
                )
                os.close(launch_pipe_read)
                launch_pipe_read = None
                contract = json.dumps({
                    "argv": [policy_snapshot["executable_path"], *request.argv[1:]],
                    "max_memory_bytes": request.max_memory_bytes,
                    "max_cpu_seconds": request.max_cpu_seconds,
                    "executable_sha256": policy_snapshot["executable_sha256"],
                    "workdir_device": int(workdir_stat.st_dev),
                    "workdir_inode": int(workdir_stat.st_ino),
                }, sort_keys=True, separators=(",", ":")).encode("utf-8")
                os.write(launch_pipe_write, contract)
                os.close(launch_pipe_write)
                launch_pipe_write = None
            except Exception as launch_error:
                termination_error: Exception | None = None
                try:
                    if "process" in locals() and process.poll() is None:
                        self._terminate_group(process, expected_pgid=process.pid)
                except Exception as exc:
                    termination_error = exc
                finally:
                    for descriptor in (launch_pipe_read, launch_pipe_write):
                        if descriptor is not None:
                            try:
                                os.close(descriptor)
                            except OSError:
                                pass
                    os.close(output_descriptor)
                    os.close(workdir_descriptor)
                if termination_error is not None:
                    # Keep the durable spawn claim open for a trusted recovery
                    # supervisor; termination was not proven and must not be
                    # rewritten as a harmless pre-bind failure.
                    raise termination_error from launch_error
                if "release_intent" in locals():
                    raise ResearchError(
                        "research.local_execution_uncertain",
                        "local launch release may have been observed; reconcile the open execution",
                    ) from launch_error
                self._authority.fail_local_execution_before_bind(
                    refs=self._refs, execution_id=execution_id,
                    expected_version=int(
                        release_intent["version"]
                        if "release_intent" in locals() else
                        launcher_bound["version"]
                        if "launcher_bound" in locals() else output_bound["version"]
                    ), owner_token=owner_token,
                    request_hash=request_hash,
                    provider_side_effect_id="local_spawn_failed_" + request.attempt_id,
                    result_summary="local process creation failed before identity bind",
                )
                raise
            try:
                process_identity = _capture_expected_process_identity(
                    process,
                    expected_argv_hash=canonical_hash([
                        policy_snapshot["executable_path"], *request.argv[1:]
                    ]),
                    expected_argv_tail_hash=canonical_hash(list(request.argv[1:])),
                    expected_executable_sha256=policy_snapshot[
                        "runtime_executable_sha256"
                    ],
                )
                bound = self._authority.bind_local_process_identity(
                    refs=self._refs, execution_id=execution_id,
                    expected_version=int(release_intent["version"]), owner_token=owner_token,
                    identity=process_identity.public_snapshot(),
                )
            except Exception as identity_error:
                termination_error = None
                try:
                    self._terminate_group(process, expected_pgid=process.pid)
                except Exception as exc:
                    termination_error = exc
                finally:
                    os.close(output_descriptor)
                    os.close(workdir_descriptor)
                if termination_error is not None:
                    raise termination_error from identity_error
                # The launch contract was released.  Even if the process is
                # now gone, user code may already have produced a side effect.
                # Keep the exact authorization and spawn ledger open for a
                # trusted recovery/reconcile worker; a pre-bind failure would
                # be false terminal evidence.
                raise ResearchError(
                    "research.local_execution_uncertain",
                    "released local process identity was not observed; reconcile the open execution",
                ) from identity_error
            try:
                return self._supervise_bound_process(
                    request=request, process=process,
                    process_identity=process_identity, bound=bound,
                    owner_token=owner_token, execution_id=execution_id,
                    request_hash=request_hash, authorization=authorization,
                    policy_snapshot=policy_snapshot, started=started,
                    stdout_path=stdout_path, stderr_path=stderr_path,
                    heartbeat=heartbeat, cancelled=cancelled,
                )
            except Exception:
                self._terminate_group(process, expected_pgid=process_identity.pgid)
                current = self._authority.get_local_execution(
                    refs=self._refs, execution_id=execution_id,
                )
                if (
                    current is not None
                    and current.get("owner_token") == owner_token
                    and current.get("state") in {
                        "running", "cancel_requested", "terminating",
                    }
                ):
                    try:
                        self._authority.finalize_local_execution(
                            refs=self._refs, execution_id=execution_id,
                            expected_version=int(current["version"]),
                            owner_token=owner_token, request_hash=request_hash,
                            terminal_state="failed",
                            provider_side_effect_id=(
                                "local_supervision_failed_" + request.attempt_id
                            ),
                            result_summary=(
                                "local supervision failed after identity bind"
                            ),
                            terminal_receipt={
                                "execution_id": execution_id,
                                "execution_version": int(current["version"]) + 1,
                                "request_hash": request_hash,
                                "state": "failed",
                                "provider_side_effect_id": (
                                    "local_supervision_failed_"
                                    + request.attempt_id
                                ),
                                "result_summary": (
                                    "local supervision failed after identity bind"
                                ),
                                "observed_identity_hash": canonical_hash(
                                    process_identity.public_snapshot()
                                ),
                                "pgid": process_identity.pgid,
                                "return_code": (
                                    process.returncode
                                    if isinstance(process.returncode, int) else -1
                                ),
                                "process_group_gone": True,
                                "termination_reason": "supervision_failure",
                                "stdout": {
                                    "path": stdout_path.name,
                                    "sha256": _sha256_file(stdout_path),
                                    "size_bytes": stdout_path.stat().st_size,
                                },
                                "stderr": {
                                    "path": stderr_path.name,
                                    "sha256": _sha256_file(stderr_path),
                                    "size_bytes": stderr_path.stat().st_size,
                                },
                            },
                        )
                    except Exception:
                        # Preserve the initiating exception.  A durable ledger
                        # still exposes any unresolved reconciliation state.
                        pass
                raise
            finally:
                os.close(output_descriptor)
                os.close(workdir_descriptor)

    def _supervise_bound_process(
        self,
        *,
        request: ExecutionRequest,
        process: subprocess.Popen[bytes],
        process_identity: LocalProcessIdentity,
        bound: Mapping[str, Any],
        owner_token: str,
        execution_id: str,
        request_hash: str,
        authorization: Mapping[str, Any],
        policy_snapshot: Mapping[str, Any],
        started: float,
        stdout_path: Path,
        stderr_path: Path,
        heartbeat: Callable[[Mapping[str, Any]], None],
        cancelled: Callable[[], bool],
    ) -> Mapping[str, Any]:
        current_version = int(bound["version"])
        pid_receipt = {
            "attempt_id": request.attempt_id, "execution_id": execution_id,
            "execution_version": current_version,
            **process_identity.public_snapshot(),
            "started_monotonic_ms": int(started * 1000),
        }
        heartbeat({**pid_receipt, "elapsed_ms": 0, "state": "running"})
        last_heartbeat = 0.0
        terminal = "failed"
        while process.poll() is None:
            elapsed = time.monotonic() - started
            current = self._authority.get_local_execution(
                refs=self._refs, execution_id=execution_id,
            )
            if current is None:
                raise ResearchError(
                    "research.local_execution_not_found",
                    "bound local execution disappeared during supervision",
                )
            current_version = int(current["version"])
            if cancelled() and current.get("state") == "running":
                current = self._authority.request_local_execution_cancel(
                    refs=self._refs, execution_id=execution_id,
                    expected_version=current_version,
                    cancel_request_hash=canonical_hash({
                        "execution_id": execution_id,
                        "source": "local_callback",
                    }),
                )
                current_version = int(current["version"])
            if current.get("state") == "cancel_requested":
                self._assert_bound_process_identity(process_identity)
                current = self._authority.claim_local_execution_cancel(
                    refs=self._refs, execution_id=execution_id,
                    expected_version=current_version, owner_token=owner_token,
                )
                current_version = int(current["version"])
                self._terminate_group(
                    process, expected_pgid=process_identity.pgid,
                )
                terminal = "cancelled"
                break
            if elapsed >= request.timeout_seconds:
                self._assert_bound_process_identity(process_identity)
                self._terminate_group(
                    process, expected_pgid=process_identity.pgid,
                )
                terminal = "timed_out"
                break
            if elapsed - last_heartbeat >= request.heartbeat_seconds:
                if process.poll() is not None:
                    break
                try:
                    self._assert_bound_process_identity(process_identity)
                except ResearchError as identity_error:
                    try:
                        process.wait(timeout=0.05)
                        break
                    except subprocess.TimeoutExpired:
                        raise identity_error
                current = self._authority.heartbeat_local_execution_owner(
                    refs=self._refs, execution_id=execution_id,
                    expected_version=current_version, owner_token=owner_token,
                    owner_lease_expires_at=(
                        datetime.now(timezone.utc)
                        + timedelta(seconds=max(request.heartbeat_seconds * 3, 30))
                    ).isoformat().replace("+00:00", "Z"),
                    observed_identity=process_identity.public_snapshot(),
                )
                current_version = int(current["version"])
                heartbeat({
                    **pid_receipt, "elapsed_ms": int(elapsed * 1000),
                    "state": "running", "execution_version": current_version,
                })
                last_heartbeat = elapsed
            time.sleep(min(0.1, request.heartbeat_seconds))
        return_code = process.wait(timeout=5)
        if terminal == "failed":
            if self._process_group_exists(process_identity.pgid):
                self._terminate_group(
                    process, expected_pgid=process_identity.pgid,
                )
                terminal = "failed"
            else:
                terminal = "completed" if return_code == 0 else "failed"
        self._policy.redact_file(stdout_path)
        self._policy.redact_file(stderr_path)
        receipt = {
            **pid_receipt,
            "observed_identity_hash": canonical_hash(
                process_identity.public_snapshot()
            ),
            "executor": "local",
            "operation": "cancel" if terminal == "cancelled" else "collect",
            "state": terminal,
            "return_code": return_code,
            "process_group_gone": True,
            "termination_reason": (
                "clean_exit" if terminal == "completed"
                else "cancel_request" if terminal == "cancelled"
                else "timeout" if terminal == "timed_out"
                else "nonzero_exit"
            ),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "stdout": {
                "path": stdout_path.name, "sha256": _sha256_file(stdout_path),
                "size_bytes": stdout_path.stat().st_size,
            },
            "stderr": {
                "path": stderr_path.name, "sha256": _sha256_file(stderr_path),
                "size_bytes": stderr_path.stat().st_size,
            },
            "authorization_receipt_hash": authorization["receipt_hash"],
            "admission_receipt_hash": request.admission_receipt_hash,
            "request_hash": request_hash,
            "policy_snapshot_hash": canonical_hash(policy_snapshot),
        }
        terminal_receipt = {
            **receipt, "execution_version": current_version + 1,
            "provider_side_effect_id": "local_process_" + request.attempt_id,
            "result_summary": (
                f"local process terminal state {terminal} "
                f"return_code={return_code}"
            ),
        }
        finalized = self._authority.finalize_local_execution(
            refs=self._refs, execution_id=execution_id,
            expected_version=current_version, owner_token=owner_token,
            request_hash=request_hash, terminal_state=terminal,
            provider_side_effect_id="local_process_" + request.attempt_id,
            result_summary=(
                f"local process terminal state {terminal} "
                f"return_code={return_code}"
            ),
            terminal_receipt=terminal_receipt,
        )
        stored = finalized.get("terminal_receipt") or terminal_receipt
        return {**stored, "receipt_hash": canonical_hash(stored)}

    @staticmethod
    def _assert_bound_process_identity(expected: LocalProcessIdentity) -> None:
        observed = local_process_identity(expected.pid)
        if observed.public_snapshot() != expected.public_snapshot():
            raise ResearchError(
                "research.local_process_identity_mismatch",
                "local process identity changed before a signal operation",
            )

    @staticmethod
    def _process_group_exists(pgid: int) -> bool:
        if os.name != "posix":
            return False
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @staticmethod
    def _terminate_group(
        process: subprocess.Popen[bytes], *, expected_pgid: int | None = None,
    ) -> None:
        pgid = expected_pgid
        try:
            if os.name == "posix":
                pgid = pgid or os.getpgid(process.pid)
                os.killpg(pgid, signal.SIGTERM)
            else:
                process.terminate()
        except ProcessLookupError:
            return
        except PermissionError as exc:
            raise ResearchError("research.process_cancel_denied", "process group could not be cancelled") from exc
        if os.name != "posix":
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            return
        assert pgid is not None
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and LocalProcessExecutor._process_group_exists(pgid):
            time.sleep(0.01)
        if LocalProcessExecutor._process_group_exists(pgid):
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                raise ResearchError(
                    "research.process_cancel_denied",
                    "process group SIGKILL escalation was denied",
                ) from exc
        kill_deadline = time.monotonic() + 1.0
        while time.monotonic() < kill_deadline and LocalProcessExecutor._process_group_exists(pgid):
            time.sleep(0.01)
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired as exc:
            raise ResearchError(
                "research.process_cancel_unconfirmed",
                "process leader did not exit after group termination",
            ) from exc
        if LocalProcessExecutor._process_group_exists(pgid):
            raise ResearchError(
                "research.process_cancel_unconfirmed",
                "process group remained alive after SIGKILL",
            )

    @staticmethod
    def adopt(*, attempt_id: str, pid: int, expected_argv_hash: str, expected_argv_tail_hash: str, expected_executable_sha256: str, expected_process_start_identity: str, expected_pgid: int, expected_session_id: int, expected_executable_device: int, expected_executable_inode: int) -> Mapping[str, Any]:
        require_sha256(expected_argv_hash, "expected_argv_hash")
        require_sha256(expected_argv_tail_hash, "expected_argv_tail_hash")
        require_sha256(expected_executable_sha256, "expected_executable_sha256")
        try:
            observed = local_process_identity(pid)
        except ResearchError:
            observed = None
        adopted = observed is not None and (
            observed.argv_hash == expected_argv_hash
            and observed.argv_tail_hash == expected_argv_tail_hash
            and observed.executable_sha256 == expected_executable_sha256
            and observed.start_identity == expected_process_start_identity
            and observed.pgid == expected_pgid
            and observed.session_id == expected_session_id
            and observed.executable_device == expected_executable_device
            and observed.executable_inode == expected_executable_inode
        )
        receipt = {
            "attempt_id": attempt_id, "pid": pid,
            "state": "running" if adopted else "remote_unknown",
            "expected_argv_hash": expected_argv_hash,
            "observed_argv_hash": observed.argv_hash if observed else None,
            "observed_executable_sha256": (
                observed.executable_sha256 if observed else None
            ),
            "process_start_identity": (
                observed.start_identity if observed else None
            ),
            "observed_identity_hash": (
                canonical_hash(observed.public_snapshot()) if observed else None
            ),
            "adopted": adopted,
        }
        return {**receipt, "receipt_hash": canonical_hash(receipt)}


class CommandRunner(Protocol):
    def run(self, argv: Sequence[str], *, timeout_seconds: float, stdin_bytes: bytes | None = None, environment: Mapping[str, str] | None = None) -> Mapping[str, Any]: ...


@dataclass(frozen=True, slots=True)
class SSHComputeTarget:
    target_id: str
    host: str
    user: str
    remote_root: str
    host_key_file: str
    secret_ref: str
    port: int = 22
    wrapper: str = "research-lab-wrapper"
    allow_private_network: bool = False
    target_registration_receipt_hash: str = ""
    target_registration_receipt: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        for field, value in (("host", self.host), ("user", self.user), ("wrapper", self.wrapper)):
            if not _SAFE_ATOM.fullmatch(value):
                raise ResearchError("research.invalid_ssh_target", f"{field} contains unsafe characters")
        if not _SAFE_REMOTE_PATH.fullmatch(self.remote_root) or ".." in PurePosixPath(self.remote_root).parts:
            raise ResearchError("research.invalid_ssh_target", "remote_root must be an absolute safe path")
        if not self.host_key_file or "\n" in self.host_key_file or "\x00" in self.host_key_file:
            raise ResearchError("research.invalid_ssh_target", "host_key_file reference is required")
        if not Path(self.host_key_file).is_absolute() or any(character.isspace() for character in self.host_key_file):
            raise ResearchError("research.invalid_ssh_target", "host_key_file must be an absolute whitespace-free reference")
        if not _SECRET_REF.fullmatch(self.secret_ref):
            raise ResearchError("research.invalid_secret_ref", "SSH credentials must be a governed secret reference")
        if not 1 <= self.port <= 65535:
            raise ResearchError("research.invalid_ssh_target", "SSH port is invalid")
        if self.allow_private_network:
            require_sha256(self.target_registration_receipt_hash, "target_registration_receipt_hash")

    def public_snapshot(self) -> Mapping[str, Any]:
        return {"target_id": self.target_id, "host": self.host, "user": self.user, "remote_root": self.remote_root, "port": self.port, "wrapper": self.wrapper, "host_key_file_configured": True, "secret_ref_scheme": self.secret_ref.split(":", 1)[0], "allow_private_network": self.allow_private_network, "target_registration_receipt_hash": self.target_registration_receipt_hash or None}

    def registration_snapshot(self) -> Mapping[str, Any]:
        return {key: value for key, value in self.public_snapshot().items() if key != "target_registration_receipt_hash"}


class SSHExecutor:
    def __init__(self, runner: CommandRunner, *, secret_resolver: SecretResolver, authority: ExecutionAuthorityPort, trust: CoreReceiptVerifier, refs: CoreRefs, dns_resolver: Callable[[str, int], Sequence[str]] | None = None) -> None:
        self._runner = runner
        self._secret_resolver = secret_resolver
        self._authority = authority
        self._trust = trust
        self._refs = refs
        self._workspace_id = refs.workspace_id
        self._dns_resolver = dns_resolver or self._resolve_addresses

    @staticmethod
    def _resolve_addresses(host: str, port: int) -> tuple[str, ...]:
        try:
            return tuple(sorted({item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}))
        except socket.gaierror as exc:
            raise ResearchError("research.ssh_dns_unverified", "SSH hostname could not be resolved") from exc

    def _validate_addresses(self, target: SSHComputeTarget, addresses: Sequence[str]) -> tuple[str, ...]:
        import ipaddress
        if not addresses:
            raise ResearchError("research.ssh_dns_unverified", "SSH target requires DNS resolution evidence")
        normalized = []
        private = False
        for raw in addresses:
            try:
                address = ipaddress.ip_address(raw)
            except ValueError as exc:
                raise ResearchError("research.ssh_dns_invalid", "SSH resolver returned an invalid address") from exc
            blocked = address.is_private or address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified or address.is_reserved
            private = private or blocked
            normalized.append(str(address))
        if private:
            if not target.allow_private_network or not target.target_registration_receipt:
                raise ResearchError("research.ssh_private_target_denied", "private SSH targets require an exact governed target registration receipt")
            verified = require_core_receipt(target.target_registration_receipt, trust=self._trust, purpose="research.ssh-target-registration/v1", bindings={"target_snapshot_hash": canonical_hash(target.registration_snapshot()), "decision": "allow", "workspace_id": self._workspace_id})
            if verified["receipt_hash"] != target.target_registration_receipt_hash:
                raise ResearchError("research.ssh_private_target_denied", "private SSH target registration hash mismatched")
        return tuple(sorted(set(normalized)))

    @staticmethod
    def _base(target: SSHComputeTarget, resolved_address: str) -> tuple[str, ...]:
        return ("ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", f"HostKeyAlias={target.host}", "-o", f"UserKnownHostsFile={target.host_key_file}", "-p", str(target.port), f"{target.user}@{resolved_address}", "--", target.wrapper)

    def action(self, *, target: SSHComputeTarget, operation: str, attempt_id: str, admission_receipt_hash: str, payload: Mapping[str, Any] | None = None, timeout_seconds: float = 30, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        if operation not in {"submit", "status", "logs", "cancel", "reconcile", "collect", "resume"}:
            raise ResearchError("research.invalid_ssh_operation", "SSH wrapper operation is not allowlisted")
        if _SAFE_ATOM.fullmatch(attempt_id) is None:
            raise ResearchError(
                "research.invalid_ssh_operation", "SSH attempt id is invalid",
            )
        require_sha256(admission_receipt_hash, "admission_receipt_hash")
        resolved_addresses = self._validate_addresses(target, self._dns_resolver(target.host, target.port))
        selected_address = resolved_addresses[0]
        request = {"core_refs": {field: getattr(self._refs, field) for field in self._refs.__dataclass_fields__}, "attempt_id": attempt_id, "remote_root": target.remote_root, "operation": operation, "payload": dict(payload or {}), "admission_receipt_hash": admission_receipt_hash, "target_snapshot_hash": canonical_hash(target.public_snapshot()), "resolved_addresses": list(resolved_addresses), "selected_address": selected_address, "timeout_seconds": timeout_seconds}
        request_hash = canonical_hash(request)
        authorization = self._authority.authorize_execute_once(refs=self._refs, tool_id="research_lab.tool.ssh_execute", prepared_action_id=prepared_action_id, approval_id=approval_id, request_hash=request_hash)
        verified_authorization = _verify_authorization(authorization, trust=self._trust, refs=self._refs, request_hash=request_hash, tool_id="research_lab.tool.ssh_execute", prepared_action_id=prepared_action_id, approval_id=approval_id)
        closed = False
        try:
            wire_request = {**request, "authorization_receipt_hash": authorization["receipt_hash"], "core_authorization": dict(authorization)}
            encoded = json.dumps(wire_request, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            wire_request_hash = canonical_hash(wire_request)
            secret_env = dict(self._secret_resolver.resolve_for_process(secret_ref=target.secret_ref, target_id=target.target_id))
            if not secret_env or any(not isinstance(k, str) or not isinstance(v, str) or _DANGEROUS_ENV.search(k) for k, v in secret_env.items()):
                raise ResearchError("research.secret_resolution_invalid", "secret resolver returned an unsafe process environment")
            if set(secret_env) - {"SSH_AUTH_SOCK"} or not str(secret_env.get("SSH_AUTH_SOCK", "")).startswith("/"):
                raise ResearchError("research.secret_resolution_invalid", "SSH secrets must remain in an agent/socket reference, never plaintext environment variables")
            result = self._runner.run((*self._base(target, selected_address), operation, "--request-stdin"), timeout_seconds=timeout_seconds, stdin_bytes=encoded, environment=secret_env)
            if result.get("available") is False:
                receipt = {"executor": "ssh", "attempt_id": attempt_id, "state": "unavailable", "target": target.public_snapshot(), "resolved_addresses": list(resolved_addresses), "operation": operation, "request_hash": request_hash, "authorization_receipt_hash": authorization["receipt_hash"], "admission_receipt_hash": admission_receipt_hash, "reason_code": result.get("reason_code", "ssh_unavailable")}
                value = {**receipt, "receipt_hash": canonical_hash(receipt)}
                outcome = "failed"
            else:
                if not isinstance(result.get("remote_receipt"), Mapping):
                    raise ResearchError("research.ssh_receipt_invalid", "remote wrapper did not return a structured receipt")
                remote = dict(result["remote_receipt"])
                if remote.get("attempt_id") != attempt_id or remote.get("operation") != operation or remote.get("request_hash") != wire_request_hash or remote.get("authorization_receipt_hash") != authorization["receipt_hash"] or remote.get("target_snapshot_hash") != request["target_snapshot_hash"]:
                    raise ResearchError("research.ssh_receipt_invalid", "remote receipt does not match requested action")
                remote_hash = str(remote.pop("receipt_hash", ""))
                if not re.fullmatch(r"[0-9a-f]{64}", remote_hash) or remote_hash != canonical_hash(remote) or operation in {"collect", "logs"} and (not remote.get("artifact_id") or not re.fullmatch(r"[0-9a-f]{64}", str(remote.get("artifact_sha256") or ""))):
                    raise ResearchError("research.ssh_receipt_invalid", "remote receipt or transferred Artifact integrity is missing")
                remote = dict(_redact_literals(remote, tuple(secret_env.values())))
                remote["upstream_receipt_hash"] = remote_hash
                receipt = {"executor": "ssh", "attempt_id": attempt_id, "state": remote.get("state"), "admission_receipt_hash": admission_receipt_hash, "target_snapshot_hash": canonical_hash(target.public_snapshot()), "resolved_addresses": list(resolved_addresses), "operation": operation, "remote_receipt": remote, "log_cursor": remote.get("log_cursor"), "remote_pid": remote.get("pid"), "scheduler_job_id": remote.get("job_id"), "authorization_receipt_hash": authorization["receipt_hash"], "request_hash": request_hash}
                value = {**receipt, "receipt_hash": canonical_hash(receipt)}
                outcome = "completed"
            self._authority.finalize_execution_authorization(
                refs=self._refs,
                execution_lease_id=verified_authorization["execution_lease_id"],
                request_hash=request_hash, outcome=outcome,
                provider_side_effect_id="ssh_" + attempt_id,
                result_summary=f"SSH {operation} closed with state {value['state']}",
            )
            closed = True
            return value
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            # Delivery may have reached the remote provider.  Keep the
            # execute-once lease open as an explicit uncertain/reconcile gate.
            raise ResearchError(
                "research.ssh_execution_uncertain",
                "SSH delivery timed out; reconcile the existing authorization",
            ) from exc
        except Exception:
            if not closed:
                closed = True
                try:
                    self._authority.finalize_execution_authorization(
                        refs=self._refs,
                        execution_lease_id=verified_authorization["execution_lease_id"],
                        request_hash=request_hash, outcome="failed",
                        provider_side_effect_id="ssh_failed_" + attempt_id,
                        result_summary=f"SSH {operation} failed before verified closure",
                    )
                except Exception:
                    pass
            raise


@dataclass(frozen=True, slots=True)
class SlurmRequest:
    attempt_id: str
    script_path: str
    partition: str
    gpus: int
    cpus: int
    memory_mib: int
    time_limit: str
    array: str | None = None

    def __post_init__(self) -> None:
        for value in (self.attempt_id, self.script_path, self.partition, self.time_limit):
            if not _SAFE_ATOM.fullmatch(value) or ".." in value:
                raise ResearchError("research.invalid_slurm_request", "Slurm request contains unsafe values")
        if min(self.gpus, self.cpus, self.memory_mib) < 0 or self.cpus < 1 or self.memory_mib < 1:
            raise ResearchError("research.invalid_slurm_request", "Slurm resources are invalid")
        if self.array is not None and not re.fullmatch(r"\d+(?:-\d+)?(?:%\d+)?", self.array):
            raise ResearchError("research.invalid_slurm_request", "Slurm array expression is invalid")


class SlurmExecutor:
    def __init__(self, runner: CommandRunner, *, authority: ExecutionAuthorityPort, trust: CoreReceiptVerifier, refs: CoreRefs, redaction_values: Sequence[str] = ()) -> None:
        self._runner = runner
        self._authority = authority
        self._trust = trust
        self._refs = refs
        self._workspace_id = refs.workspace_id
        self._redaction_values = tuple(redaction_values)

    def _authorize(self, *, operation: str, request: Mapping[str, Any], prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        request_hash = canonical_hash({"core_refs": {field: getattr(self._refs, field) for field in self._refs.__dataclass_fields__}, "operation": operation, **dict(request)})
        receipt = self._authority.authorize_execute_once(refs=self._refs, tool_id="research_lab.tool.slurm_execute", prepared_action_id=prepared_action_id, approval_id=approval_id, request_hash=request_hash)
        return _verify_authorization(receipt, trust=self._trust, refs=self._refs, request_hash=request_hash, tool_id="research_lab.tool.slurm_execute", prepared_action_id=prepared_action_id, approval_id=approval_id)

    def _close_authorization(
        self, authorization: Mapping[str, Any], *, operation: str,
        outcome: str, side_effect_id: str, summary: str,
    ) -> None:
        self._authority.finalize_execution_authorization(
            refs=self._refs,
            execution_lease_id=str(authorization["execution_lease_id"]),
            request_hash=str(authorization["request_hash"]), outcome=outcome,
            provider_side_effect_id=side_effect_id,
            result_summary=f"Slurm {operation}: {summary}",
        )

    def _run_authorized(
        self, authorization: Mapping[str, Any], *, operation: str,
        argv: Sequence[str], timeout_seconds: float,
    ) -> Mapping[str, Any]:
        try:
            return self._runner.run(tuple(argv), timeout_seconds=timeout_seconds)
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            # The scheduler may have accepted the request.  An executing lease
            # is the durable uncertainty fence; do not claim deterministic
            # failure and permit a duplicate submission.
            raise ResearchError(
                "research.slurm_execution_uncertain",
                "scheduler delivery timed out; reconcile the open authorization",
            ) from exc
        except Exception:
            self._close_authorization(
                authorization, operation=operation, outcome="failed",
                side_effect_id=(
                    "slurm_runner_failed_"
                    + str(authorization["request_hash"])[:24]
                ),
                summary="scheduler command raised before verified closure",
            )
            raise

    def submit(self, request: SlurmRequest, *, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        authorization = self._authorize(operation="submit", request={field: getattr(request, field) for field in request.__dataclass_fields__}, prepared_action_id=prepared_action_id, approval_id=approval_id)
        argv = ["sbatch", "--parsable", "--export", "NONE", "--job-name", request.attempt_id, "--partition", request.partition, "--cpus-per-task", str(request.cpus), "--mem", str(request.memory_mib), "--time", request.time_limit]
        if request.gpus:
            argv.extend(("--gpus", str(request.gpus)))
        if request.array:
            argv.extend(("--array", request.array))
        argv.append(request.script_path)
        result = self._run_authorized(
            authorization, operation="submit", argv=argv, timeout_seconds=30,
        )
        if result.get("available") is False:
            receipt = {"executor": "slurm", "state": "unavailable", "reason_code": result.get("reason_code", "slurm_unavailable")}
            self._close_authorization(
                authorization, operation="submit", outcome="failed",
                side_effect_id="slurm_submit_failed_" + request.attempt_id,
                summary="scheduler unavailable",
            )
            return {**receipt, "receipt_hash": canonical_hash(receipt)}
        job_id = str(result.get("stdout", "")).strip().split(";", 1)[0]
        if not re.fullmatch(r"\d+", job_id):
            self._close_authorization(
                authorization, operation="submit", outcome="failed",
                side_effect_id="slurm_submit_invalid_" + request.attempt_id,
                summary="scheduler job id was not verified",
            )
            raise ResearchError("research.slurm_receipt_invalid", "sbatch did not return a scheduler job id")
        resource_request = {field: getattr(request, field) for field in request.__dataclass_fields__}
        receipt = {"executor": "slurm", "operation": "submit", "state": "submitted", "attempt_id": request.attempt_id, "scheduler_job_id": job_id, "resource_request_hash": canonical_hash(resource_request), "request_hash": authorization["request_hash"], "authorization_receipt_hash": authorization["receipt_hash"]}
        self._close_authorization(
            authorization, operation="submit", outcome="completed",
            side_effect_id="slurm_job_" + job_id,
            summary=f"submitted job {job_id}",
        )
        return {**receipt, "receipt_hash": canonical_hash(receipt)}

    def status(self, job_id: str, *, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        if not re.fullmatch(r"\d+(?:_\d+)?", job_id):
            raise ResearchError("research.invalid_slurm_job", "scheduler job id is invalid")
        authorization = self._authorize(operation="status", request={"scheduler_job_id": job_id}, prepared_action_id=prepared_action_id, approval_id=approval_id)
        result = self._run_authorized(
            authorization, operation="status",
            argv=("sacct", "-n", "-P", "-j", job_id,
                  "--format=JobIDRaw,State,ExitCode,Elapsed"),
            timeout_seconds=30,
        )
        if result.get("available") is False:
            receipt = {"executor": "slurm", "operation": "status", "scheduler_job_id": job_id, "state": "unavailable", "authorization_receipt_hash": authorization["receipt_hash"], "request_hash": authorization["request_hash"]}
            self._close_authorization(
                authorization, operation="status", outcome="failed",
                side_effect_id="slurm_status_failed_" + job_id,
                summary="scheduler unavailable",
            )
            return {**receipt, "receipt_hash": canonical_hash(receipt)}
        if result.get("return_code", 0) != 0:
            self._close_authorization(
                authorization, operation="status", outcome="failed",
                side_effect_id="slurm_status_failed_" + job_id,
                summary="scheduler status command failed",
            )
            raise ResearchError("research.slurm_status_unconfirmed", "Slurm status command failed")
        rows = []
        for raw in str(result.get("stdout", "")).splitlines():
            fields = raw.strip().split("|")
            allowed_states = {"PENDING", "CONFIGURING", "RUNNING", "COMPLETING", "COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "PREEMPTED", "NODE_FAIL", "OUT_OF_MEMORY", "BOOT_FAIL", "DEADLINE"}
            normalized_state = fields[1].removesuffix("+") if len(fields) == 4 else ""
            if len(fields) != 4 or not re.fullmatch(r"\d+(?:_\d+)?", fields[0]) or normalized_state not in allowed_states or not re.fullmatch(r"\d+:\d+", fields[2]):
                self._close_authorization(
                    authorization, operation="status", outcome="failed",
                    side_effect_id="slurm_status_invalid_" + job_id,
                    summary="scheduler status schema was invalid",
                )
                raise ResearchError("research.slurm_status_unconfirmed", "Slurm status output is not the exact structured schema")
            if fields[0] == job_id:
                rows.append({"job_id": fields[0], "state": normalized_state, "exit_code": fields[2], "elapsed": fields[3]})
        if len(rows) != 1:
            self._close_authorization(
                authorization, operation="status", outcome="failed",
                side_effect_id="slurm_status_invalid_" + job_id,
                summary="scheduler status did not contain one exact job",
            )
            raise ResearchError("research.slurm_status_unconfirmed", "Slurm status must contain exactly one requested job row")
        receipt = {"executor": "slurm", "operation": "status", "scheduler_job_id": job_id, "available": True, "scheduler_state": rows[0]["state"], "exit_code": rows[0]["exit_code"], "elapsed": rows[0]["elapsed"], "authorization_receipt_hash": authorization["receipt_hash"], "request_hash": authorization["request_hash"]}
        self._close_authorization(
            authorization, operation="status", outcome="completed",
            side_effect_id="slurm_status_" + job_id,
            summary=f"observed {rows[0]['state']}",
        )
        return {**receipt, "receipt_hash": canonical_hash(receipt)}

    def cancel(self, job_id: str, *, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        if not re.fullmatch(r"\d+(?:_\d+)?", job_id):
            raise ResearchError("research.invalid_slurm_job", "scheduler job id is invalid")
        authorization = self._authorize(operation="cancel", request={"scheduler_job_id": job_id}, prepared_action_id=prepared_action_id, approval_id=approval_id)
        result = self._run_authorized(
            authorization, operation="cancel", argv=("scancel", job_id),
            timeout_seconds=30,
        )
        if result.get("available") is False or result.get("return_code") != 0:
            self._close_authorization(
                authorization, operation="cancel", outcome="failed",
                side_effect_id="slurm_cancel_failed_" + job_id,
                summary="scheduler cancellation command failed",
            )
            raise ResearchError("research.slurm_cancel_unconfirmed", "Slurm cancellation did not complete successfully")
        observed = self._run_authorized(
            authorization, operation="cancel",
            argv=("sacct", "-n", "-P", "-j", job_id,
                  "--format=JobIDRaw,State,ExitCode,Elapsed"),
            timeout_seconds=30,
        )
        rows = [line.strip().split("|") for line in str(observed.get("stdout", "")).splitlines() if line.strip()]
        exact = [row for row in rows if len(row) == 4 and row[0] == job_id]
        if observed.get("return_code", 0) != 0 or len(exact) != 1 or exact[0][1].removesuffix("+") not in {"CANCELLED", "COMPLETED", "FAILED", "TIMEOUT", "PREEMPTED"}:
            self._close_authorization(
                authorization, operation="cancel", outcome="failed",
                side_effect_id="slurm_cancel_unconfirmed_" + job_id,
                summary="terminal cancellation readback was not verified",
            )
            raise ResearchError("research.slurm_cancel_unconfirmed", "Slurm cancellation terminal readback did not confirm")
        receipt = {"executor": "slurm", "operation": "cancel", "scheduler_job_id": job_id, "return_code": result.get("return_code"), "scheduler_state": exact[0][1].removesuffix("+"), "exit_code": exact[0][2], "authorization_receipt_hash": authorization["receipt_hash"], "request_hash": authorization["request_hash"]}
        self._close_authorization(
            authorization, operation="cancel", outcome="completed",
            side_effect_id="slurm_cancel_" + job_id,
            summary=f"observed {exact[0][1].removesuffix('+')}",
        )
        return {**receipt, "receipt_hash": canonical_hash(receipt)}

    def logs(self, job_id: str, *, output_path: str, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        if not re.fullmatch(r"\d+(?:_\d+)?", job_id) or not _SAFE_ATOM.fullmatch(output_path) or ".." in output_path:
            raise ResearchError("research.invalid_slurm_job", "scheduler job or log path is invalid")
        authorization = self._authorize(operation="logs", request={"scheduler_job_id": job_id, "output_path": output_path}, prepared_action_id=prepared_action_id, approval_id=approval_id)
        result = self._run_authorized(
            authorization, operation="logs",
            argv=("tail", "-n", "2000", "--", output_path),
            timeout_seconds=30,
        )
        if result.get("available") is False or result.get("return_code", 0) != 0:
            self._close_authorization(
                authorization, operation="logs", outcome="failed",
                side_effect_id="slurm_logs_failed_" + job_id,
                summary="scheduler log read failed",
            )
            raise ResearchError("research.slurm_logs_unconfirmed", "Slurm log read failed")
        receipt = {"executor": "slurm", "operation": "logs", "scheduler_job_id": job_id, "available": result.get("available", True), "log_text": _redact_literals(str(result.get("stdout", ""))[:131072], self._redaction_values), "log_cursor": result.get("cursor"), "authorization_receipt_hash": authorization["receipt_hash"]}
        self._close_authorization(
            authorization, operation="logs", outcome="completed",
            side_effect_id="slurm_logs_" + job_id,
            summary="bounded logs collected",
        )
        return {**receipt, "receipt_hash": canonical_hash(receipt)}

    def reconcile(self, job_id: str, *, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        status = self.status(job_id, prepared_action_id=prepared_action_id, approval_id=approval_id)
        if status.get("state") == "unavailable":
            result = {"executor": "slurm", "operation": "reconcile", "scheduler_job_id": job_id, "state": "remote_unknown", "status_receipt_hash": status["receipt_hash"], "authorization_receipt_hash": status["authorization_receipt_hash"]}
            return {**result, "receipt_hash": canonical_hash(result)}
        state_text = str(status.get("scheduler_state", ""))
        if state_text == "PREEMPTED":
            state = "preempted"
        elif state_text in {"RUNNING", "PENDING", "CONFIGURING", "COMPLETING"}:
            state = "running"
        elif state_text == "COMPLETED" and status.get("exit_code") == "0:0":
            state = "completed"
        elif state_text:
            state = "failed"
        else:
            state = "remote_unknown"
        result = {"executor": "slurm", "operation": "reconcile", "scheduler_job_id": job_id, "state": state, "status_receipt_hash": status["receipt_hash"]}
        return {**result, "receipt_hash": canonical_hash(result)}

    def resume(self, request: SlurmRequest, *, checkpoint_path: str, checkpoint_sha256: str, prepared_action_id: str, approval_id: str) -> Mapping[str, Any]:
        if not _SAFE_ATOM.fullmatch(checkpoint_path) or ".." in checkpoint_path:
            raise ResearchError("research.checkpoint_invalid", "Slurm checkpoint path is unsafe")
        require_sha256(checkpoint_sha256, "checkpoint_sha256")
        resumed = SlurmRequest(attempt_id=request.attempt_id, script_path=request.script_path, partition=request.partition, gpus=request.gpus, cpus=request.cpus, memory_mib=request.memory_mib, time_limit=request.time_limit, array=request.array)
        resource_request = {field: getattr(request, field) for field in request.__dataclass_fields__}
        authorization = self._authorize(operation="resume", request={**resource_request, "checkpoint_path": checkpoint_path, "checkpoint_sha256": checkpoint_sha256}, prepared_action_id=prepared_action_id, approval_id=approval_id)
        argv = ["sbatch", "--parsable", "--export", "NONE", "--job-name", request.attempt_id, "--partition", request.partition, "--cpus-per-task", str(request.cpus), "--mem", str(request.memory_mib), "--time", request.time_limit]
        if request.gpus:
            argv.extend(("--gpus", str(request.gpus)))
        if request.array:
            argv.extend(("--array", request.array))
        argv.extend((request.script_path, "--resume", checkpoint_path, "--checkpoint-sha256", checkpoint_sha256))
        result = self._run_authorized(
            authorization, operation="resume", argv=argv, timeout_seconds=30,
        )
        if result.get("available") is False:
            receipt = {"executor": "slurm", "operation": "resume", "state": "unavailable", "reason_code": result.get("reason_code", "slurm_unavailable"), "authorization_receipt_hash": authorization["receipt_hash"]}
            self._close_authorization(
                authorization, operation="resume", outcome="failed",
                side_effect_id="slurm_resume_failed_" + request.attempt_id,
                summary="scheduler unavailable",
            )
            return {**receipt, "receipt_hash": canonical_hash(receipt)}
        job_id = str(result.get("stdout", "")).strip().split(";", 1)[0]
        if not re.fullmatch(r"\d+", job_id):
            self._close_authorization(
                authorization, operation="resume", outcome="failed",
                side_effect_id="slurm_resume_invalid_" + request.attempt_id,
                summary="scheduler resume job id was not verified",
            )
            raise ResearchError("research.slurm_receipt_invalid", "resume did not return a scheduler job id")
        receipt = {"executor": "slurm", "operation": "resume", "state": "submitted", "attempt_id": resumed.attempt_id, "scheduler_job_id": job_id, "checkpoint_sha256": checkpoint_sha256, "resource_request_hash": canonical_hash(resource_request), "request_hash": authorization["request_hash"], "authorization_receipt_hash": authorization["receipt_hash"]}
        self._close_authorization(
            authorization, operation="resume", outcome="completed",
            side_effect_id="slurm_job_" + job_id,
            summary=f"resumed job {job_id}",
        )
        return {**receipt, "receipt_hash": canonical_hash(receipt)}


local_process_executor = LocalProcessExecutor
ssh_executor = SSHExecutor
slurm_executor = SlurmExecutor
