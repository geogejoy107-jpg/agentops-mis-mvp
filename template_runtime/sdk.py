"""Strict Template SDK v1 registration surface.

The SDK never persists MIS Core authority objects.  It binds implementations to
declarations already validated in a TemplateManifest and rejects undeclared,
duplicate, cross-template, or executable-path drift.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .contracts import ContractViolation, canonical_json_sha256, validate_template_manifest


class TemplateSDKRegistrationError(ContractViolation):
    pass


EntrypointHandler = Callable[[str, Mapping[str, Any]], Mapping[str, Any] | None]


class TemplateEntrypointRegistry:
    """Process-startup allowlist; it never imports a manifest-provided path."""

    _MOUNT_METHODS = {
        "workflows": "register_workflow",
        "agents": "register_agent_team",
        "skills": "register_skill",
        "tools": "register_tool",
        "policies": "register_policy",
        "evaluators": "register_evaluator",
        "ui_extensions": "register_ui_extension",
        "reports": "register_report",
        "api_routes": "register_api_route",
        "cli_commands": "register_cli_command",
        "fixtures": "register_fixture",
        "testing_hooks": "register_testing_hook",
        "exports": "register_exporter",
    }

    def __init__(self) -> None:
        self._handlers: dict[str, tuple[str, EntrypointHandler]] = {}

    def register(self, entrypoint: str, kind: str, handler: EntrypointHandler) -> None:
        if not callable(handler) or kind not in {*self._MOUNT_METHODS, "migrations", "permissions"}:
            raise TemplateSDKRegistrationError(("entrypoint registration is invalid",))
        existing = self._handlers.get(entrypoint)
        if existing and existing != (kind, handler):
            raise TemplateSDKRegistrationError((f"entrypoint {entrypoint} is already allowlisted",))
        self._handlers[entrypoint] = (kind, handler)

    def mount_manifest(self, manifest: Mapping[str, Any]) -> dict[str, Any]:
        sdk = TemplateSDK(manifest)
        mounted: list[dict[str, str]] = []
        for declaration in sdk.manifest["domain_objects"]:
            if declaration.get("authority") == "template_domain":
                sdk.register_domain_repository(declaration)
                mounted.append({"field": "domain_objects", "id": declaration["id"], "entrypoint": "schema-bound"})
        sdk.register_memory_policy(
            {
                "id": f"{sdk.template_id}.memory_policy.default",
                "candidate_only": sdk.manifest["memory"]["candidate_only"],
                "shared_memory": sdk.manifest["memory"]["shared_memory"],
            }
        )
        mounted.append({"field": "memory", "id": f"{sdk.template_id}.memory_policy.default", "entrypoint": "schema-bound"})
        for field in (*self._MOUNT_METHODS, "permissions", "migrations"):
            for declaration in sdk.manifest[field]:
                entrypoint = declaration["entrypoint"]
                registered = self._handlers.get(entrypoint)
                if not registered or registered[0] != field:
                    raise TemplateSDKRegistrationError(
                        (f"{field} entrypoint {entrypoint} is not in the startup allowlist",)
                    )
                if field in self._MOUNT_METHODS:
                    getattr(sdk, self._MOUNT_METHODS[field])(declaration)
                    result = registered[1]("mount", dict(declaration))
                    if result is not None and not isinstance(result, Mapping):
                        raise TemplateSDKRegistrationError((f"entrypoint {entrypoint} returned invalid mount evidence",))
                mounted.append({"field": field, "id": declaration["id"], "entrypoint": entrypoint})
        snapshot = {**sdk.snapshot(), "mounted": mounted}
        return {**snapshot, "mount_hash": canonical_json_sha256(snapshot)}

    def execute_migration(
        self,
        declaration: Mapping[str, Any],
        *,
        direction: str,
        context: Mapping[str, Any],
    ) -> dict[str, Any]:
        if direction not in {"forward", "reverse"}:
            raise TemplateSDKRegistrationError(("migration direction is invalid",))
        entrypoint = str(declaration.get("entrypoint") or "")
        registered = self._handlers.get(entrypoint)
        if not registered or registered[0] != "migrations":
            raise TemplateSDKRegistrationError((f"migration entrypoint {entrypoint} is not in the startup allowlist",))
        if direction == "reverse" and declaration.get("reversible") is not True:
            raise TemplateSDKRegistrationError(("migration is not reversible",))
        evidence = registered[1](direction, {**dict(context), "declaration": dict(declaration)})
        if not isinstance(evidence, Mapping):
            raise TemplateSDKRegistrationError(("migration handler returned no readback evidence",))
        required = {
            "migration_id": declaration.get("id"),
            "checksum": declaration.get("checksum"),
            "direction": direction,
            "applied": True,
        }
        if any(evidence.get(key) != value for key, value in required.items()):
            raise TemplateSDKRegistrationError(("migration evidence is not declaration-bound",))
        readback_hash = evidence.get("readback_hash")
        if not isinstance(readback_hash, str) or len(readback_hash) != 64:
            raise TemplateSDKRegistrationError(("migration evidence lacks readback_hash",))
        public = {**required, "readback_hash": readback_hash}
        return {**public, "execution_hash": canonical_json_sha256(public)}


DEFAULT_TEMPLATE_ENTRYPOINTS = TemplateEntrypointRegistry()


class TemplateSDK:
    """Manifest-bound implementation registry for one template installation."""

    _FIELD_BY_KIND = {
        "workflow": "workflows",
        "agent_team": "agents",
        "skill": "skills",
        "tool": "tools",
        "policy": "policies",
        "evaluator": "evaluators",
        "ui_extension": "ui_extensions",
        "report": "reports",
        "api_route": "api_routes",
        "cli_command": "cli_commands",
        "fixture": "fixtures",
        "testing_hook": "testing_hooks",
        "exporter": "exports",
    }

    def __init__(self, manifest: Mapping[str, Any]) -> None:
        self.manifest = validate_template_manifest(manifest)
        self.template_id = self.manifest["id"]
        self._registered: dict[str, dict[str, Mapping[str, Any]]] = {
            kind: {} for kind in self._FIELD_BY_KIND
        }
        self._registered["domain_repository"] = {}
        self._registered["memory_policy"] = {}

    def register_domain_repository(self, declaration: Mapping[str, Any]) -> None:
        declaration_id = self._required_id(declaration, "domain_repository")
        match = next(
            (
                item
                for item in self.manifest["domain_objects"]
                if item.get("authority") == "template_domain"
                and item.get("id") == declaration_id
            ),
            None,
        )
        if match is None:
            self._reject(
                f"domain_repository {declaration_id} is not a template-owned domain object"
            )
        self._register("domain_repository", declaration_id, declaration)

    def register_workflow(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("workflow", declaration)

    def register_agent_team(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("agent_team", declaration)

    def register_skill(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("skill", declaration)

    def register_tool(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("tool", declaration)

    def register_policy(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("policy", declaration)

    def register_evaluator(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("evaluator", declaration)

    def register_memory_policy(self, declaration: Mapping[str, Any]) -> None:
        declaration_id = self._required_id(declaration, "memory_policy")
        expected = f"{self.template_id}.memory_policy."
        if not declaration_id.startswith(expected):
            self._reject(f"memory_policy id must be under {expected}")
        if declaration.get("candidate_only") is not True:
            self._reject("memory_policy must preserve candidate_only=true")
        if declaration.get("shared_memory") != "deny_by_default":
            self._reject("memory_policy shared_memory must be deny_by_default")
        self._register("memory_policy", declaration_id, declaration)

    def register_ui_extension(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("ui_extension", declaration)

    def register_report(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("report", declaration)

    def register_api_route(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("api_route", declaration)

    def register_cli_command(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("cli_command", declaration)

    def register_fixture(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("fixture", declaration)

    def register_testing_hook(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("testing_hook", declaration)

    def register_exporter(self, declaration: Mapping[str, Any]) -> None:
        self._register_declared("exporter", declaration)

    def snapshot(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "template_version": self.manifest["version"],
            "contract_version": "template-sdk/v1",
            "registrations": {
                kind: sorted(items) for kind, items in sorted(self._registered.items())
            },
            "mis_core_authority_duplicated": False,
        }

    def _register_declared(
        self, kind: str, declaration: Mapping[str, Any]
    ) -> None:
        declaration_id = self._required_id(declaration, kind)
        field = self._FIELD_BY_KIND[kind]
        expected = next(
            (item for item in self.manifest[field] if item["id"] == declaration_id),
            None,
        )
        if expected is None:
            self._reject(f"{kind} {declaration_id} is not declared in manifest.{field}")
        for immutable in ("version", "contract_version", "entrypoint"):
            if declaration.get(immutable) != expected.get(immutable):
                self._reject(
                    f"{kind} {declaration_id} changes frozen {immutable} declaration"
                )
        self._register(kind, declaration_id, declaration)

    def _register(
        self, kind: str, declaration_id: str, declaration: Mapping[str, Any]
    ) -> None:
        if declaration_id in self._registered[kind]:
            self._reject(f"duplicate {kind} registration {declaration_id}")
        self._registered[kind][declaration_id] = dict(declaration)

    def _required_id(self, declaration: Mapping[str, Any], kind: str) -> str:
        if not isinstance(declaration, Mapping):
            self._reject(f"{kind} declaration must be an object")
        declaration_id = declaration.get("id")
        if not isinstance(declaration_id, str) or not declaration_id.startswith(
            f"{self.template_id}."
        ):
            self._reject(f"{kind} declaration id must be namespaced by template_id")
        return declaration_id

    @staticmethod
    def _reject(message: str) -> None:
        raise TemplateSDKRegistrationError((message,))


__all__ = [
    "DEFAULT_TEMPLATE_ENTRYPOINTS",
    "TemplateEntrypointRegistry",
    "TemplateSDK",
    "TemplateSDKRegistrationError",
]
