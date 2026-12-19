"""Career simulator contract, deterministic reference engine and official adapter.

The reference engine is production-quality offline/recovery infrastructure and
test oracle. It is explicitly not the official BDCI acceptance simulator.
"""

from __future__ import annotations

import hashlib
import importlib
import math
import multiprocessing
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable
from weakref import WeakKeyDictionary

from .errors import CareerError, ErrorCode, IntegrationUnavailable
from .evaluators import evaluate_future_isolation
from .models import (
    EPISODE_VERSION,
    SIMULATOR_CONTRACT_VERSION,
    CareerAction,
    CareerEvent,
    CareerOutcome,
    CareerProfile,
    CareerReceipt,
    CareerState,
    ChosenAction,
    PerformanceReview,
    PromotionDecision,
    RiskItem,
    StateSnapshot,
    content_hash,
)
from .ports import CoreReceiptVerifierPort

REFERENCE_SIMULATOR_VERSION = "career-reference-simulator/1.0.0"
OFFICIAL_GATE_STATUS = "NOT_AVAILABLE"
OFFICIAL_COMPOSITION_PURPOSE = "career.official_simulator.composition"
OFFICIAL_BRIDGE_CONTRACT = "career-official-bridge/v1"
_WORKER_GENERIC_ERROR_MESSAGE = "official simulator worker failed"
_WORKER_OPERATION_ERROR_MESSAGE = "official simulator operation rejected"
_TEST_COMPOSITION_VERIFIERS: WeakKeyDictionary[
    "VerifiedOfficialSimulatorComposition", CoreReceiptVerifierPort
] = WeakKeyDictionary()
_PRODUCTION_COMPOSITION_PROVENANCE: WeakKeyDictionary[
    "VerifiedOfficialSimulatorComposition", bool
] = WeakKeyDictionary()
_WORKER_CLEANUP_ERROR_MESSAGE = "official simulator worker cleanup failed"
_OFFICIAL_REPLAY_KEYS = frozenset(
    {"read_only", "hash_match", "state_hash", "simulator_version"}
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _find_module_path_without_import(module_name: str) -> Path:
    """Resolve an installed module path without executing its package code."""

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", module_name):
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official module name is invalid")
    parts = module_name.split(".")
    for entry in sys.path:
        base = Path(entry or os.getcwd())
        module_path = base.joinpath(*parts).with_suffix(".py")
        package_path = base.joinpath(*parts, "__init__.py")
        for candidate in (module_path, package_path):
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
    raise IntegrationUnavailable(
        f"official simulator distribution {module_name!r} is unavailable"
    )


def _distribution_root_and_files(
    composition: "VerifiedOfficialSimulatorComposition", module_path: Path,
) -> tuple[Path, dict[str, str]]:
    """Verify every regular distribution file before any official import.

    The manifest is intentionally not restricted to executable suffixes: a
    configuration, model, prompt, data, or metadata file can affect import or
    runtime behavior. Symlinks are rejected so the bound root cannot escape
    the signed distribution tree.
    """

    relative = PurePosixPath(composition.module_relative_path)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official module relative path is unsafe")
    resolved_module = module_path.resolve()
    root = resolved_module.parents[len(relative.parts) - 1]
    if root.is_symlink() or root.joinpath(*relative.parts).resolve() != resolved_module:
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator module/root binding mismatch")
    expected_files = dict(composition.distribution_files)
    discovered = _distribution_file_set(root)
    if discovered != set(expected_files):
        raise CareerError(
            ErrorCode.SIMULATOR_INCOMPATIBLE,
            "official distribution file set mismatch",
        )
    for relative_path, expected_digest in expected_files.items():
        candidate = root.joinpath(*PurePosixPath(relative_path).parts)
        if (
            candidate.is_symlink()
            or not candidate.is_file()
            or candidate.resolve() != candidate
            or _sha256_file(candidate) != expected_digest
        ):
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official distribution file digest mismatch",
            )
    if _sha256_file(resolved_module) != composition.module_sha256:
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator module digest mismatch")
    return root, expected_files


def _distribution_file_set(root: Path) -> set[str]:
    """Return the complete regular-file set, rejecting all symlink entries."""

    discovered: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official distribution contains a symlink",
            )
        if path.is_file():
            discovered.add(path.relative_to(root).as_posix())
    return discovered


def _official_worker_spec(
    composition: "VerifiedOfficialSimulatorComposition", module_path: Path,
) -> dict[str, Any]:
    root, expected_files = _distribution_root_and_files(composition, module_path)
    return {
        "module_name": composition.module_name,
        "module_path": str(module_path.resolve()),
        "root": str(root),
        "version": composition.version,
        "module_relative_path": composition.module_relative_path,
        "module_sha256": composition.module_sha256,
        "distribution_files": tuple(sorted(expected_files.items())),
        "distribution": composition.distribution,
        "bridge_contract": composition.bridge_contract,
        "simulator_version": composition.simulator_version,
    }


def _worker_verify_files(spec: Mapping[str, Any]) -> tuple[Path, dict[str, str]]:
    """Repeat digest verification inside the isolated process before import."""

    module_path = Path(str(spec["module_path"]))
    root = Path(str(spec["root"]))
    relative = PurePosixPath(str(spec["module_relative_path"]))
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or not relative.parts
        or not root.is_absolute()
        or not module_path.is_absolute()
        or module_path.is_symlink()
        or not module_path.is_file()
        or root.is_symlink()
        or module_path.resolve() != module_path
        or root.joinpath(*relative.parts).resolve() != module_path
    ):
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official module path is unsafe")
    expected_files = dict(spec["distribution_files"])
    discovered = _distribution_file_set(root)
    if discovered != set(expected_files):
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official distribution file set changed")
    for relative_path, expected_digest in expected_files.items():
        candidate = root.joinpath(*PurePosixPath(relative_path).parts)
        if (
            candidate.is_symlink()
            or not candidate.is_file()
            or candidate.resolve() != candidate
            or _sha256_file(candidate) != expected_digest
        ):
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official distribution digest changed")
    if _sha256_file(module_path) != str(spec["module_sha256"]):
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official module digest changed")
    return module_path, expected_files


