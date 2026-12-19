from __future__ import annotations

import tempfile
import sqlite3
import json
import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReceipt,
    TemplateMigrationPort,
)
from templates.career_sim.errors import CareerError, ErrorCode, IntegrationUnavailable
from templates.career_sim.api import register_api_routes
from templates.career_sim.cli import execute_cli, register_cli
from templates.career_sim.fixtures import FakeMisCorePort, reference_profile
from templates.career_sim.integration import mount_career_template
from templates.career_sim.models import content_hash
from templates.career_sim.reports import (
    OFFICIAL_MONTHLY_RECEIPT_PURPOSE, OFFICIAL_TERMINAL_RECEIPT_PURPOSE,
    _trusted_official_receipt, _trusted_terminal_acceptance,
)
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.reports import (
    _build_episode_report,
    _export_governed_submission,
    build_episode_report,
    export_submission,
)
from templates.career_sim.service import (
    ADMIN_PERMISSION,
    READ_PERMISSION,
    RUN_PERMISSION,
    CareerSimService,
    PermissionContext,
    create_service,
    create_test_service,
)
from templates.career_sim.simulator import (
    OFFICIAL_BRIDGE_CONTRACT,
    ReferenceCareerSimulator,
    create_test_official_composition,
)
from templates.career_sim.store import CareerStore, CareerTemplateMigrationAdapter, MIGRATION_ID
try:
    from .receipt_support import TestReceiptAuthority
except ImportError:  # unittest discovery with this directory as its top level
    from receipt_support import TestReceiptAuthority


