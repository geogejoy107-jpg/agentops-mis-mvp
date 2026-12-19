"""Minimal exec-only resource-limit launcher for LocalProcessExecutor.

This module intentionally has no AgentOps imports.  It reads a bounded JSON
launch contract from an inherited pipe, applies POSIX limits, and immediately
replaces itself with the approved executable.  It is used to avoid Python
``preexec_fn`` callbacks in the multi-threaded MIS server.
"""

from __future__ import annotations

import json
import os
import resource
import sys


def _sha256_fd(descriptor: int) -> str:
    import hashlib

    digest = hashlib.sha256()
    os.lseek(descriptor, 0, os.SEEK_SET)
    while True:
        value = os.read(descriptor, 1024 * 1024)
        if not value:
            break
        digest.update(value)
    os.lseek(descriptor, 0, os.SEEK_SET)
    return digest.hexdigest()


def main() -> int:
    try:
        descriptor = int(os.environ.pop("AGENTOPS_LOCAL_LAUNCH_FD"))
        with os.fdopen(descriptor, "rb", closefd=True) as handle:
            raw = handle.read(1024 * 1024 + 1)
        if not raw or len(raw) > 1024 * 1024:
            return 126
        payload = json.loads(raw)
        if set(payload) != {
            "argv", "max_memory_bytes", "max_cpu_seconds",
            "executable_sha256", "workdir_device", "workdir_inode",
        }:
            return 126
        argv = payload["argv"]
        if (
            not isinstance(argv, list) or not argv
            or any(not isinstance(value, str) or not value for value in argv)
        ):
            return 126
        memory = payload["max_memory_bytes"]
        cpu = payload["max_cpu_seconds"]
        executable_descriptor = os.open(
            argv[0], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        )
        executable_stat = os.fstat(executable_descriptor)
        workdir_stat = os.stat(".")
        if (
            not os.path.isfile(argv[0])
            or _sha256_fd(executable_descriptor) != payload["executable_sha256"]
            or int(workdir_stat.st_dev) != payload["workdir_device"]
            or int(workdir_stat.st_ino) != payload["workdir_inode"]
        ):
            return 126
        if memory is not None:
            memory = int(memory)
            if memory <= 0:
                return 126
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        if cpu is not None:
            cpu = int(cpu)
            if cpu <= 0:
                return 126
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        # macOS lacks fexecve.  Re-check the opened file identity immediately
        # before exec; the post-exec kernel identity check remains a second
        # independent fence.
        current = os.stat(argv[0], follow_symlinks=False)
        if (
            current.st_dev != executable_stat.st_dev
            or current.st_ino != executable_stat.st_ino
        ):
            return 126
        if hasattr(os, "fexecve"):
            os.fexecve(executable_descriptor, argv, dict(os.environ))
        # Darwin has no fexecve.  Executing /dev/fd is not supported for all
        # Mach-O binaries, so keep the opened descriptor live and perform one
        # final inode/hash read immediately before the pathname exec.
        if _sha256_fd(executable_descriptor) != payload["executable_sha256"]:
            return 126
        os.execve(argv[0], argv, dict(os.environ))
    except Exception:
        return 126
    return 126


if __name__ == "__main__":
    raise SystemExit(main())
