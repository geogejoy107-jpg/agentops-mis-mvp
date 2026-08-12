from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import base64
import subprocess
import tempfile
import unittest

from templates.quant_research.models import QuantContractError, canonical_json, canonical_sha256
from templates.quant_research.cache import ContentAddressedCache
from templates.quant_research.providers import (
    HttpsOfficialProvider,
    ProviderReceipt,
    ProviderResult,
    SnapshotBuilder,
    OfficialReceiptTrustStore,
    RsaPublicKey,
    assert_snapshot_fresh,
)

from tests.templates.quant_research.support import FIXTURE, make_provider, make_request


class DataLayerTests(unittest.TestCase):
    def test_snapshot_is_deterministic_and_truthfully_reference_only(self) -> None:
        request = make_request()
        builder = SnapshotBuilder()
        first, quality = builder.build(
            provider=make_provider(), request=request.data_request,
            source=request.source, universe=request.universe, artifact_id="art_snapshot_one",
        )
        second, _ = builder.build(
            provider=make_provider(), request=request.data_request,
            source=request.source, universe=request.universe, artifact_id="art_snapshot_two",
        )
        self.assertEqual(first.snapshot_id, second.snapshot_id)
        self.assertEqual(first.content_hash, second.content_hash)
        self.assertEqual(first.source_mode, "reference_fixture")
        self.assertTrue(quality.passed)
        self.assertEqual(quality.duplicates, 0)
        self.assertEqual(quality.future_availability_rows, 0)

    def test_import_row_limit_fails_closed(self) -> None:
        request = make_request()
        bounded = replace(request.data_request, max_rows=1)
        with self.assertRaisesRegex(QuantContractError, "row limit"):
            SnapshotBuilder().build(
                provider=make_provider(), request=bounded,
                source=request.source, universe=request.universe, artifact_id="art_limit",
            )

    def test_import_byte_limit_fails_before_parse(self) -> None:
        request = make_request()
        bounded = replace(request.data_request, max_bytes=8)
        with self.assertRaisesRegex(QuantContractError, "byte limit"):
            SnapshotBuilder().build(
                provider=make_provider(), request=bounded,
                source=request.source, universe=request.universe,
                artifact_id="art_byte_limit",
            )

    def test_duplicate_rows_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "duplicate.csv"
            original = FIXTURE.read_text()
            path.write_text(original + original.splitlines()[1] + "\n")
            request = make_request()
            with self.assertRaisesRegex(QuantContractError, "duplicate"):
                SnapshotBuilder().build(
                    provider=make_provider(path), request=request.data_request,
                    source=request.source, universe=request.universe, artifact_id="art_duplicate",
                )

    def test_future_available_rows_fail_cutoff(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "future.csv"
            path.write_text(FIXTURE.read_text().replace(
                "2026-01-02T23:00:00Z", "2027-01-02T23:00:00Z", 1
            ))
            request = make_request()
            with self.assertRaisesRegex(QuantContractError, "cutoff"):
                SnapshotBuilder().build(
                    provider=make_provider(path), request=request.data_request,
                    source=request.source, universe=request.universe, artifact_id="art_future",
                )

    def test_missing_or_non_membership_session_fails_survivorship_guard(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "survivorship.csv"
            path.write_text(FIXTURE.read_text().replace(
                "CCC,2026-01-08,2026-01-08T23:00:00Z,30.3,30.3,3120,healthcare,true,true,1.0",
                "CCC,2026-01-08,2026-01-08T23:00:00Z,30.3,30.3,3120,healthcare,true,false,1.0",
            ))
            request = make_request()
            with self.assertRaisesRegex(QuantContractError, "membership|missing sessions"):
                SnapshotBuilder().build(
                    provider=make_provider(path), request=request.data_request,
                    source=request.source, universe=request.universe, artifact_id="art_survivorship",
                )

    def test_whole_market_missing_day_fails_trading_calendar(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "missing-day.csv"
            lines = [
                line for line in FIXTURE.read_text().splitlines()
                if ",2026-01-08," not in line
            ]
            path.write_text("\n".join(lines) + "\n")
            request = make_request()
            with self.assertRaisesRegex(QuantContractError, "trading calendar"):
                SnapshotBuilder().build(
                    provider=make_provider(path), request=request.data_request,
                    source=request.source, universe=request.universe, artifact_id="art_calendar",
                )

    def test_official_provider_requires_https_allowlist_and_receipt(self) -> None:
        downloader = lambda *_: (FIXTURE.read_bytes(), {})
        with self.assertRaises(QuantContractError):
            HttpsOfficialProvider(
                url="http://official.example/data.csv", provider_id="official",
                dataset_id="dataset", license="restricted", secret_ref=None,
                official_receipt_id="receipt", allowed_hosts=("official.example",),
                downloader=downloader,
            )
        with self.assertRaises(QuantContractError):
            HttpsOfficialProvider(
                url="https://official.example/data.csv", provider_id="official",
                dataset_id="dataset", license="restricted", secret_ref=None,
                official_receipt_id="", allowed_hosts=("official.example",),
                downloader=downloader,
            )

    def test_provider_receipt_must_bind_source_declaration(self) -> None:
        request = make_request()
        delegate = make_provider()

        class MismatchedProvider:
            def fetch(self, data_request):
                result = delegate.fetch(data_request)
                return ProviderResult(
                    bars=result.bars,
                    receipt=ProviderReceipt(
                        provider_id=result.receipt.provider_id,
                        dataset_id=result.receipt.dataset_id,
                        source_mode=result.receipt.source_mode,
                        source_version=result.receipt.source_version,
                        request_hash=result.receipt.request_hash,
                        response_hash=result.receipt.response_hash,
                        fetched_at=result.receipt.fetched_at,
                        row_count=result.receipt.row_count,
                        license=result.receipt.license,
                        source_uri_redacted=result.receipt.source_uri_redacted,
                        official_receipt_id="receipt_unexpected",
                    ),
                )

        with self.assertRaisesRegex(QuantContractError, "receipt"):
            SnapshotBuilder().build(
                provider=MismatchedProvider(), request=request.data_request,
                source=request.source, universe=request.universe, artifact_id="art_mismatch",
            )

    def test_official_mode_requires_trusted_exact_receipt_verification(self) -> None:
        request = make_request()
        source = replace(
            request.source,
            source_mode="official",
            refresh_policy="explicit_refresh",
            official_receipt_id="receipt_official_reference_test",
        )
        data_request = replace(request.data_request, refresh_nonce="refresh:official-test")
        provider = HttpsOfficialProvider(
            url="https://official.example/market.csv",
            provider_id=source.provider_id, dataset_id=source.dataset_id,
            license=source.license, secret_ref=None,
            official_receipt_id=source.official_receipt_id,
            allowed_hosts=("official.example",),
            downloader=lambda *_: (FIXTURE.read_bytes(), {"etag": "fixture-test-etag"}),
        )
        with tempfile.TemporaryDirectory() as untrusted_temp:
            with self.assertRaisesRegex(QuantContractError, "trusted MIS"):
                SnapshotBuilder().build(
                    provider=provider, request=data_request, source=source,
                    universe=request.universe, artifact_id="art_unverified_official",
                    cache=ContentAddressedCache(Path(untrusted_temp)),
                )

        class ExactVerifier:
            def verify_official_data_receipt(self, **values):
                return {
                    "verified": True,
                    "receipt_id": values["receipt_id"],
                    "provider_id": values["provider_id"],
                    "dataset_id": values["dataset_id"],
                    "response_sha256": values["response_sha256"],
                    "source_version": values["source_version"],
                    "license": values["license"],
                    "workspace_id": values["workspace_id"],
                    "run_id": values["run_id"],
                    "revocation_checked": True,
                    "revoked": False,
                }

        with tempfile.TemporaryDirectory() as forged_temp:
            with self.assertRaisesRegex(QuantContractError, "trusted MIS"):
                SnapshotBuilder().build(
                    provider=provider, request=data_request, source=source,
                    universe=replace(
                        request.universe,
                        membership_by_session={
                            session: request.universe.symbols
                            for session in data_request.trading_calendar
                        },
                    ),
                    artifact_id="art_self_asserted_official",
                    official_verifier=ExactVerifier(), run_id=request.core.run_id,
                    cache=ContentAddressedCache(Path(forged_temp)),
                )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            key_path = root / "core-test-key.pem"
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key_path)],
                check=True, capture_output=True,
            )
            modulus_output = subprocess.run(
                ["openssl", "rsa", "-in", str(key_path), "-noout", "-modulus"],
                check=True, capture_output=True, text=True,
            ).stdout.strip()
            trust = OfficialReceiptTrustStore((RsaPublicKey(
                key_id="core-official-data-test", issuer="mis-core-test",
                modulus=int(modulus_output.split("=", 1)[1], 16),
            ),))

            class TrustedCoreVerifier:
                def verify_official_data_receipt(self, **values):
                    signed_payload = {
                        "verified": True,
                        "verifier_id": "mis_core.trusted_data_receipt_verifier",
                        **values,
                        "revocation_checked": True,
                        "revoked": False,
                    }
                    signature = base64.b64encode(subprocess.run(
                        ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
                        input=canonical_json(signed_payload).encode("utf-8"),
                        check=True, capture_output=True,
                    ).stdout).decode("ascii")
                    receipt = {
                        "algorithm": "rsa-pkcs1v15-sha256", "issuer": "mis-core-test",
                        "key_id": "core-official-data-test",
                        "signed_payload": signed_payload, "signature": signature,
                        "trust_store_hash": trust.trust_store_hash,
                    }
                    return {
                        **receipt,
                        "verification_receipt_id": "verification:official-data",
                        "verification_receipt_hash": canonical_sha256(receipt),
                    }

            class ForgedCoreVerifier(TrustedCoreVerifier):
                def verify_official_data_receipt(self, **values):
                    item = super().verify_official_data_receipt(**values)
                    item["signature"] = base64.b64encode(b"forged").decode("ascii")
                    return item

            with self.assertRaisesRegex(QuantContractError, "signature"):
                SnapshotBuilder().build(
                    provider=provider, request=data_request, source=source,
                    universe=replace(
                        request.universe,
                        membership_by_session={
                            session: request.universe.symbols
                            for session in data_request.trading_calendar
                        },
                    ),
                    artifact_id="art_forged_signature",
                    official_verifier=ForgedCoreVerifier(),
                    official_trust_store=trust,
                    cache=ContentAddressedCache(root / "forged-cache"),
                    run_id=request.core.run_id,
                )

            snapshot, _ = SnapshotBuilder().build(
                provider=provider, request=data_request, source=source,
                universe=replace(
                    request.universe,
                    membership_by_session={
                        session: request.universe.symbols
                        for session in data_request.trading_calendar
                    },
                ),
                artifact_id="art_verified_official",
                official_verifier=TrustedCoreVerifier(),
                official_trust_store=trust,
                cache=ContentAddressedCache(root / "cache"),
                run_id=request.core.run_id,
            )
        self.assertEqual(snapshot.source_mode, "official")
        self.assertIn(
            "official_receipt:receipt_official_reference_test", snapshot.lineage
        )

    def test_stale_snapshot_requires_explicit_refresh(self) -> None:
        request = make_request()
        snapshot, _ = SnapshotBuilder().build(
            provider=make_provider(), request=request.data_request,
            source=request.source, universe=request.universe, artifact_id="art_stale",
        )
        assert_snapshot_fresh(
            snapshot, reference_time="2026-01-17T23:59:59Z", max_age_days=1
        )
        with self.assertRaisesRegex(QuantContractError, "stale"):
            assert_snapshot_fresh(
                snapshot, reference_time="2026-01-20T23:59:59Z", max_age_days=1
            )

    def test_content_addressed_cache_is_immutable_and_verified(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            cache = ContentAddressedCache(Path(temp) / "cache")
            first = cache.put_immutable(b"quant-data-v1")
            second = cache.put_immutable(b"quant-data-v1")
            self.assertTrue(first.created)
            self.assertFalse(second.created)
            self.assertEqual(cache.read_verified(first.content_hash), b"quant-data-v1")
            with self.assertRaises(QuantContractError):
                cache.read_verified("../unsafe")


if __name__ == "__main__":
    unittest.main()