def _validate_official_bridge(
    bridge: Any, *, spec: Mapping[str, Any], actual_version: str,
) -> None:
    required = (
        "initialize", "observe", "legal_actions", "step", "read_step_receipt",
        "replay", "score", "snapshot", "restore", "terminate",
    )
    missing = [name for name in required if not callable(getattr(bridge, name, None))]
    if missing:
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official bridge missing: " + ", ".join(missing))
    metadata = getattr(bridge, "integration_metadata", None)
    if not isinstance(metadata, Mapping):
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official bridge requires signed integration metadata")
    expected = {
        "acceptance_kind": "official_target",
        "distribution": spec["distribution"],
        "module_name": spec["module_name"],
        "version": actual_version,
        "module_sha256": spec["module_sha256"],
        "bridge_contract": spec["bridge_contract"],
    }
    if any(metadata.get(key) != value for key, value in expected.items()):
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official bridge trust metadata failed")


def _official_worker_main(connection: Any, spec: Mapping[str, Any]) -> None:
    """Load and execute the official bridge in a killable child process.

    The pre-import and post-import checks reduce the TOCTOU window but cannot
    provide an atomic verify-and-execute guarantee for a mutable filesystem.
    """

    try:
        module_name = str(spec["module_name"])
        if module_name in sys.modules:
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official simulator module was preloaded",
            )
        # This must precede importlib.import_module. The post-import check is
        # deliberately paired with it; neither side claims atomic TOCTOU
        # closure for a mutable filesystem.
        module_path, _expected_files = _worker_verify_files(spec)
        distribution_root = str(Path(str(spec["root"])).resolve())
        if distribution_root not in sys.path:
            sys.path.insert(0, distribution_root)
        sys.dont_write_bytecode = True
        importlib.invalidate_caches()
        module = importlib.import_module(module_name)
        actual_version = str(getattr(module, "__version__", ""))
        imported_path = getattr(module, "__file__", None)
        imported_spec = getattr(module, "__spec__", None)
        imported_origin = getattr(imported_spec, "origin", None)
        if (
            sys.modules.get(module_name) is not module
            or not isinstance(imported_path, str)
            or Path(imported_path).resolve() != module_path
            or not isinstance(imported_origin, str)
            or Path(imported_origin).resolve() != module_path
            or actual_version != str(spec["version"])
        ):
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official module identity changed")
        # Recheck the bytes after import as an explicit TOCTOU guard before
        # constructing the bridge object.
        _worker_verify_files(spec)
        factory = getattr(module, "create_agentops_career_bridge", None)
        if not callable(factory):
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator bridge factory is missing")
        bridge = factory()
        _validate_official_bridge(bridge, spec=spec, actual_version=actual_version)
        connection.send(("ready", {"version": actual_version}))
        while True:
            command = connection.recv()
            if command == "close":
                return
            name, args, kwargs = command
            result = getattr(bridge, name)(*args, **kwargs)
            connection.send(("ok", result))
    except CareerError as exc:
        try:
            connection.send(("career_error", exc.code.value))
        except (BrokenPipeError, EOFError, OSError):
            return
    except BaseException:
        try:
            connection.send(("error", ErrorCode.SIMULATOR_INCOMPATIBLE.value))
        except (BrokenPipeError, EOFError, OSError):
            return
    finally:
        try:
            connection.close()
        except OSError:
            connection = None


def _require_c0_verifier(verifier: CoreReceiptVerifierPort) -> CoreReceiptVerifierPort:
    """Return C0's operator-configured verifier, never caller-selected trust."""

    try:
        from template_runtime.trust import (
            TrustedCoreReceiptVerifier,
            build_core_receipt_verifier,
        )
        configured = build_core_receipt_verifier(required=True)
    except (ImportError, RuntimeError) as exc:
        raise IntegrationUnavailable("C0 public-key receipt verifier is unavailable") from exc
    if (
        type(verifier) is not TrustedCoreReceiptVerifier
        or type(configured) is not TrustedCoreReceiptVerifier
        or hasattr(verifier, "__dict__")
        or hasattr(configured, "__dict__")
    ):
        raise IntegrationUnavailable(
            "official composition requires C0 operator-configured TrustedCoreReceiptVerifier"
        )
    return configured


def _fresh_c0_verifier() -> CoreReceiptVerifierPort:
    """Create one exact operator-configured verifier for one verification."""

    try:
        from template_runtime.trust import (
            TrustedCoreReceiptVerifier,
            build_core_receipt_verifier,
        )
        verifier = build_core_receipt_verifier(required=True)
    except (ImportError, RuntimeError) as exc:
        raise IntegrationUnavailable("C0 public-key receipt verifier is unavailable") from exc
    if type(verifier) is not TrustedCoreReceiptVerifier or hasattr(verifier, "__dict__"):
        raise IntegrationUnavailable("C0 receipt verifier instance is not exact")
    return verifier


def refresh_production_official_composition(
    composition: "VerifiedOfficialSimulatorComposition",
) -> "VerifiedOfficialSimulatorComposition":
    """Rebuild caller-provided composition with fresh operator-owned C0 trust."""

    expected_fields = set(VerifiedOfficialSimulatorComposition.__dataclass_fields__)
    if (
        type(composition) is not VerifiedOfficialSimulatorComposition
        or set(vars(composition)) != expected_fields
    ):
        raise IntegrationUnavailable(
            "official composition must be an unmodified sealed Career composition"
        )
    refreshed = VerifiedOfficialSimulatorComposition.from_core_receipt(
        verifier=_fresh_c0_verifier(),
        payload=composition._payload,
        proof=composition._proof,
    )
    _PRODUCTION_COMPOSITION_PROVENANCE[refreshed] = True
    return refreshed