class GovernanceTests(unittest.TestCase):
    C0_COMMIT = "fc7882adad2fae96309df70b7db66c7384abaa53"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.authority = TestReceiptAuthority()
        self.core = FakeMisCorePort(receipt_signer=self.authority.sign)
        self.store = CareerStore(Path(self.temp.name) / "career.db")
        self.service = create_test_service(
            self.store, core_port=self.core, outbox_port=self.core,
            core_receipt_verifier=self.authority,
        )
        self.service.install()
        self.permission = PermissionContext(
            "workspace-a", "identity:operator", frozenset({READ_PERMISSION, RUN_PERMISSION, ADMIN_PERMISSION})
        )

    def tearDown(self):
        self.temp.cleanup()
        self.authority.close()

    def create(self):
        return self.service.create_episode(
            permission=self.permission,
            profile=reference_profile(),
            seed=3,
            episode_id="cep_eeeeeeeeeeeeeeeeeeeeeeee",
            core_project_id="project:career",
            core_task_id="task:career",
            core_plan_id="plan:career",
            core_run_id="run:career",
        )

    @contextmanager
    def frozen_c0_tree(self):
        root = Path(__file__).resolve().parents[3]
        c0 = root.parent / "agentops-mis-template-platform-runtime"
        if subprocess.run(["git", "cat-file", "-e", f"{self.C0_COMMIT}^{{commit}}"], cwd=c0, capture_output=True).returncode:
            raise AssertionError("exact C0 implementation object is unavailable")
        self.assertEqual(subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=c0).returncode, 0, "C0 index must be clean")
        with tempfile.TemporaryDirectory(prefix="career-c0-export-") as raw:
            archive, tree = Path(raw) / "c0.tar", Path(raw) / "source"
            tree.mkdir()
            subprocess.run(["git", "archive", "--format=tar", f"--output={archive}", self.C0_COMMIT], cwd=c0, check=True)
            subprocess.run(["tar", "-xf", str(archive), "-C", str(tree)], check=True)
            yield tree

    def migration_receipt_issuer(self, *, transaction_id, readback_hash, command):
        receipt_hash = content_hash((transaction_id, readback_hash, command.action_hash))
        receipt = LifecycleReceipt(
            receipt_id=f"core_receipt:{receipt_hash[:24]}", operation=command.operation,
            workspace_id=command.workspace_id, template_id=command.template_id,
            previous_state="installing", final_state="installed",
            action_hash=command.action_hash, idempotency_key=command.idempotency_key,
            transaction_id=transaction_id, readback_hash=readback_hash,
            receipt_hash=receipt_hash, approval_id=command.approval_id,
            run_id="core_run:migration", audit_id="core_audit:migration",
            artifact_ids=("core_artifact:migration",),
            occurred_at=datetime.now(timezone.utc).isoformat(),
        )
        return self.authority.sign(asdict(receipt), "career.lifecycle.receipt")

    def lifecycle_authorizer(self, *, command, operation, backup_receipt_id, database_identity_hash):
        expected = {
            "workspace_id": command.workspace_id, "template_id": command.template_id,
            "actor_id": command.actor_id, "approval_id": command.approval_id,
            "action_hash": command.action_hash, "operation": operation,
            "database_identity_hash": database_identity_hash,
            "backup_receipt_id": backup_receipt_id,
            "command_hash": content_hash(asdict(command)),
        }
        payload = {
            "readback_ok": True, "decision": "allow", "approval_status": "approved",
            "receipt_status": "final", "issuer_type": "mis_core",
            "receipt_id": f"core_lifecycle:{operation}",
            **expected,
        }
        return self.authority.sign(payload, "career.lifecycle.authorization")

    def test_core_readback_failure_prevents_episode(self):
        original = self.core.read_authority
        self.core.read_authority = lambda kind, reference, *, workspace_id: (
            {**original(kind, reference, workspace_id=workspace_id), "readback_ok": False}
            if kind == "plan" else original(kind, reference, workspace_id=workspace_id)
        )
        with self.assertRaises(ValueError):
            self.create()

    def test_runtime_receipt_binding_and_monthly_calls_fail_before_step(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(self.service.observe(snapshot.episode_id, permission=self.permission))
        self.core.read_runtime_receipt = lambda receipt_id, *, run_id, workspace_id, month, **binding: self.authority.sign({
            "receipt_id": receipt_id, "run_id": "run:other", "workspace_id": workspace_id,
            "month": month, "status": "completed",
            "model_calls": 1, "cost_usd": 0, **binding,
        }, "career.runtime.receipt")
        with self.assertRaises(ValueError):
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="runtime:bad", core_run_id="run:career", runtime_receipt_id="runtime:bad")
        self.core.read_runtime_receipt = lambda receipt_id, *, run_id, workspace_id, month, **binding: self.authority.sign({
            "receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id,
            "month": month, "status": "completed",
            "model_calls": 8, "cost_usd": 0, **binding,
        }, "career.runtime.receipt")
        with self.assertRaises(CareerError) as caught:
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="runtime:calls", core_run_id="run:career", runtime_receipt_id="runtime:calls")
        self.assertEqual(caught.exception.code, ErrorCode.COST_BUDGET_EXCEEDED)
        self.assertEqual(self.store.episode(snapshot.episode_id, workspace_id="workspace-a")["latest_month"], 0)

    def test_unsigned_structural_core_cannot_grant_authority_or_actions(self):
        forged = FakeMisCorePort()
        service = create_test_service(
            CareerStore(Path(self.temp.name) / "forged.db"), core_port=forged,
            outbox_port=forged, core_receipt_verifier=self.authority,
        )
        service.install()
        with self.assertRaises(ValueError):
            service.create_episode(
                permission=self.permission, profile=reference_profile(), seed=1,
                episode_id="cep_aaaaaaaaaaaaaaaaaaaaaaaa", core_project_id="project:career",
                core_task_id="task:career", core_plan_id="plan:career", core_run_id="run:career",
            )
        self.assertEqual(service.store.list_episodes(workspace_id="workspace-a"), ())

    def test_production_factory_and_mount_ignore_caller_verifier_mutation(self):
        root = Path(__file__).resolve().parents[3]
        script = r'''
import json, os, tempfile
from pathlib import Path
from template_runtime.sdk import TemplateSDK
from template_runtime.trust import build_core_receipt_verifier
from templates.career_sim.errors import IntegrationUnavailable
from templates.career_sim.fixtures import FakeMisCorePort, reference_profile
from templates.career_sim.integration import mount_career_template
from templates.career_sim.service import (
 ADMIN_PERMISSION,READ_PERMISSION,RUN_PERMISSION,PermissionContext,
 create_service,create_test_service,
)
from templates.career_sim.store import CareerStore, register_migration_adapter
with tempfile.TemporaryDirectory() as d:
 root=Path(d); trust=root/'trust.json'
 trust.write_text(json.dumps({'keys':{}})); trust.chmod(0o600)
 os.environ['AGENTOPS_CORE_RECEIPT_TRUST_STORE']=str(trust)
 configured=build_core_receipt_verifier(required=True)
 forged=type('ForgedVerifier',(),{'verify':lambda self,*args,**kwargs:{'verified':True,'purpose':kwargs['purpose'],'revocation_checked':True,'verification_receipt_hash':'a'*64}})()
 try: create_service(str(root/'injected.db'),core_receipt_verifier=configured)
 except TypeError: pass
 else: raise AssertionError('production factory accepted caller verifier')
 core=FakeMisCorePort()
 test_service=create_test_service(
  CareerStore(root/'test-only.db'),core_port=core,outbox_port=core,
  core_receipt_verifier=forged,
 )
 try: mount_career_template(type('SDK',(),{})(),service=test_service)
 except IntegrationUnavailable: pass
 else: raise AssertionError('test-only trust reached production mount')
 service=create_service(str(root/'career.db'),core_port=core,outbox_port=core)
 assert 'core_receipt_verifier' not in vars(service)
 service.core_receipt_verifier=forged
 service._trust=lambda:forged
 try: service.official_composition=object()
 except AttributeError: pass
 else: raise AssertionError('caller replaced production official composition')
 manifest=json.loads((Path(os.environ['CAREER_ROOT'])/'templates/career_sim/manifest.json').read_text())
 mount_career_template(TemplateSDK(manifest),service=service)
 service.install()
 permission=PermissionContext(
  'workspace-a','identity:operator',
  frozenset({READ_PERMISSION,RUN_PERMISSION,ADMIN_PERMISSION}),
 )
 try:
  service.create_episode(
   permission=permission,profile=reference_profile(),seed=1,
   episode_id='cep_aaaaaaaaaaaaaaaaaaaaaaaa',
   core_project_id='project:career',core_task_id='task:career',
   core_plan_id='plan:career',core_run_id='run:career',
  )
 except ValueError: pass
 else: raise AssertionError('post-factory verifier mutation authorized unsigned receipts')
 migration=register_migration_adapter()(
  str(root/'migration.db'),
  receipt_issuer=lambda **_: {},lifecycle_authorizer=lambda **_: {},
 )
 assert 'core_receipt_verifier' not in vars(migration)
 migration.core_receipt_verifier=forged
 from templates.career_sim import store as career_store
 assert type(career_store._migration_trust(migration)) is type(configured)
'''
        with self.frozen_c0_tree() as staged_tree:
            env = dict(os.environ)
            env["PYTHONPATH"] = os.pathsep.join((str(staged_tree), str(root)))
            env["CAREER_ROOT"] = str(root)
            completed = subprocess.run(
                [sys.executable, "-P", "-c", script], cwd="/tmp", env=env,
                text=True, capture_output=True, check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_memory_review_requires_exact_signed_envelope_and_bindings(self):
        snapshot = self.create()
        original_propose = self.core.propose_memory
        original_read = self.core.read_memory_review

        def proposed_review():
            return self.service.propose_memory(
                snapshot.episode_id, permission=self.permission, month=0,
                summary="candidate", source_refs=["run:career"],
            )

        baseline = proposed_review()
        self.assertEqual(baseline["status"], "candidate")
        self.assertTrue(baseline["verification"]["verified"])
        self.assertRegex(baseline["core_receipt_hash"], r"^[0-9a-f]{64}$")
        review_id = baseline["id"]
        payload = dict(self.core.reviews[review_id])

        cases = {}
        cases["unsigned"] = lambda review_id, *, expected: dict(payload)
        forged = {
            "payload": dict(payload),
            "proof": {
                "algorithm": "ed25519", "key_id": "career-test",
                "purpose": "career.core.memory_review",
                "payload_sha256": content_hash(payload), "value": "Zm9yZ2Vk",
            },
        }
        cases["forged"] = lambda review_id, *, expected: {
            **forged, "receipt_hash": content_hash(forged),
        }
        signed = self.authority.envelope(payload, "career.core.memory_review")
        cases["tampered_hash"] = lambda review_id, *, expected: {
            **signed, "payload": {**signed["payload"], "status": "approved"},
        }
        cases["wrong_purpose"] = lambda review_id, *, expected: self.authority.envelope(
            payload, "career.core.authority"
        )
        for field, value in (
            ("id", "memory_review:other"),
            ("workspace_id", "workspace-b"),
            ("episode_id", "cep_000000000000000000000000"),
            ("month", 1),
            ("status", "approved"),
            ("source_refs", ["run:other"]),
            ("source_refs_hash", "0" * 64),
        ):
            changed = {**payload, field: value}
            cases[f"wrong_{field}"] = (
                lambda review_id, *, expected, changed=changed:
                self.authority.envelope(changed, "career.core.memory_review")
            )
        for name, readback in cases.items():
            with self.subTest(name=name):
                self.core.read_memory_review = readback
                with self.assertRaises(ValueError):
                    proposed_review()
        self.core.read_memory_review = original_read
        self.authority.revoked = True
        with self.assertRaises(ValueError):
            proposed_review()
        self.authority.revoked = False
        self.core.propose_memory = original_propose

    def test_unsigned_lifecycle_callback_cannot_authorize_mutation(self):
        adapter = CareerTemplateMigrationAdapter(
            str(Path(self.temp.name) / "forged-lifecycle.db"),
            receipt_issuer=lambda **_: LifecycleReceipt,
            lifecycle_authorizer=lambda **_: {
                "decision": "allow", "signature_verified": True,
                "revocation_checked": True, "revoked": False,
            },
            core_receipt_verifier=self.authority,
        )
        command = LifecycleCommand(
            operation="install", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="forged:lifecycle",
            action_hash="9" * 64, actor_id="identity:operator",
            approval_id="approval:migration", correlation_id="career",
        )
        with self.assertRaises(CareerError):
            adapter.apply_once(command, [MIGRATION_ID])
        self.assertEqual(adapter.store.migration_preview()["from_version"], 0)

        forged_receipt_adapter = CareerTemplateMigrationAdapter(
            str(Path(self.temp.name) / "forged-lifecycle-receipt.db"),
            receipt_issuer=lambda **binding: {
                "payload": {
                    "transaction_id": binding["transaction_id"],
                    "readback_hash": binding["readback_hash"],
                    "workspace_id": binding["command"].workspace_id,
                    "template_id": binding["command"].template_id,
                    "action_hash": binding["command"].action_hash,
                    "approval_id": binding["command"].approval_id,
                    "idempotency_key": binding["command"].idempotency_key,
                    "operation": binding["command"].operation,
                },
                "proof": {
                    "purpose": "career.lifecycle.receipt",
                    "algorithm": "ed25519",
                    "value": "forged-without-private-key",
                },
            },
            lifecycle_authorizer=self.lifecycle_authorizer,
            core_receipt_verifier=self.authority,
        )
        applied = forged_receipt_adapter.apply_once(command, [MIGRATION_ID])
        readback = forged_receipt_adapter.readback(
            InstallationIdentity("workspace-a", "career_sim"), [MIGRATION_ID]
        )
        with self.assertRaises(CareerError):
            forged_receipt_adapter.receipt(
                applied["transaction_id"], readback["readback_hash"]
            )

    def test_shared_outbox_binding_failure_leaves_reconcilable_intent(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(self.service.observe(snapshot.episode_id, permission=self.permission))
        original = self.core.append_in_transaction
        self.core.append_in_transaction = lambda event: replace(
            original(event), template_id="quant_research"
        )
        with self.assertRaises(CareerError):
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="event:once", core_run_id="run:career")
        pending = self.store.steps(snapshot.episode_id, workspace_id="workspace-a")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["delivery_status"], "pending")
        self.core.outbox.clear()
        self.core.append_in_transaction = original
        self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="event:once", core_run_id="run:career")
        self.assertEqual(len(self.core.outbox), 1)

    def test_official_report_requires_terminal_48_and_exact_trusted_binding(self):
        profile = reference_profile()
        engine = ReferenceCareerSimulator(profile)
        engine.initialize(episode_id="cep_ffffffffffffffffffffffff", workspace_id="workspace-a", profile=profile, seed=9)
        receipts = []
        while not engine.state.terminated:
            action = ExplainableCareerPolicy().decide(engine.observe())
            _, receipt = engine.step(action, idempotency_key=f"report:{engine.state.month + 1}", core_run_id="report")
            receipts.append(receipt.as_dict())
        report = build_episode_report(state=engine.state, receipts=receipts, acceptance_kind="official_target", core_port=self.core)
        self.assertFalse(report["official_acceptance"])
        self.assertEqual(
            report["official_acceptance_status"],
            "DISABLED_INCOMPLETE_PRODUCTION_EVIDENCE",
        )
        self.assertEqual(
            report["official_acceptance_gates"],
            {
                "recovery": False,
                "replay": False,
                "multiseed": False,
                "future_isolation": False,
                "independent_score": False,
            },
        )
        self.assertFalse(export_submission(report)["official_acceptance"])
        partial = build_episode_report(state=replace(engine.state, month=0, terminated=False), receipts=(), acceptance_kind="official_target", core_port=self.core)
        self.assertFalse(partial["official_acceptance"])
        self.core.read_official_receipt = lambda receipt_id, *, expected: {
            "receipt_id": receipt_id,
            "verified": True, "signature_verified": True, "binding_hash": content_hash({"wrong": True}),
            "receipt_status": "final", "revoked": False, "readback_ok": True,
        }
        rejected = build_episode_report(state=engine.state, receipts=receipts, acceptance_kind="official_target", core_port=self.core)
        self.assertFalse(rejected["official_acceptance"])

        official_state = replace(engine.state, simulator_version="career-official/2026.1")
        official_receipts = []
        for item in receipts:
            official_receipts.append({
                **item,
                "acceptance_kind": "official_target",
                "official_receipt_id": f"official:{item['month']}",
                "request_hash": content_hash((official_state.episode_id, item["month"])),
                "simulator_version": official_state.simulator_version,
            })
        official_receipts[-1]["state_hash"] = official_state.state_hash()

        def verify_trusted(receipt_id, *, expected):
            return {
                "receipt_id": receipt_id,
                "verified": True, "signature_verified": True,
                "binding_hash": content_hash(expected), "receipt_status": "final",
                "issuer_type": "official_simulator", "official_distribution_verified": True,
                "trust_status": "trusted", "revocation_checked": True,
                "revoked": False, "readback_ok": True,
            }

        self.core.read_official_receipt = verify_trusted
        self.core.read_official_acceptance_terminal = lambda receipt_id, *, expected: {
            "receipt_id": receipt_id, "verified": True, "signature_verified": True,
            "binding_hash": content_hash(expected), "receipt_status": "final",
            "issuer_type": "mis_core", "trust_status": "trusted",
            "revocation_checked": True, "revoked": False, "readback_ok": True,
        }
        duplicate_domain_ids = [
            {
                **item, "receipt_id": "domain:reused",
                "workspace_id": "workspace-foreign",
                "episode_id": "cep_121212121212121212121212",
            }
            for item in official_receipts
        ]
        rejected_scope = _build_episode_report(
            state=official_state, receipts=duplicate_domain_ids,
            acceptance_kind="official_target", core_port=self.core,
            terminal_acceptance_receipt_id="core_acceptance:terminal",
        )
        self.assertFalse(rejected_scope["official_acceptance"])
        forged = [dict(item) for item in official_receipts]
        for item in forged[:-1]:
            item["official_receipt_id"] = "official:reused"
            item["request_hash"] = "unverified-non-hash"
        rejected_prefix = build_episode_report(
            state=official_state, receipts=forged,
            acceptance_kind="official_target", core_port=self.core,
        )
        self.assertFalse(rejected_prefix["official_acceptance"])
        self.assertEqual(rejected_prefix["official_chain_receipt_count"], 0)
        self.assertFalse(build_episode_report(
            state=official_state, receipts=official_receipts,
            acceptance_kind="official_target", core_port=self.core,
            terminal_acceptance_receipt_id="core_acceptance:terminal",
        )["official_acceptance"])
        accepted = _build_episode_report(
            state=official_state, receipts=official_receipts,
            acceptance_kind="official_target", core_port=self.core,
            terminal_acceptance_receipt_id="core_acceptance:terminal",
        )
        self.assertFalse(accepted["official_acceptance"])
        with self.assertRaises(ValueError):
            _export_governed_submission(
                accepted, core_port=self.core, official_composition=object(),
                terminal_acceptance_receipt_id="core_acceptance:terminal",
            )
        self.assertFalse(export_submission(
            accepted, core_port=self.core,
            terminal_acceptance_receipt_id="core_acceptance:terminal",
        )["official_acceptance"])
        with self.assertRaises(ValueError):
            export_submission({
                "official_acceptance": True, "terminated": True,
                "months_completed": 48, "official_chain_receipt_count": 48,
                "official_receipt_verification": {
                    "verified": True, "trust_status": "trusted",
                    "revocation_checked": True,
                },
            }, core_port=self.core, terminal_acceptance_receipt_id="forged")
        self.core.read_official_receipt = lambda receipt_id, *, expected: {
            **verify_trusted(receipt_id, expected=expected), "revoked": True,
        }
        revoked = build_episode_report(
            state=official_state, receipts=official_receipts,
            acceptance_kind="official_target", core_port=self.core,
        )
        self.assertFalse(revoked["official_acceptance"])

    def test_governed_export_is_disabled_and_rejects_test_provenance(self):
        payload = {
            "distribution": "governed-export-test",
            "module_name": "governed_export_test",
            "version": "1.0.0",
            "module_relative_path": "module.py",
            "module_sha256": "a" * 64,
            "distribution_files": {"module.py": "a" * 64},
            "distribution_sha256": content_hash([("module.py", "a" * 64)]),
            "bridge_contract": OFFICIAL_BRIDGE_CONTRACT,
        }

        class TestVerifier:
            def verify(self, value, proof, *, purpose, expected_bindings):
                return {
                    "verified": True,
                    "purpose": purpose,
                    "revocation_checked": True,
                    "verification_receipt_hash": "b" * 64,
                    "trust_store_hash": "c" * 64,
                }

        composition = create_test_official_composition(
            verifier=TestVerifier(), payload=payload, proof={}
        )
        forged_report = {
            "official_acceptance": True,
            "terminated": True,
            "months_completed": 48,
            "official_chain_receipt_count": 48,
            "terminal_acceptance_receipt_id": "core_acceptance:forged",
            "workspace_id": "workspace-a",
            "episode_id": "cep_forged_export_000000000000",
            "state_hash": "d" * 64,
            "simulator_version": "governed-export-test/1.0.0",
            "profile_id": "career_reference_v1",
            "score": 1.0,
            "official_terminal_binding": {
                "workspace_id": "workspace-a",
                "episode_id": "cep_forged_export_000000000000",
                "state_hash": "d" * 64,
                "simulator_version": "governed-export-test/1.0.0",
                "months_completed": 48,
                "terminated": True,
            },
        }
        with self.assertRaisesRegex(ValueError, "official submission export is disabled"):
            _export_governed_submission(
                forged_report,
                core_port=self.core,
                official_composition=composition,
                terminal_acceptance_receipt_id="core_acceptance:forged",
            )
        with patch("templates.career_sim.reports.OFFICIAL_ACCEPTANCE_ENABLED", True):
            with self.assertRaisesRegex(ValueError, "production composition verification failed"):
                _export_governed_submission(
                    forged_report,
                    core_port=self.core,
                    official_composition=composition,
                    terminal_acceptance_receipt_id="core_acceptance:forged",
                )

        service = CareerSimService(
            CareerStore(Path(self.temp.name) / "export-boundary.db"),
            core_port=self.core,
            outbox_port=self.core,
            official_composition=composition,
        )
        service.install()
        with self.assertRaisesRegex(ValueError, "official submission export is disabled"):
            service.export_official_submission(
                "cep_forged_export_000000000000",
                permission=self.permission,
                terminal_acceptance_receipt_id="core_acceptance:forged",
            )
        with patch("templates.career_sim.reports.OFFICIAL_ACCEPTANCE_ENABLED", True):
            with self.assertRaisesRegex(ValueError, "production composition verification failed"):
                service.export_official_submission(
                    "cep_forged_export_000000000000",
                    permission=self.permission,
                    terminal_acceptance_receipt_id="core_acceptance:forged",
                )

    def test_complete_template_migration_port_and_receipt_binding(self):
        adapter = CareerTemplateMigrationAdapter(
            str(Path(self.temp.name) / "port.db"), receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
            core_receipt_verifier=self.authority,
        )
        self.assertIsInstance(adapter, TemplateMigrationPort)
        identity = InstallationIdentity("workspace-a", "career_sim")
        self.assertTrue(adapter.dry_run(identity, "1.0.0")["dry_run"])
        command = LifecycleCommand(
            operation="install", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:one", action_hash="a" * 64,
            actor_id="identity:operator", approval_id="approval:migration", correlation_id="career",
        )
        applied = adapter.apply_once(command, [MIGRATION_ID])
        readback = adapter.readback(identity, [MIGRATION_ID])
        self.assertTrue(readback["readback_ok"])
        receipt = adapter.receipt(applied["transaction_id"], readback["readback_hash"])
        self.assertEqual(receipt.action_hash, command.action_hash)
        self.assertEqual(receipt.audit_id, "core_audit:migration")
        adapter.receipt_issuer = lambda **binding: (
            lambda envelope: {**envelope, "payload": {**envelope["payload"], "workspace_id": "workspace-other"}}
        )(self.migration_receipt_issuer(**binding))
        with self.assertRaises(CareerError):
            adapter.receipt(applied["transaction_id"], readback["readback_hash"])
        adapter.receipt_issuer = self.migration_receipt_issuer
        backup = adapter.backup(identity, command=command)
        cross_workspace = replace(command, workspace_id="workspace-b")
        with self.assertRaises(CareerError):
            adapter.restore(cross_workspace, backup["backup_receipt_id"])
        adapter.lifecycle_authorizer = lambda **kwargs: (
            lambda envelope: {**envelope, "payload": {**envelope["payload"], "approval_status": "revoked"}}
        )(self.lifecycle_authorizer(**kwargs))
        with self.assertRaises(CareerError):
            adapter.restore(command, backup["backup_receipt_id"])
        adapter.lifecycle_authorizer = self.lifecycle_authorizer
        self.assertTrue(adapter.rollback(command, backup["backup_receipt_id"])["readback_ok"])
        self.assertTrue(adapter.restore(command, backup["backup_receipt_id"])["readback_ok"])
        with self.assertRaises(CareerError):
            adapter.receipt(applied["transaction_id"], "wrong")

    def test_migration_backup_and_transaction_survive_adapter_restart(self):
        database = str(Path(self.temp.name) / "durable-port.db")
        adapter = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
            core_receipt_verifier=self.authority,
        )
        identity = InstallationIdentity("workspace-a", "career_sim")
        command = LifecycleCommand(
            operation="install", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:durable",
            action_hash="c" * 64, actor_id="identity:operator",
            approval_id="approval:migration", correlation_id="career",
        )
        applied = adapter.apply_once(command, [MIGRATION_ID])
        readback = adapter.readback(identity, [MIGRATION_ID])
        backup = adapter.backup(identity, command=command)
        restarted = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
            core_receipt_verifier=self.authority,
        )
        receipt = restarted.receipt(applied["transaction_id"], readback["readback_hash"])
        self.assertEqual(receipt.action_hash, command.action_hash)
        self.assertTrue(restarted.restore(command, backup["backup_receipt_id"])["readback_ok"])

    def test_migration_apply_readback_and_replay_fail_closed_across_authority_scope(self):
        calls = []

        def deny(**kwargs):
            calls.append(kwargs)
            envelope = self.lifecycle_authorizer(**kwargs)
            return {**envelope, "payload": {**envelope["payload"], "decision": "deny"}}

        database = str(Path(self.temp.name) / "authority-port.db")
        denied = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=deny,
            core_receipt_verifier=self.authority,
        )
        command = LifecycleCommand(
            operation="install", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:authority",
            action_hash="e" * 64, actor_id="identity:operator",
            approval_id="approval:migration", correlation_id="career",
        )
        with self.assertRaises(CareerError):
            denied.apply_once(command, [MIGRATION_ID])
        self.assertEqual(len(calls), 1)
        self.assertEqual(denied.store.migration_preview()["from_version"], 0)

        adapter = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
            core_receipt_verifier=self.authority,
        )
        applied = adapter.apply_once(command, [MIGRATION_ID])
        self.assertTrue(applied["transaction_id"].startswith("career-migration:"))
        foreign = adapter.readback(
            InstallationIdentity("workspace-b", "career_sim"), [MIGRATION_ID]
        )
        self.assertFalse(foreign["readback_ok"])
        for changed in (
            replace(command, workspace_id="workspace-b"),
            replace(command, actor_id="identity:other"),
            replace(command, approval_id="approval:other"),
            replace(command, operation="upgrade"),
        ):
            with self.subTest(changed=changed):
                with self.assertRaises(CareerError):
                    adapter.apply_once(changed, [MIGRATION_ID])

    def test_frozen_backup_signature_uses_core_bound_command_context(self):
        identity = InstallationIdentity("workspace-a", "career_sim")
        command = LifecycleCommand(
            operation="backup", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:backup-context",
            action_hash="f" * 64, actor_id="identity:operator",
            approval_id="approval:migration", correlation_id="career",
        )
        adapter = CareerTemplateMigrationAdapter(
            str(Path(self.temp.name) / "backup-context.db"),
            receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
            core_receipt_verifier=self.authority,
            command_context=command,
        )
        adapter.store.migrate()
        backup = adapter.backup(identity)
        self.assertEqual(backup["workspace_id"], identity.workspace_id)
        adapter.command_context = replace(command, workspace_id="workspace-b")
        with self.assertRaises(CareerError):
            adapter.backup(identity)

    def test_unbound_candidate_backup_ledger_is_invalidated_fail_closed(self):
        database = str(Path(self.temp.name) / "legacy-ledger.db")
        ledger = database + ".lifecycle.sqlite3"
        conn = sqlite3.connect(ledger)
        try:
            conn.execute(
                "CREATE TABLE migration_backups(backup_receipt_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)"
            )
            conn.execute("INSERT INTO migration_backups VALUES('backup:legacy','{}')")
            conn.commit()
        finally:
            conn.close()
        adapter = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
            core_receipt_verifier=self.authority,
        )
        command = LifecycleCommand(
            operation="restore", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:legacy",
            action_hash="d" * 64, actor_id="identity:operator",
            approval_id="approval:migration", correlation_id="career",
        )
        with self.assertRaises(CareerError):
            adapter.restore(command, "backup:legacy")

    def test_core_relationship_graph_mismatch_is_rejected(self):
        original = self.core.read_authority
        self.core.read_authority = lambda kind, reference, *, workspace_id: (
            {**original(kind, reference, workspace_id=workspace_id), "project_id": "project:other"}
            if kind == "task" else original(kind, reference, workspace_id=workspace_id)
        )
        with self.assertRaisesRegex(ValueError, "Core receipt|relationship binding"):
            self.create()

    def test_runtime_receipt_requires_trust_revocation_and_exact_request_binding(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(
            self.service.observe(snapshot.episode_id, permission=self.permission)
        )
        original = self.core.read_runtime_receipt
        self.core.read_runtime_receipt = lambda *args, **kwargs: {
            **original(*args, **kwargs), "trust_status": "unknown",
        }
        with self.assertRaisesRegex(ValueError, "Core receipt|runtime receipt"):
            self.service.step(
                snapshot.episode_id, action, permission=self.permission,
                idempotency_key="runtime:untrusted", core_run_id="run:career",
            )

    def test_api_routes_are_callable_and_cli_executes_api(self):
        routes = register_api_routes(self.service)
        self.assertTrue(routes)
        self.assertTrue(all(callable(route["handler"]) for route in routes))
        route_map = {(item["method"], item["path"]): item["handler"] for item in routes}
        created = route_map[("POST", "/api/v1/templates/career_sim/episodes")](
            self.permission,
            {
                "profile": reference_profile().__dict__, "seed": 17,
                "episode_id": "cep_121212121212121212121212",
                "core_project_id": "project:career", "core_task_id": "task:career",
                "core_plan_id": "plan:career", "core_run_id": "run:career",
            },
        )
        episode_id = created["snapshot"]["episode_id"]
        observation = route_map[(
            "GET", "/api/v1/templates/career_sim/episodes/{episode_id}/observation"
        )](self.permission, episode_id)["observation"]
        action = ExplainableCareerPolicy().decide(observation)
        wire_action = {
            "action_id": action.action_id, "allocation": action.allocation.__dict__,
            "reason": action.reason, "expected_state_hash": action.expected_state_hash,
            "policy_version": action.policy_version,
        }
        prepared = route_map[(
            "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/actions/prepare"
        )](self.permission, episode_id, {
            "action": wire_action, "core_run_id": "run:career",
            "idempotency_key": "api:prepare:one",
        })["prepared"]
        self.assertEqual(prepared["approval_status"], "not_required")
        stepped = route_map[(
            "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/steps"
        )](self.permission, episode_id, {
            "action": wire_action, "core_run_id": "run:career",
            "idempotency_key": "api:step:one",
            "runtime_receipt_id": prepared["runtime_receipt_id"],
        })
        self.assertEqual(stepped["snapshot"]["month"], 1)
        resumed = route_map[(
            "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/resume"
        )](self.permission, episode_id)
        self.assertEqual(resumed["snapshot"]["state_hash"], stepped["snapshot"]["state_hash"])
        projected = route_map[(
            "GET", "/api/v1/templates/career_sim/surfaces/{surface}"
        )](self.permission, "state", episode_id)
        self.assertEqual(
            projected["view"]["items"][0]["state_hash"], stepped["snapshot"]["state_hash"]
        )
        report = route_map[(
            "GET", "/api/v1/templates/career_sim/episodes/{episode_id}/report"
        )](self.permission, episode_id)["report"]
        self.assertFalse(report["official_acceptance"])
        with self.assertRaises(ValueError):
            route_map[(
                "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/submission"
            )](self.permission, episode_id, {"terminal_acceptance_receipt_id": ""})
        read_only = PermissionContext(
            self.permission.workspace_id,
            self.permission.core_identity_id,
            frozenset({READ_PERMISSION}),
        )
        with self.assertRaisesRegex(ValueError, "official submission export is disabled"):
            route_map[(
                "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/submission"
            )](read_only, episode_id, {"terminal_acceptance_receipt_id": "official:terminal"})
        health = next(route for route in routes if route["path"].endswith("/health"))["handler"]()
        self.assertEqual(health["api_version"], "career-api/v1")
        calls = []
        result = execute_cli(
            "agentops template career health",
            {},
            invoke_api=lambda operation, arguments: calls.append((operation, arguments)) or health,
        )
        self.assertEqual(result["api_version"], "career-api/v1")
        self.assertEqual(calls, [("health.read", {})])
        self.assertTrue(all("api_operation" in item for item in register_cli()))
        commands = {item["command"] for item in register_cli()}
        self.assertIn("agentops template career report read", commands)
        self.assertIn("agentops template career submission export", commands)

    def test_single_sdk_mount_binds_live_api_cli_and_appshell_descriptors(self):
        class RecordingSDK:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                if not name.startswith("register_"):
                    raise AttributeError(name)
                return lambda declaration: self.calls.append((name, declaration))

        sdk = RecordingSDK()
        with patch.object(self.service, "require_production_trust", return_value=None):
            receipt = mount_career_template(sdk, service=self.service)
        self.assertTrue(receipt["live_handlers_bound"])
        self.assertEqual(receipt["api_route_count"], 14)
        self.assertEqual(receipt["cli_command_count"], 12)
        self.assertEqual(receipt["ui_route_count"], 20)
        api = [item for name, item in sdk.calls if name == "register_api_route"]
        cli = [item for name, item in sdk.calls if name == "register_cli_command"]
        ui = [item for name, item in sdk.calls if name == "register_ui_extension"]
        self.assertEqual(len(api), 1)
        self.assertTrue(all(callable(item["handler"]) for item in api[0]["routes"]))
        self.assertEqual(len(cli), 1)
        self.assertTrue(all("api_operation" in item for item in cli[0]["commands"]))
        self.assertEqual(ui[0]["frontend_module"], "templates/career_sim/ui/index.ts")

    def test_mount_passes_real_c0_template_sdk_and_live_bundle_invocation(self):
        root = Path(__file__).resolve().parents[3]
        script = r'''
import json, tempfile
from pathlib import Path
from template_runtime.sdk import TemplateSDK
from templates.career_sim.fixtures import FakeMisCorePort
from templates.career_sim.integration import mount_career_template
from templates.career_sim.service import CareerSimService
from templates.career_sim.store import CareerStore
root=Path(__import__('os').environ['CAREER_ROOT'])
manifest=json.loads((root/'templates/career_sim/manifest.json').read_text())
with tempfile.TemporaryDirectory() as d:
 core=FakeMisCorePort(); service=CareerSimService(CareerStore(Path(d)/'c.db'),core_port=core,outbox_port=core); service.install()
 service.require_production_trust=lambda: None  # TemplateSDK-only contract test; trust has a separate real-C0 test.
 sdk=TemplateSDK(manifest); receipt=mount_career_template(sdk,service=service)
 snap=sdk.snapshot(); assert receipt['manifest_bound'] is True
 assert snap['registrations']['api_route']==['career_sim.api']
 assert snap['registrations']['cli_command']==['career_sim.cli']
 assert snap['registrations']['ui_extension']==['career_sim.ui']
 api=sdk._registered['api_route']['career_sim.api']; health=next(r for r in api['routes'] if r['path'].endswith('/health'))['handler']()
 assert health['api_version']=='career-api/v1'
 cli=sdk._registered['cli_command']['career_sim.cli']; called=[]
 result=cli['executor']('agentops template career health',{},invoke_api=lambda op,args: called.append((op,args)) or health)
 assert result['api_version']=='career-api/v1' and called==[('health.read',{})]
 ui=sdk._registered['ui_extension']['career_sim.ui']; assert len(ui['routes'])==20 and ui['frontend_module'].endswith('/index.ts')
'''
        with self.frozen_c0_tree() as staged_tree:
            env = dict(os.environ)
            env["PYTHONPATH"] = os.pathsep.join((str(staged_tree), str(root)))
            env["CAREER_ROOT"] = str(root)
            completed = subprocess.run(
                [sys.executable, "-P", "-c", script], cwd="/tmp", env=env,
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_frozen_c0_export_rejects_any_other_commit(self):
        with patch.object(type(self), "C0_COMMIT", "0" * 40):
            with self.assertRaises(AssertionError):
                with self.frozen_c0_tree():
                    self.fail("wrong C0 commit must be rejected before export")

    def test_official_composition_uses_real_c0_public_key_verifier(self):
        root = Path(__file__).resolve().parents[3]
        script = r'''
import base64, hashlib, json, os, shutil, subprocess, tempfile
from pathlib import Path
from template_runtime.contracts import canonical_json_sha256
from template_runtime.trust import build_core_receipt_verifier
from templates.career_sim.errors import IntegrationUnavailable
from templates.career_sim.fixtures import FakeMisCorePort, reference_profile
from templates.career_sim.models import content_hash
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.reports import (
    OFFICIAL_MONTHLY_RECEIPT_PURPOSE, OFFICIAL_TERMINAL_RECEIPT_PURPOSE,
    _trusted_official_receipt, _trusted_terminal_acceptance,
)
from templates.career_sim.service import (
    ADMIN_PERMISSION, READ_PERMISSION, RUN_PERMISSION, PermissionContext,
    create_service,
)
from templates.career_sim.simulator import (
    OFFICIAL_BRIDGE_CONTRACT, OFFICIAL_COMPOSITION_PURPOSE,
    VerifiedOfficialSimulatorComposition,
)
from templates.career_sim.trust import (
    AUTHORITY_PURPOSE, AUTHORIZATION_PURPOSE, LIFECYCLE_AUTHORIZATION_PURPOSE,
    LIFECYCLE_RECEIPT_PURPOSE, MEMORY_REVIEW_PURPOSE, PREPARED_ACTION_PURPOSE,
    RUNTIME_RECEIPT_PURPOSE, verify_core_envelope,
)
openssl=shutil.which('openssl'); assert openssl
with tempfile.TemporaryDirectory() as d:
 root=Path(d); private=root/'private.pem'; public=root/'public.pem'
 subprocess.run([openssl,'genpkey','-algorithm','ed25519','-out',str(private)],check=True,capture_output=True)
 subprocess.run([openssl,'pkey','-in',str(private),'-pubout','-out',str(public)],check=True,capture_output=True)
 files={'official_bridge.py':'c'*64}
 payload={
  'distribution':'career-official','module_name':'career_official.bridge','version':'2026.1.0',
  'module_relative_path':'official_bridge.py','module_sha256':'c'*64,
  'distribution_files':files,'distribution_sha256':content_hash(sorted(files.items())),
  'bridge_contract':OFFICIAL_BRIDGE_CONTRACT,
 }
 purposes=[
  OFFICIAL_COMPOSITION_PURPOSE,OFFICIAL_MONTHLY_RECEIPT_PURPOSE,
  OFFICIAL_TERMINAL_RECEIPT_PURPOSE,AUTHORITY_PURPOSE,
  AUTHORIZATION_PURPOSE,RUNTIME_RECEIPT_PURPOSE,PREPARED_ACTION_PURPOSE,
  MEMORY_REVIEW_PURPOSE,
  LIFECYCLE_AUTHORIZATION_PURPOSE,LIFECYCLE_RECEIPT_PURPOSE,
 ]
 trust=root/'trust.json'; trust.write_text(json.dumps({'keys':{'career-root':{
  'algorithm':'ed25519','revoked':False,'purposes':purposes,
  'public_key_pem':public.read_text(),
 }}})); trust.chmod(0o600)
 message=root/'message.json'; signature=root/'signature.bin'
 message.write_text(json.dumps({'purpose':OFFICIAL_COMPOSITION_PURPOSE,'payload':payload},sort_keys=True,separators=(',',':')))
 subprocess.run([openssl,'pkeyutl','-sign','-inkey',str(private),'-rawin','-in',str(message),'-out',str(signature)],check=True,capture_output=True)
 proof={'algorithm':'ed25519','key_id':'career-root','purpose':OFFICIAL_COMPOSITION_PURPOSE,
        'payload_sha256':canonical_json_sha256(payload),'value':base64.b64encode(signature.read_bytes()).decode()}
 os.environ['AGENTOPS_CORE_RECEIPT_TRUST_STORE']=str(trust)
 composition=VerifiedOfficialSimulatorComposition.from_core_receipt(
  verifier=build_core_receipt_verifier(required=True),payload=payload,proof=proof,
 )
 assert composition.distribution_sha256==payload['distribution_sha256']
 fresh_service=create_service(str(root/'official-service.db'),official_composition=composition)
 assert fresh_service.official_composition is not composition
 assert 'core_receipt_verifier' not in vars(fresh_service)
 fresh_composition=fresh_service.official_composition
 object.__setattr__(fresh_composition,'verify',lambda *args,**kwargs:{'verified':True})
 object.__setattr__(fresh_composition,'reverify',lambda:None)
 monkeypatched=VerifiedOfficialSimulatorComposition.from_core_receipt(
  verifier=build_core_receipt_verifier(required=True),payload=payload,proof=proof,
 )
 object.__setattr__(monkeypatched,'reverify',lambda:None)
 try: create_service(str(root/'monkeypatched-official.db'),official_composition=monkeypatched)
 except IntegrationUnavailable: pass
 else: raise AssertionError('production factory accepted monkeypatched official composition')
 def signed(value,purpose):
  message.write_text(json.dumps({'purpose':purpose,'payload':value},sort_keys=True,separators=(',',':')))
  subprocess.run([openssl,'pkeyutl','-sign','-inkey',str(private),'-rawin','-in',str(message),'-out',str(signature)],check=True,capture_output=True)
  return {'payload':value,'proof':{'algorithm':'ed25519','key_id':'career-root','purpose':purpose,'payload_sha256':canonical_json_sha256(value),'value':base64.b64encode(signature.read_bytes()).decode()}}
 core=FakeMisCorePort(receipt_signer=signed)
 service=create_service(str(root/'career.db'),core_port=core,outbox_port=core)
 assert 'core_receipt_verifier' not in vars(service)
 for purpose in (
  AUTHORITY_PURPOSE,AUTHORIZATION_PURPOSE,RUNTIME_RECEIPT_PURPOSE,
  PREPARED_ACTION_PURPOSE,LIFECYCLE_AUTHORIZATION_PURPOSE,
  LIFECYCLE_RECEIPT_PURPOSE,MEMORY_REVIEW_PURPOSE,
 ):
  bindings={'workspace_id':'workspace-a','receipt_path':purpose}
  assert verify_core_envelope(
   build_core_receipt_verifier(required=True),signed(bindings,purpose),
   purpose=purpose,expected_bindings=bindings,
  )['verification']['verified'] is True
 service.install()
 permission=PermissionContext(
  'workspace-a','identity:operator',
  frozenset({READ_PERMISSION,RUN_PERMISSION,ADMIN_PERMISSION}),
 )
 snapshot=service.create_episode(
  permission=permission,profile=reference_profile(),seed=7,
  episode_id='cep_777777777777777777777777',
  core_project_id='project:career',core_task_id='task:career',
  core_plan_id='plan:career',core_run_id='run:career',
 )
 action=ExplainableCareerPolicy().decide(
  service.observe(snapshot.episode_id,permission=permission)
 )
 prepared=service.prepare_action(
  snapshot.episode_id,action,permission=permission,
  core_run_id='run:career',idempotency_key='exact-c0:prepare',
 )
 assert prepared['verification']['verified'] is True
 memory=service.propose_memory(
  snapshot.episode_id,permission=permission,month=0,
  summary='exact C0 candidate',source_refs=['run:career'],
 )
 assert memory['verification']['verified'] is True
 stepped,receipt=service.step(
  snapshot.episode_id,action,permission=permission,
  idempotency_key='exact-c0:step',core_run_id='run:career',
 )
 assert stepped.month==1 and receipt.month==1
 monthly_expected={'workspace_id':'workspace-a','episode_id':'episode-a','receipt_id':'domain-1','month':1}
 monthly_payload={**monthly_expected,'official_receipt_id':'official-1','receipt_status':'final','issuer_type':'official_simulator','official_distribution_verified':True}
 terminal_expected={'workspace_id':'workspace-a','episode_id':'episode-a','state_hash':'d'*64,'months_completed':48,'terminated':True}
 terminal_payload={**terminal_expected,'receipt_id':'terminal-1','receipt_status':'final','issuer_type':'mis_core'}
 class Port:
  def read_official_receipt(self,receipt_id,*,expected): return signed(monthly_payload,OFFICIAL_MONTHLY_RECEIPT_PURPOSE)
  def read_official_acceptance_terminal(self,receipt_id,*,expected): return signed(terminal_payload,OFFICIAL_TERMINAL_RECEIPT_PURPOSE)
 port=Port()
 assert _trusted_official_receipt(port,fresh_composition,{'official_receipt_id':'official-1'},expected=monthly_expected)['verified'] is True
 assert _trusted_terminal_acceptance(port,fresh_composition,'terminal-1',expected=terminal_expected)['verified'] is True
'''
        with self.frozen_c0_tree() as staged_tree:
            env = dict(os.environ)
            env["PYTHONPATH"] = os.pathsep.join((str(staged_tree), str(root)))
            completed = subprocess.run(
                [sys.executable, "-P", "-c", script], cwd="/tmp", env=env,
                text=True, capture_output=True, check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_surface_routes_project_distinct_persisted_models(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(
            self.service.observe(snapshot.episode_id, permission=self.permission)
        )
        self.service.step(
            snapshot.episode_id, action, permission=self.permission,
            idempotency_key="projection:one", core_run_id="run:career",
        )
        timeline = self.service.project_surface(
            "timeline", permission=self.permission, episode_id=snapshot.episode_id
        )
        decisions = self.service.project_surface(
            "decisions", permission=self.permission, episode_id=snapshot.episode_id
        )
        state = self.service.project_surface(
            "state", permission=self.permission, episode_id=snapshot.episode_id
        )
        self.assertIn("receipt_id", timeline[0])
        self.assertIn("action_id", decisions[0])
        self.assertIn("state_hash", state[0])
        self.assertNotEqual(set(timeline[0]), set(decisions[0]))


if __name__ == "__main__":
    unittest.main()