@dataclass(frozen=True, eq=False)
class VerifiedOfficialSimulatorComposition:
    """C0-verified immutable identity for one official simulator composition."""

    distribution: str
    module_name: str
    version: str
    module_relative_path: str
    module_sha256: str
    distribution_files: tuple[tuple[str, str], ...]
    distribution_sha256: str
    bridge_contract: str
    verification_receipt_hash: str
    trust_store_hash: str
    _payload: Mapping[str, Any]
    _proof: Mapping[str, Any]

    @property
    def simulator_version(self) -> str:
        return f"{self.distribution}/{self.version}"

    @classmethod
    def from_core_receipt(
        cls,
        *,
        verifier: CoreReceiptVerifierPort,
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
    ) -> "VerifiedOfficialSimulatorComposition":
        return cls._from_receipt(
            verifier=_require_c0_verifier(verifier), payload=payload, proof=proof,
        )

    @classmethod
    def _from_receipt(
        cls,
        *,
        verifier: CoreReceiptVerifierPort,
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
    ) -> "VerifiedOfficialSimulatorComposition":
        bindings = {
            "distribution": payload.get("distribution"),
            "module_name": payload.get("module_name"),
            "version": payload.get("version"),
            "module_relative_path": payload.get("module_relative_path"),
            "module_sha256": payload.get("module_sha256"),
            "distribution_sha256": payload.get("distribution_sha256"),
            "bridge_contract": payload.get("bridge_contract"),
        }
        files = payload.get("distribution_files")
        normalized_files: list[tuple[str, str]] = []
        if isinstance(files, Mapping):
            for relative, digest in sorted(files.items()):
                path = PurePosixPath(str(relative))
                if (
                    path.is_absolute() or ".." in path.parts or not path.parts
                    or not isinstance(digest, str)
                    or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                ):
                    raise IntegrationUnavailable("official distribution file manifest is invalid")
                normalized_files.append((path.as_posix(), digest))
        if (
            not isinstance(verifier, CoreReceiptVerifierPort)
            or not all(isinstance(value, str) and value for value in bindings.values())
            or re.fullmatch(r"[0-9a-f]{64}", str(bindings["module_sha256"])) is None
            or re.fullmatch(r"[0-9a-f]{64}", str(bindings["distribution_sha256"])) is None
            or not normalized_files
            or content_hash(normalized_files) != bindings["distribution_sha256"]
            or not any(
                relative == bindings["module_relative_path"]
                and digest == bindings["module_sha256"]
                for relative, digest in normalized_files
            )
            or bindings["bridge_contract"] != OFFICIAL_BRIDGE_CONTRACT
            or bindings["version"] in {"unknown", "latest", "NOT_AVAILABLE"}
        ):
            raise IntegrationUnavailable("official simulator composition receipt is incomplete")
        verification = verifier.verify(
            payload,
            proof,
            purpose=OFFICIAL_COMPOSITION_PURPOSE,
            expected_bindings=bindings,
        )
        if (
            verification.get("verified") is not True
            or verification.get("purpose") != OFFICIAL_COMPOSITION_PURPOSE
            or verification.get("revocation_checked") is not True
            or not isinstance(verification.get("verification_receipt_hash"), str)
            or re.fullmatch(r"[0-9a-f]{64}", verification["verification_receipt_hash"]) is None
            or not isinstance(verification.get("trust_store_hash"), str)
            or re.fullmatch(r"[0-9a-f]{64}", verification["trust_store_hash"]) is None
        ):
            raise IntegrationUnavailable("official simulator composition verification failed")
        return cls(
            distribution=str(bindings["distribution"]),
            module_name=str(bindings["module_name"]),
            version=str(bindings["version"]),
            module_relative_path=str(bindings["module_relative_path"]),
            module_sha256=str(bindings["module_sha256"]),
            distribution_files=tuple(normalized_files),
            distribution_sha256=str(bindings["distribution_sha256"]),
            bridge_contract=str(bindings["bridge_contract"]),
            verification_receipt_hash=str(verification["verification_receipt_hash"]),
            trust_store_hash=str(verification["trust_store_hash"]),
            _payload=dict(payload),
            _proof=dict(proof),
        )

    def reverify(self) -> None:
        verifier = _TEST_COMPOSITION_VERIFIERS.get(self) or _fresh_c0_verifier()
        verified = type(self)._from_receipt(
            verifier=verifier, payload=self._payload, proof=self._proof,
        )
        if (
            verified.distribution != self.distribution
            or verified.module_name != self.module_name
            or verified.version != self.version
            or verified.module_relative_path != self.module_relative_path
            or verified.module_sha256 != self.module_sha256
            or verified.distribution_files != self.distribution_files
            or verified.distribution_sha256 != self.distribution_sha256
            or verified.bridge_contract != self.bridge_contract
            or verified.verification_receipt_hash != self.verification_receipt_hash
            or verified.trust_store_hash != self.trust_store_hash
        ):
            raise IntegrationUnavailable("official simulator composition receipt drifted")

    def verify(
        self,
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
        *,
        purpose: str,
        expected_bindings: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Verify a Core receipt with the same operator-owned C0 trust root.

        Official execution, monthly receipts and terminal acceptance must share
        one concrete, revocable public-key verifier.  Keeping that verifier on
        this sealed composition prevents API callers from replacing it with a
        structural object that merely returns ``verified: true``.
        """

        type(self).reverify(self)
        verifier = _TEST_COMPOSITION_VERIFIERS.get(self) or _fresh_c0_verifier()
        verification = verifier.verify(
            payload,
            proof,
            purpose=purpose,
            expected_bindings=expected_bindings,
        )
        if (
            verification.get("verified") is not True
            or verification.get("purpose") != purpose
            or verification.get("revocation_checked") is not True
            or not isinstance(verification.get("verification_receipt_hash"), str)
            or re.fullmatch(
                r"[0-9a-f]{64}", verification["verification_receipt_hash"]
            ) is None
        ):
            raise IntegrationUnavailable("Core receipt cryptographic verification failed")
        return verification


def create_test_official_composition(
    *,
    verifier: CoreReceiptVerifierPort,
    payload: Mapping[str, Any],
    proof: Mapping[str, Any],
) -> VerifiedOfficialSimulatorComposition:
    """Build an explicitly non-production composition with injected test trust."""

    composition = VerifiedOfficialSimulatorComposition._from_receipt(
        verifier=verifier, payload=payload, proof=proof,
    )
    _TEST_COMPOSITION_VERIFIERS[composition] = verifier
    return composition


def reverify_production_official_composition(
    composition: "VerifiedOfficialSimulatorComposition",
) -> None:
    """Require refresh-issued production provenance and fresh operator C0 trust."""

    if (
        type(composition) is not VerifiedOfficialSimulatorComposition
        or composition in _TEST_COMPOSITION_VERIFIERS
        or composition not in _PRODUCTION_COMPOSITION_PROVENANCE
    ):
        raise IntegrationUnavailable("official production composition provenance is required")
    type(composition).reverify(composition)


def _bounded(value: int, minimum: int = 0, maximum: int = 100) -> int:
    return max(minimum, min(maximum, int(value)))


@runtime_checkable
class CareerSimulatorExecutor(Protocol):
    contract_version: str
    simulator_version: str
    acceptance_kind: str

    def initialize(
        self, *, episode_id: str, workspace_id: str, profile: CareerProfile, seed: int
    ) -> StateSnapshot: ...

    def observe(self) -> dict[str, Any]: ...
    def legal_actions(self) -> tuple[dict[str, str], ...]: ...

    def step(
        self,
        action: CareerAction,
        *,
        idempotency_key: str,
        core_run_id: str,
    ) -> tuple[StateSnapshot, CareerReceipt]: ...

    def score(self) -> float: ...
    def snapshot(self) -> StateSnapshot: ...
    def restore(self, snapshot: StateSnapshot) -> None: ...
    def terminate(self) -> StateSnapshot: ...


class CareerReplayExecutor(Protocol):
    """Normalized instance replay contract for an official executor only."""

    def replay(
        self,
        *,
        initial_snapshot: StateSnapshot,
        actions: Sequence[CareerAction],
        expected_state_hash: str,
    ) -> Mapping[str, Any]: ...


class CareerReferenceReplayExecutor(Protocol):
    """Class-level replay contract for the deterministic reference engine."""

    @classmethod
    def replay(
        cls,
        *,
        initial_snapshot: StateSnapshot,
        profile: CareerProfile,
        actions: Sequence[CareerAction],
        core_run_id: str,
    ) -> tuple[StateSnapshot, tuple[CareerReceipt, ...]]: ...


class ReferenceCareerSimulator:
    """Deterministic 48-month simulator used for offline operation and testing."""

    contract_version = SIMULATOR_CONTRACT_VERSION
    simulator_version = REFERENCE_SIMULATOR_VERSION
    acceptance_kind = "offline_reference_only"

    ACTIONS: dict[str, tuple[str, str]] = {
        "focus_performance": ("Focus on performance", "Raise near-term delivery at a health cost."),
        "train_skill": ("Train a skill", "Invest wealth and energy in durable capability."),
        "build_relationships": ("Build relationships", "Invest in manager, peer and network trust."),
        "recover_health": ("Recover health", "Reduce stress and restore energy."),
        "save_wealth": ("Build wealth buffer", "Prioritize cash resilience over visibility."),
    }

    EVENT_KINDS = (
        ("routine", "A normal delivery month."),
        ("deadline", "A high-pressure deadline arrived."),
        ("learning", "A valuable learning opportunity appeared."),
        ("relationship", "A stakeholder relationship needs attention."),
        ("health", "Sustained workload is affecting health."),
        ("market", "External conditions changed the opportunity set."),
    )

    def __init__(self, profile: CareerProfile | None = None):
        self.profile = profile
        self._state: CareerState | None = None
        self._receipts_by_key: dict[str, CareerReceipt] = {}

    @property
    def state(self) -> CareerState:
        if self._state is None:
            raise CareerError(ErrorCode.EPISODE_NOT_FOUND, "simulator is not initialized")
        return self._state

    def initialize(
        self, *, episode_id: str, workspace_id: str, profile: CareerProfile, seed: int
    ) -> StateSnapshot:
        if profile.months != 48:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "Career v1 requires exactly 48 months")
        if profile.simulator_mode != "reference":
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "reference executor refuses a non-reference profile",
            )
        if profile.simulator_version != self.simulator_version:
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                f"reference simulator pin mismatch: expected {self.simulator_version}",
            )
        self.profile = profile
        self._state = CareerState(
            episode_id=episode_id,
            workspace_id=workspace_id,
            profile_id=profile.profile_id,
            profile_version=profile.version,
            episode_version=EPISODE_VERSION,
            simulator_version=self.simulator_version,
            seed=int(seed),
        )
        self._state.organization.role = profile.starting_role
        self._state.wealth.cash = profile.starting_wealth
        self._state.wealth.income = profile.monthly_income
        self._state.wealth.expense = profile.monthly_expense
        self._receipts_by_key.clear()
        return self.snapshot()

    def _event_for_month(self, month: int) -> CareerEvent:
        digest = hashlib.sha256(f"{self.state.seed}:{month}:career-event/v1".encode()).digest()
        kind, summary = self.EVENT_KINDS[digest[0] % len(self.EVENT_KINDS)]
        return CareerEvent(
            event_id=f"evt_{hashlib.sha256(f'{self.state.seed}:{month}'.encode()).hexdigest()[:20]}",
            month=month,
            kind=kind,
            summary=summary,
        )

    def observe(self) -> dict[str, Any]:
        state = self.state
        next_month = min(state.month + 1, 48)
        event = self._event_for_month(next_month) if not state.terminated else None
        # This object deliberately contains no event schedule, RNG state or
        # information whose source month is later than next_month.
        observation = {
            "schema_version": "career-observation/v1",
            "episode_id": state.episode_id,
            "observed_through_month": next_month,
            "state_month": state.month,
            "state_hash": state.state_hash(),
            "current_event": asdict(event) if event else None,
            "organization": asdict(state.organization),
            "relationships": asdict(state.relationships),
            "skills": asdict(state.skills),
            "health": asdict(state.health),
            "wealth": asdict(state.wealth),
            "performance": state.performance,
            "active_risks": [asdict(item) for item in state.risks if item.status == "open"],
            "legal_actions": [item["action_id"] for item in self.legal_actions()],
            "future_fields_omitted": True,
            "field_provenance": {
                "current_event": next_month,
                "organization": state.month,
                "relationships": state.month,
                "skills": state.month,
                "health": state.month,
                "wealth": state.month,
                "performance": state.month,
                "active_risks": state.month,
                "legal_actions": state.month,
            },
        }
        isolation = evaluate_future_isolation(observation)
        if not isolation["pass"]:
            raise CareerError(
                ErrorCode.FUTURE_ACCESS_DENIED,
                "reference observation failed its versioned envelope: "
                + ", ".join(isolation["violation_paths"]),
            )
        return observation

    def legal_actions(self) -> tuple[dict[str, str], ...]:
        if self.state.terminated:
            return ()
        return tuple(
            {"action_id": action_id, "label": values[0], "rationale": values[1]}
            for action_id, values in sorted(self.ACTIONS.items())
        )

    def _apply_event(self, event: CareerEvent) -> None:
        state = self.state
        if event.event_id in state.observed_event_ids:
            raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "event already applied")
        state.observed_event_ids.append(event.event_id)
        if event.kind == "deadline":
            state.performance -= 2
            state.health.stress += 7
        elif event.kind == "learning":
            state.skills.technical += 2
        elif event.kind == "relationship":
            state.relationships.manager -= 3
        elif event.kind == "health":
            state.health.energy -= 5
            state.health.stress += 4
        elif event.kind == "market":
            state.wealth.income -= 3

    def _apply_action(self, action: CareerAction) -> None:
        state = self.state
        allocation = action.allocation
        try:
            allocation.validate()
        except ValueError as exc:
            raise CareerError(ErrorCode.INVALID_ALLOCATION, str(exc)) from exc
        if action.action_id not in self.ACTIONS:
            raise CareerError(ErrorCode.INVALID_ACTION, f"unknown action {action.action_id}")
        if action.action_id == "focus_performance":
            state.performance += 8
            state.health.energy -= 4
            state.health.stress += 4
        elif action.action_id == "train_skill":
            state.skills.technical += 5
            state.skills.communication += 1
            state.performance += 2
            state.wealth.cash -= 10
        elif action.action_id == "build_relationships":
            state.relationships.manager += 4
            state.relationships.peers += 4
            state.relationships.network += 5
            state.performance += 1
            state.wealth.cash -= 5
        elif action.action_id == "recover_health":
            state.health.energy += 9
            state.health.stress -= 8
            state.performance -= 2
        elif action.action_id == "save_wealth":
            state.wealth.cash += 25
            state.relationships.peers -= 2

        state.performance += (allocation.performance - 25) // 12
        state.skills.leadership += allocation.learning // 25
        state.relationships.network += allocation.relationships // 25
        state.health.energy += allocation.recovery // 20
        state.health.stress -= allocation.recovery // 25

    def _periodic_review(self) -> None:
        state = self.state
        if state.month % 6:
            return
        rating = _bounded(
            round(
                state.performance * 0.55
                + state.skills.technical * 0.15
                + state.relationships.manager * 0.15
                + state.health.energy * 0.15
            )
        )
        state.reviews.append(
            PerformanceReview(
                month=state.month,
                rating=rating,
                summary="Six-month review derived only from observed state.",
            )
        )
        should_promote = rating >= 66 and state.organization.level < 4
        old_role = state.organization.role
        if should_promote:
            state.organization.level += 1
            state.organization.role = ("associate", "senior", "lead", "principal")[
                state.organization.level - 1
            ]
            state.wealth.income += 15
        state.promotions.append(
            PromotionDecision(
                month=state.month,
                promoted=should_promote,
                from_role=old_role,
                to_role=state.organization.role,
                reason="Observed six-month rating threshold" if should_promote else "Threshold not met",
            )
        )

    def _update_risks(self) -> None:
        state = self.state
        candidates = []
        if state.health.energy < 30 or state.health.stress > 70:
            candidates.append(("burnout", "high"))
        if state.wealth.cash < 0:
            candidates.append(("liquidity", "medium"))
        if state.relationships.manager < 25:
            candidates.append(("manager_relationship", "medium"))
        existing = {item.kind for item in state.risks if item.status == "open"}
        for kind, severity in candidates:
            if kind not in existing:
                state.risks.append(
                    RiskItem(
                        risk_id=f"risk_{content_hash([state.episode_id, state.month, kind])[:20]}",
                        month=state.month,
                        kind=kind,
                        severity=severity,
                        status="open",
                        source_ref=f"episode:{state.episode_id}:month:{state.month}",
                    )
                )

    def step(
        self,
        action: CareerAction,
        *,
        idempotency_key: str,
        core_run_id: str,
    ) -> tuple[StateSnapshot, CareerReceipt]:
        state = self.state
        if idempotency_key in self._receipts_by_key:
            existing = self._receipts_by_key[idempotency_key]
            expected_action_hash = action.action_hash(episode_id=state.episode_id, month=existing.month)
            if expected_action_hash != existing.action_hash:
                raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "idempotency key reused for a different action")
            return self.snapshot(), existing
        if state.terminated:
            raise CareerError(ErrorCode.EPISODE_TERMINATED, "episode is terminated")
        previous_hash = state.state_hash()
        if action.expected_state_hash != previous_hash:
            raise CareerError(ErrorCode.STATE_CONFLICT, "expected state hash does not match current state")
        if action.action_id not in self.ACTIONS:
            raise CareerError(ErrorCode.INVALID_ACTION, f"unknown action {action.action_id}")
        try:
            action.allocation.validate()
        except ValueError as exc:
            raise CareerError(ErrorCode.INVALID_ALLOCATION, str(exc)) from exc
        target_month = state.month + 1
        action_hash = action.action_hash(episode_id=state.episode_id, month=target_month)
        event = self._event_for_month(target_month)
        self._apply_event(event)
        self._apply_action(action)
        state.month = target_month
        state.quarter = (state.month + 2) // 3
        state.organization.tenure_months = state.month
        state.wealth.cash += state.wealth.income - state.wealth.expense
        state.health.energy -= 1
        state.health.stress += 1

        for owner in (state.relationships, state.skills, state.health):
            for key, value in vars(owner).items():
                setattr(owner, key, _bounded(value))
        state.performance = _bounded(state.performance)
        state.wealth.income = max(0, state.wealth.income)
        self._periodic_review()
        self._update_risks()
        state.chosen_actions.append(
            ChosenAction(
                month=state.month,
                action_id=action.action_id,
                action_hash=action_hash,
                reason=action.reason,
            )
        )
        if state.month >= 48:
            state.terminated = True
        current_score = self.score()
        state.outcomes.append(
            CareerOutcome(
                month=state.month,
                score=current_score,
                terminal=state.terminated,
                summary="Observed-state score; not an official competition score.",
            )
        )
        snapshot = self.snapshot()
        receipt = CareerReceipt(
            schema_version="career-receipt/v1",
            receipt_id=f"cr_{content_hash([idempotency_key, action_hash, snapshot.state_hash])[:24]}",
            episode_id=state.episode_id,
            workspace_id=state.workspace_id,
            month=state.month,
            idempotency_key=idempotency_key,
            action_hash=action_hash,
            previous_state_hash=previous_hash,
            state_hash=snapshot.state_hash,
            simulator_version=self.simulator_version,
            acceptance_kind=self.acceptance_kind,
            official_receipt_id=None,
            request_hash=content_hash({
                "episode_id": state.episode_id,
                "month": state.month,
                "idempotency_key": idempotency_key,
                "action_hash": action_hash,
                "core_run_id": core_run_id,
            }),
            score=current_score,
            event_ref=f"event:{event.event_id}",
            core_run_id=core_run_id,
            evidence_refs=(f"run:{core_run_id}",),
        )
        self._receipts_by_key[idempotency_key] = receipt
        return snapshot, receipt

    def score(self) -> float:
        state = self.state
        score = (
            state.performance * 0.3
            + state.skills.technical * 0.15
            + state.skills.leadership * 0.1
            + state.relationships.manager * 0.1
            + state.relationships.network * 0.1
            + state.health.energy * 0.15
            + max(-50, min(150, state.wealth.cash / 20)) * 0.1
        )
        return round(score, 4)

    def snapshot(self) -> StateSnapshot:
        return StateSnapshot.capture(self.state)

    def restore(self, snapshot: StateSnapshot) -> None:
        if snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "snapshot simulator version mismatch")
        try:
            restored = snapshot.restore()
        except ValueError as exc:
            raise CareerError(ErrorCode.HASH_MISMATCH, str(exc)) from exc
        self._state = restored
        self._receipts_by_key.clear()

    def terminate(self) -> StateSnapshot:
        self.state.terminated = True
        return self.snapshot()

    @classmethod
    def replay(
        cls,
        *,
        initial_snapshot: StateSnapshot,
        profile: CareerProfile,
        actions: Sequence[CareerAction],
        core_run_id: str,
    ) -> tuple[StateSnapshot, tuple[CareerReceipt, ...]]:
        engine = cls(profile)
        engine.restore(initial_snapshot)
        receipts = []
        for index, original in enumerate(actions, start=1):
            replay_action = CareerAction(
                action_id=original.action_id,
                allocation=original.allocation,
                reason=original.reason,
                expected_state_hash=engine.state.state_hash(),
                policy_version=original.policy_version,
            )
            snapshot, receipt = engine.step(
                replay_action,
                idempotency_key=f"replay:{engine.state.episode_id}:{index}",
                core_run_id=core_run_id,
            )
            receipts.append(receipt)
        return snapshot, tuple(receipts)


class OfficialCareerSimulatorAdapter:
    """Pinned, bounded adapter for a provided official simulator bridge.

    Loading is fail-closed. The adapter never substitutes the reference engine
    and never reports official acceptance when the configured distribution or
    exact version is absent.
    """

    contract_version = SIMULATOR_CONTRACT_VERSION
    acceptance_kind = "official_target"

    def __init__(
        self,
        *,
        composition: VerifiedOfficialSimulatorComposition,
        timeout_seconds: float = 10.0,
        retries: int = 1,
    ):
        if type(composition) is not VerifiedOfficialSimulatorComposition:
            raise IntegrationUnavailable("C0-verified official simulator composition is required")
        type(composition).reverify(composition)
        try:
            timeout = float(timeout_seconds)
        except (TypeError, ValueError) as exc:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator timeout is invalid") from exc
        if not math.isfinite(timeout) or timeout <= 0 or timeout > 60:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator timeout is invalid")
        self.timeout_seconds = timeout
        self.retries = max(0, min(int(retries), 3))
        self._composition = composition
        self._worker: Any = None
        self._connection: Any = None
        self._last_snapshot: StateSnapshot | None = None
        self._process_isolated = composition not in _TEST_COMPOSITION_VERIFIERS

        # Resolve and verify bytes without importing the official module.  The
        # production path repeats the same check in the child immediately
        # before import, preventing caller-controlled module code from running
        # before the signed complete-file manifest has been checked.
        if self._process_isolated and composition.module_name in sys.modules:
            raise IntegrationUnavailable("official simulator module must not be preloaded")
        preloaded = sys.modules.get(composition.module_name)
        preloaded_path = getattr(preloaded, "__file__", None)
        if (
            not self._process_isolated
            and isinstance(preloaded_path, str)
            and Path(preloaded_path).is_absolute()
        ):
            module_path = Path(preloaded_path)
        else:
            module_path = _find_module_path_without_import(composition.module_name)
        self._worker_spec = _official_worker_spec(composition, module_path)
        self.simulator_version = composition.simulator_version
        self._bridge: Any = None
        if self._process_isolated:
            self._ensure_worker()
        else:
            # Test-only compositions are intentionally allowed to use an
            # injected in-memory bridge.  They still take the same digest-first
            # path; no test verifier can enter the production mount.
            try:
                module = importlib.import_module(composition.module_name)
            except (ImportError, ModuleNotFoundError) as exc:
                raise IntegrationUnavailable(
                    f"official simulator distribution {composition.module_name!r} is unavailable"
                ) from exc
            actual_version = str(getattr(module, "__version__", ""))
            imported_path = getattr(module, "__file__", None)
            if not isinstance(imported_path, str) or Path(imported_path).resolve() != Path(self._worker_spec["module_path"]):
                raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official module identity changed")
            if actual_version != composition.version:
                raise CareerError(
                    ErrorCode.SIMULATOR_INCOMPATIBLE,
                    f"official simulator version mismatch: expected {composition.version}, got {actual_version or 'missing'}",
                )
            _distribution_root_and_files(composition, Path(imported_path))
            factory = getattr(module, "create_agentops_career_bridge", None)
            if not callable(factory):
                raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator bridge factory is missing")
            self._bridge = factory()
            _validate_official_bridge(self._bridge, spec=self._worker_spec, actual_version=actual_version)

    def _ensure_worker(self) -> None:
        if not self._process_isolated:
            return
        if self._worker is not None and self._connection is None:
            if self._worker.is_alive():
                raise CareerError(
                    ErrorCode.SIMULATOR_CLEANUP_FAILED,
                    _WORKER_CLEANUP_ERROR_MESSAGE,
                )
            self._worker = None
        if (
            self._worker is not None and self._worker.is_alive() and self._connection is not None
        ):
            return
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=True)
        process = context.Process(target=_official_worker_main, args=(child, self._worker_spec), daemon=True)
        process.start()
        child.close()
        self._worker = process
        self._connection = parent
        if not parent.poll(self.timeout_seconds):
            self._raise_after_cleanup(
                CareerError(ErrorCode.SIMULATOR_TIMEOUT, "official simulator worker startup timed out")
            )
        try:
            response = parent.recv()
        except (EOFError, OSError) as exc:
            error = IntegrationUnavailable("official simulator worker exited during startup")
            cleanup_error = self._stop_worker()
            if cleanup_error is not None:
                raise error from cleanup_error
            raise error from exc
        if response[0] in {"error", "career_error"}:
            worker_error = self._worker_error(response)
            self._raise_after_cleanup(worker_error)
        if response[0] != "ready" or response[1].get("version") != self._composition.version:
            self._raise_after_cleanup(
                CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator worker identity failed")
            )

    def _raise_after_cleanup(self, error: CareerError) -> None:
        cleanup_error = self._stop_worker()
        if cleanup_error is not None:
            raise error from cleanup_error
        raise error

    def _stop_worker(self) -> CareerError | None:
        connection, worker = self._connection, self._worker
        self._connection = None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                connection = None
        if worker is None:
            return None

        alive = False
        try:
            alive = worker.is_alive()
        except Exception:
            alive = True
        if alive:
            try:
                worker.terminate()
            except Exception:
                alive = True
            try:
                worker.join(timeout=1)
            except Exception:
                alive = True
            try:
                alive = worker.is_alive()
            except Exception:
                alive = True
            if alive:
                killer = getattr(worker, "kill", None)
                if callable(killer):
                    try:
                        killer()
                    except Exception:
                        alive = True
                try:
                    worker.join(timeout=1)
                except Exception:
                    alive = True
                try:
                    alive = worker.is_alive()
                except Exception:
                    alive = True
        if alive:
            # Keep the live Process object so a later close/retry can finish it;
            # callers receive a stable cleanup error instead of a false success.
            self._worker = worker
            return CareerError(
                ErrorCode.SIMULATOR_CLEANUP_FAILED,
                _WORKER_CLEANUP_ERROR_MESSAGE,
            )
        try:
            worker.join(timeout=1)
        except Exception:
            self._worker = worker
            return CareerError(
                ErrorCode.SIMULATOR_CLEANUP_FAILED,
                _WORKER_CLEANUP_ERROR_MESSAGE,
            )
        self._worker = None
        return None

    def close(self) -> None:
        if self._process_isolated and self._connection is not None:
            try:
                self._connection.send("close")
            except (BrokenPipeError, EOFError, OSError):
                self._connection = None
        cleanup_error = self._stop_worker()
        if cleanup_error is not None:
            raise cleanup_error

    def __del__(self):
        try:
            self.close()
        except Exception:
            return

    @staticmethod
    def _worker_error(response: tuple[Any, ...]) -> CareerError:
        if response[0] == "career_error":
            try:
                code = ErrorCode(response[1])
            except ValueError:
                code = ErrorCode.SIMULATOR_INCOMPATIBLE
            return CareerError(code, _WORKER_OPERATION_ERROR_MESSAGE)
        return CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, _WORKER_GENERIC_ERROR_MESSAGE)

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        read_only = name in {"observe", "legal_actions", "score", "snapshot", "read_step_receipt", "replay"}
        attempts = (self.retries + 1) if read_only else 1
        if not self._process_isolated:
            for _attempt in range(attempts):
                pool = ThreadPoolExecutor(max_workers=1)
                future = pool.submit(getattr(self._bridge, name), *args, **kwargs)
                try:
                    result = future.result(timeout=self.timeout_seconds)
                    pool.shutdown(wait=True)
                    return result
                except FutureTimeout as exc:
                    future.cancel()
                    pool.shutdown(wait=False, cancel_futures=True)
                    if _attempt == attempts - 1:
                        raise CareerError(ErrorCode.SIMULATOR_TIMEOUT, f"official simulator {name} timed out") from exc
            raise AssertionError("unreachable")
        for _attempt in range(attempts):
            try:
                self._ensure_worker()
                assert self._connection is not None
                self._connection.send((name, args, kwargs))
                if not self._connection.poll(self.timeout_seconds):
                    cleanup_error = self._stop_worker()
                    timeout_error = CareerError(
                        ErrorCode.SIMULATOR_TIMEOUT,
                        f"official simulator {name} timed out",
                    )
                    if cleanup_error is not None:
                        raise timeout_error from cleanup_error
                    if _attempt == attempts - 1:
                        raise timeout_error
                    continue
                response = self._connection.recv()
                if response[0] in {"error", "career_error"}:
                    raise self._worker_error(response)
                if response[0] != "ok":
                    raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator worker response is invalid")
                return response[1]
            except (EOFError, BrokenPipeError, OSError) as exc:
                cleanup_error = self._stop_worker()
                error = IntegrationUnavailable("official simulator worker connection failed")
                if cleanup_error is not None:
                    raise error from cleanup_error
                if _attempt == attempts - 1:
                    raise error from exc
        raise CareerError(ErrorCode.SIMULATOR_TIMEOUT, f"official simulator {name} timed out")

    def initialize(self, **kwargs: Any) -> StateSnapshot:
        snapshot = self._call("initialize", **kwargs)
        if not isinstance(snapshot, StateSnapshot) or snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official initialize returned invalid snapshot")
        self._last_snapshot = snapshot
        return snapshot

    def observe(self) -> dict[str, Any]:
        observation = self._call("observe")
        if not isinstance(observation, Mapping):
            raise CareerError(ErrorCode.FUTURE_ACCESS_DENIED, "official observation is not a mapping")
        isolation = evaluate_future_isolation(observation)
        if not isolation["pass"]:
            raise CareerError(
                ErrorCode.FUTURE_ACCESS_DENIED,
                "official observation failed recursive future isolation: " + ", ".join(isolation["violation_paths"]),
            )
        return dict(observation)

    def legal_actions(self) -> tuple[dict[str, str], ...]:
        return tuple(self._call("legal_actions"))

    def reconcile_step(self, idempotency_key: str, *, request_hash: str):
        existing = self._call(
            "read_step_receipt", idempotency_key, request_hash=request_hash
        )
        if existing is not None:
            result = self._validate_step_result(
                existing, idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            self._last_snapshot = result[0]
            if self._process_isolated:
                try:
                    self._call("restore", result[0])
                except CareerError:
                    self._last_snapshot = result[0]
            return result
        return None

    def launch_step(
        self, action: CareerAction, *, idempotency_key: str,
        core_run_id: str, request_hash: str,
    ):
        try:
            result = self._call(
                "step", action, idempotency_key=idempotency_key,
                core_run_id=core_run_id, request_hash=request_hash,
            )
        except CareerError as exc:
            if exc.code != ErrorCode.SIMULATOR_TIMEOUT:
                raise
            reconciled = self.reconcile_step(
                idempotency_key, request_hash=request_hash
            )
            if reconciled is None:
                raise CareerError(
                    ErrorCode.SIMULATOR_TIMEOUT,
                    "official step timed out and authoritative idempotency readback found no receipt",
                ) from exc
            return reconciled
        result = self._validate_step_result(
            result, idempotency_key=idempotency_key, request_hash=request_hash
        )
        self._last_snapshot = result[0]
        return result

    def step(
        self, action: CareerAction, *, idempotency_key: str,
        core_run_id: str, request_hash: str | None = None,
    ):
        if not request_hash:
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official step requires a durable request hash",
            )
        existing = self.reconcile_step(idempotency_key, request_hash=request_hash)
        if existing is not None:
            return existing
        return self.launch_step(
            action, idempotency_key=idempotency_key,
            core_run_id=core_run_id, request_hash=request_hash,
        )

    def _validate_step_result(
        self, result: Any, *, idempotency_key: str, request_hash: str,
    ):
        if (
            not isinstance(result, tuple)
            or len(result) != 2
            or not isinstance(result[0], StateSnapshot)
            or not isinstance(result[1], CareerReceipt)
        ):
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official step returned invalid snapshot/receipt")
        if result[1].idempotency_key != idempotency_key:
            raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "official readback idempotency binding differs")
        if result[0].state_hash != result[1].state_hash:
            raise CareerError(ErrorCode.HASH_MISMATCH, "official step state/receipt hashes differ")
        if (
            result[1].acceptance_kind != "official_target"
            or not result[1].official_receipt_id
            or result[1].simulator_version != self.simulator_version
            or result[0].simulator_version != self.simulator_version
            or result[1].request_hash != request_hash
        ):
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official receipt lacks trusted target/request binding",
            )
        return result

    def replay(
        self, *, initial_snapshot: StateSnapshot, actions: Sequence[CareerAction], expected_state_hash: str
    ) -> Mapping[str, Any]:
        result = self._call(
            "replay",
            initial_snapshot=initial_snapshot,
            actions=actions,
            expected_state_hash=expected_state_hash,
        )
        if (
            not isinstance(result, Mapping)
            or set(result) != _OFFICIAL_REPLAY_KEYS
            or result.get("read_only") is not True
            or result.get("hash_match") is not True
            or not isinstance(result.get("state_hash"), str)
            or result.get("state_hash") != expected_state_hash
            or result.get("simulator_version") != self.simulator_version
        ):
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official replay receipt schema is invalid")
        return {
            "read_only": True,
            "hash_match": True,
            "state_hash": expected_state_hash,
            "simulator_version": self.simulator_version,
        }

    def score(self) -> float:
        return float(self._call("score"))

    def snapshot(self) -> StateSnapshot:
        snapshot = self._call("snapshot")
        if not isinstance(snapshot, StateSnapshot) or snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official snapshot has invalid type")
        self._last_snapshot = snapshot
        return snapshot

    def restore(self, snapshot: StateSnapshot) -> None:
        if snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official restore version mismatch")
        self._call("restore", snapshot)
        self._last_snapshot = snapshot

    def terminate(self) -> StateSnapshot:
        snapshot = self._call("terminate")
        if not isinstance(snapshot, StateSnapshot) or snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official terminate returned invalid snapshot")
        self._last_snapshot = snapshot
        return snapshot


def create_reference_simulator(profile: CareerProfile | None = None) -> ReferenceCareerSimulator:
    return ReferenceCareerSimulator(profile)


def create_official_simulator(
    *, composition: VerifiedOfficialSimulatorComposition, **configuration: Any,
) -> OfficialCareerSimulatorAdapter:
    return OfficialCareerSimulatorAdapter(composition=composition, **configuration)
