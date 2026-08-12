"""Market data provider abstraction with truthful provenance and snapshots."""

from __future__ import annotations

from dataclasses import dataclass
import csv
from datetime import date, datetime, timezone
import hashlib
import io
from pathlib import Path
from typing import Callable, Mapping, Protocol, Sequence
from urllib.parse import urlparse

from .cache import ContentAddressedCache

from .models import (
    MarketBar,
    MarketDataSnapshot,
    MarketDataSource,
    MarketUniverse,
    QuantContractError,
    canonical_json,
    canonical_sha256,
    utc_now,
)
from .trust import CoreReceiptVerifier, require_c0_verifier, require_core_receipt


@dataclass(frozen=True, slots=True)
class DataRequest:
    dataset_id: str
    symbols: tuple[str, ...]
    start_date: str
    end_date: str
    cutoff: str
    trading_calendar: tuple[str, ...]
    max_rows: int = 1_000_000
    max_bytes: int = 256 * 1024 * 1024
    refresh_nonce: str | None = None

    def __post_init__(self) -> None:
        if self.max_rows < 1 or self.max_bytes < 1:
            raise QuantContractError("data request budgets must be positive")


@dataclass(frozen=True, slots=True)
class ProviderReceipt:
    provider_id: str
    dataset_id: str
    source_mode: str
    source_version: str
    request_hash: str
    response_hash: str
    fetched_at: str
    row_count: int
    license: str
    source_uri_redacted: str
    official_receipt_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderResult:
    bars: tuple[MarketBar, ...]
    receipt: ProviderReceipt


class MarketDataProvider(Protocol):
    def fetch(self, request: DataRequest) -> ProviderResult: ...


class OfficialDataReceiptAuthority(Protocol):
    def verify_official_data_receipt(
        self,
        *,
        receipt_id: str,
        provider_id: str,
        dataset_id: str,
        request_hash: str,
        response_sha256: str,
        source_version: str,
        license: str,
        workspace_id: str,
        run_id: str,
    ) -> Mapping[str, object]: ...


def _parse_rfc3339(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise QuantContractError(f"invalid RFC3339 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise QuantContractError("timestamp requires timezone")
    return parsed.astimezone(timezone.utc)


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise QuantContractError(f"invalid session date: {value!r}") from exc


def _bars_from_csv(payload: bytes) -> tuple[MarketBar, ...]:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise QuantContractError("market data must be UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text))
    required = {
        "symbol", "session_date", "available_at", "close", "adjusted_close",
        "volume", "sector", "active", "in_universe", "corporate_action_factor",
    }
    if set(reader.fieldnames or ()) != required:
        raise QuantContractError("market data schema does not match quant-market-bars/v1")
    bars: list[MarketBar] = []
    for line_number, row in enumerate(reader, start=2):
        try:
            bars.append(
                MarketBar(
                    symbol=row["symbol"].strip(),
                    session_date=row["session_date"].strip(),
                    available_at=row["available_at"].strip(),
                    close=float(row["close"]),
                    adjusted_close=float(row["adjusted_close"]),
                    volume=int(row["volume"]),
                    sector=row["sector"].strip(),
                    active=row["active"].strip().lower() == "true",
                    in_universe=row["in_universe"].strip().lower() == "true",
                    corporate_action_factor=float(row["corporate_action_factor"]),
                )
            )
        except (KeyError, ValueError, QuantContractError) as exc:
            raise QuantContractError(f"invalid market data row {line_number}: {exc}") from exc
    return tuple(bars)


class DelimitedFileProvider:
    """Imports an immutable CSV as official/customer/reference data.

    The source mode is explicit.  Calling a file ``official`` is insufficient:
    a governed external integration receipt is mandatory.
    """

    def __init__(
        self,
        path: Path,
        *,
        provider_id: str,
        dataset_id: str,
        source_mode: str,
        license: str,
        official_receipt_id: str | None = None,
    ) -> None:
        self.path = path
        self.provider_id = provider_id
        self.dataset_id = dataset_id
        self.source_mode = source_mode
        self.license = license
        self.official_receipt_id = official_receipt_id
        if source_mode == "official":
            raise QuantContractError(
                "local files and reference fixtures cannot be promoted to official data"
            )
        if source_mode not in {"official", "customer_import", "reference_fixture"}:
            raise QuantContractError("unsupported source_mode")

    def fetch(self, request: DataRequest) -> ProviderResult:
        if request.dataset_id != self.dataset_id:
            raise QuantContractError("requested dataset does not match provider dataset")
        if self.path.is_symlink() or not self.path.is_file():
            raise QuantContractError("market data import must be a regular non-symlink file")
        payload = self.path.read_bytes()
        if len(payload) > request.max_bytes:
            raise QuantContractError("market data import exceeds bounded byte limit")
        bars = _bars_from_csv(payload)
        response_hash = hashlib.sha256(payload).hexdigest()
        receipt = ProviderReceipt(
            provider_id=self.provider_id,
            dataset_id=self.dataset_id,
            source_mode=self.source_mode,
            source_version=response_hash,
            request_hash=canonical_sha256(request),
            response_hash=response_hash,
            fetched_at=utc_now(),
            row_count=len(bars),
            license=self.license,
            source_uri_redacted=f"file://{self.path.name}",
            official_receipt_id=self.official_receipt_id,
        )
        return ProviderResult(bars=bars, receipt=receipt)


class HttpsOfficialProvider:
    """HTTPS official-data adapter with injected downloader and allowlist.

    Credentials stay outside the URL and are represented by an opaque secret
    reference supplied to the downloader integration owned by C0.
    """

    def __init__(
        self,
        *,
        url: str,
        provider_id: str,
        dataset_id: str,
        license: str,
        secret_ref: str | None,
        official_receipt_id: str,
        allowed_hosts: Sequence[str],
        downloader: Callable[[str, str | None], tuple[bytes, Mapping[str, str]]],
    ) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in set(allowed_hosts):
            raise QuantContractError("official provider URL must use HTTPS and an allowlisted host")
        if parsed.username or parsed.password or any(key in parsed.query.lower() for key in ("token=", "key=", "secret=")):
            raise QuantContractError("credentials are forbidden in provider URL")
        if not official_receipt_id:
            raise QuantContractError("official provider requires a governed integration receipt")
        self.url = url
        self.provider_id = provider_id
        self.dataset_id = dataset_id
        self.license = license
        self.secret_ref = secret_ref
        self.official_receipt_id = official_receipt_id
        self.downloader = downloader

    def fetch(self, request: DataRequest) -> ProviderResult:
        if request.dataset_id != self.dataset_id:
            raise QuantContractError("requested dataset does not match official provider")
        payload, headers = self.downloader(self.url, self.secret_ref)
        if len(payload) > request.max_bytes:
            raise QuantContractError("official data response exceeds bounded byte limit")
        bars = _bars_from_csv(payload)
        response_hash = hashlib.sha256(payload).hexdigest()
        source_version = headers.get("etag") or headers.get("last-modified") or response_hash
        return ProviderResult(
            bars=bars,
            receipt=ProviderReceipt(
                provider_id=self.provider_id,
                dataset_id=self.dataset_id,
                source_mode="official",
                source_version=source_version,
                request_hash=canonical_sha256(request),
                response_hash=response_hash,
                fetched_at=utc_now(),
                row_count=len(bars),
                license=self.license,
                source_uri_redacted=f"https://{urlparse(self.url).hostname}/<redacted>",
                official_receipt_id=self.official_receipt_id,
            ),
        )


@dataclass(frozen=True, slots=True)
class DataQualityReport:
    schema_version: str
    row_count: int
    symbols: tuple[str, ...]
    first_session: str
    last_session: str
    duplicates: int
    missing_sessions_by_symbol: Mapping[str, int]
    corporate_action_rows: int
    future_availability_rows: int
    inactive_rows: int
    passed: bool


class SnapshotBuilder:
    def __init__(self) -> None:
        """Build non-authoritative snapshots without accepting caller trust."""

        self.__core_receipt_verifier: CoreReceiptVerifier | None = None

    @classmethod
    def _for_authority_root(
        cls, verifier: CoreReceiptVerifier,
    ) -> "SnapshotBuilder":
        """Internal composition hook; production callers use the service root."""

        instance = cls()
        instance.__core_receipt_verifier = require_c0_verifier(verifier)
        return instance

    def _bind_authority_root(self, verifier: CoreReceiptVerifier) -> None:
        self.__core_receipt_verifier = require_c0_verifier(verifier)

    def build(
        self,
        *,
        provider: MarketDataProvider,
        request: DataRequest,
        source: MarketDataSource,
        universe: MarketUniverse,
        artifact_id: str,
        official_authority: OfficialDataReceiptAuthority | None = None,
        run_id: str | None = None,
        runtime_output_hashes: Mapping[str, str] | None = None,
        cache: ContentAddressedCache | None = None,
    ) -> tuple[MarketDataSnapshot, DataQualityReport]:
        if source.source_mode == "official" and not isinstance(provider, HttpsOfficialProvider):
            raise QuantContractError("official data requires the governed HTTPS provider")
        if source.source_mode in {"official", "customer_import"}:
            if not request.refresh_nonce or cache is None:
                raise QuantContractError(
                    "production data requires an explicit refresh nonce and immutable cache"
                )
        result = provider.fetch(request)
        verification: Mapping[str, object] | None = None
        if result.receipt.source_mode != source.source_mode:
            raise QuantContractError("provider receipt source mode does not match source declaration")
        if result.receipt.dataset_id != source.dataset_id:
            raise QuantContractError("provider receipt dataset does not match source declaration")
        if result.receipt.official_receipt_id != source.official_receipt_id:
            raise QuantContractError("provider integration receipt does not match source declaration")
        if source.source_mode == "official":
            if (
                official_authority is None
                or self.__core_receipt_verifier is None
                or not source.official_receipt_id
            ):
                raise QuantContractError(
                    "official data requires trusted MIS receipt verification"
                )
            verification = official_authority.verify_official_data_receipt(
                receipt_id=source.official_receipt_id,
                provider_id=result.receipt.provider_id,
                dataset_id=result.receipt.dataset_id,
                request_hash=result.receipt.request_hash,
                response_sha256=result.receipt.response_hash,
                source_version=result.receipt.source_version,
                license=result.receipt.license,
                workspace_id=universe.workspace_id,
                run_id=run_id or "",
            )
            source_binding = {
                "receipt_id": source.official_receipt_id,
                "provider_id": result.receipt.provider_id,
                "dataset_id": result.receipt.dataset_id,
                "response_sha256": result.receipt.response_hash,
                "source_version": result.receipt.source_version,
                "license": result.receipt.license,
                "workspace_id": universe.workspace_id,
                "run_id": run_id or "",
                "request_hash": result.receipt.request_hash,
            }
            raw_payload = verification.get("payload") if isinstance(verification, Mapping) else None
            verification_receipt_id = (
                str(raw_payload.get("verification_receipt_id"))
                if isinstance(raw_payload, Mapping) else ""
            )
            if not verification_receipt_id:
                raise QuantContractError("official MIS receipt envelope lacks a verification id")
            data_binding_hash = canonical_sha256(source_binding)
            trusted_verification = require_core_receipt(
                verification,
                verifier=self.__core_receipt_verifier,
                purpose="quant.core.official_data.receipt",
                bindings={
                    **source_binding,
                    "decision": "accept",
                    "revocation_checked": True,
                    "revoked": False,
                    "verification_receipt_id": verification_receipt_id,
                    "data_binding_hash": data_binding_hash,
                },
            )
        if request.max_rows < 1 or len(result.bars) > request.max_rows:
            raise QuantContractError("provider result exceeds the bounded row limit")
        cutoff = _parse_rfc3339(request.cutoff)
        start = _parse_date(request.start_date)
        end = _parse_date(request.end_date)
        if start > end:
            raise QuantContractError("data request start_date is after end_date")
        expected_sessions = tuple(
            session for session in request.trading_calendar
            if start <= _parse_date(session) <= end
        )
        if not expected_sessions or tuple(sorted(set(expected_sessions))) != expected_sessions:
            raise QuantContractError("trading_calendar must be non-empty, unique and ordered")
        if source.source_mode in {"official", "customer_import"} and set(
            universe.membership_by_session
        ) != set(expected_sessions):
            raise QuantContractError(
                "production data requires complete governed point-in-time membership"
            )
        requested = set(request.symbols)
        if requested != set(universe.symbols):
            raise QuantContractError("request symbols must exactly match the point-in-time universe")
        seen: set[tuple[str, str]] = set()
        duplicates = 0
        future_rows = 0
        filtered: list[MarketBar] = []
        sessions_by_symbol: dict[str, set[str]] = {symbol: set() for symbol in request.symbols}
        corporate_actions = 0
        inactive_rows = 0
        for bar in result.bars:
            session = _parse_date(bar.session_date)
            available = _parse_rfc3339(bar.available_at)
            if bar.symbol not in requested or session < start or session > end:
                continue
            key = (bar.symbol, bar.session_date)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            if available > cutoff:
                future_rows += 1
                continue
            expected_adjusted = bar.close * bar.corporate_action_factor
            if abs(expected_adjusted - bar.adjusted_close) > max(1e-8, abs(expected_adjusted) * 1e-8):
                raise QuantContractError("corporate action factor does not reconcile adjusted_close")
            if bar.corporate_action_factor != 1.0:
                corporate_actions += 1
            if not bar.active:
                inactive_rows += 1
            expected_members = set(universe.membership_by_session.get(bar.session_date, universe.symbols))
            if bar.in_universe != (bar.symbol in expected_members):
                raise QuantContractError("provider membership differs from governed point-in-time universe")
            if not bar.in_universe:
                continue
            sessions_by_symbol[bar.symbol].add(bar.session_date)
            filtered.append(bar)
        if duplicates:
            raise QuantContractError("duplicate symbol/session rows are forbidden")
        if future_rows:
            raise QuantContractError("rows unavailable at cutoff are forbidden")
        if not filtered:
            raise QuantContractError("snapshot contains no eligible rows")
        all_sessions = sorted({bar.session_date for bar in filtered})
        if tuple(all_sessions) != expected_sessions:
            raise QuantContractError("observed sessions do not match the explicit trading calendar")
        missing = {
            symbol: sum(
                1 for session in expected_sessions
                if symbol in set(universe.membership_by_session.get(session, universe.symbols))
                and session not in sessions
            )
            for symbol, sessions in sessions_by_symbol.items()
        }
        if any(value for value in missing.values()):
            raise QuantContractError("missing sessions require explicit upstream remediation")
        ordered = tuple(sorted(filtered, key=lambda item: (item.session_date, item.symbol)))
        quality = DataQualityReport(
            schema_version="quant-data-quality/v1",
            row_count=len(ordered),
            symbols=tuple(sorted(requested)),
            first_session=all_sessions[0],
            last_session=all_sessions[-1],
            duplicates=duplicates,
            missing_sessions_by_symbol=missing,
            corporate_action_rows=corporate_actions,
            future_availability_rows=future_rows,
            inactive_rows=inactive_rows,
            passed=True,
        )
        content_payload = {
            "schema_version": "quant-market-snapshot/v1",
            "dataset_id": request.dataset_id,
            "cutoff": request.cutoff,
            "source_version": result.receipt.source_version,
            "bars": ordered,
            "runtime_output_hashes": dict(runtime_output_hashes or {}),
        }
        content_hash = canonical_sha256(content_payload)
        if cache is not None:
            cache_payload = canonical_json(content_payload).encode("utf-8")
            cache_receipt = cache.put_immutable(cache_payload)
            if (
                cache_receipt.content_hash != content_hash
                or cache.read_verified(content_hash) != cache_payload
            ):
                raise QuantContractError("snapshot cache readback failed")
        snapshot_id = f"qsn_{content_hash[:24]}"
        lineage = (
            f"provider:{result.receipt.provider_id}",
            f"dataset:{result.receipt.dataset_id}",
            f"source_version:{result.receipt.source_version}",
            f"request:{result.receipt.request_hash}",
            f"response:{result.receipt.response_hash}",
        )
        if result.receipt.official_receipt_id:
            lineage += (f"official_receipt:{result.receipt.official_receipt_id}",)
        snapshot = MarketDataSnapshot(
            snapshot_id=snapshot_id,
            workspace_id=universe.workspace_id,
            project_id=universe.project_id,
            source_id=source.source_id,
            universe_id=universe.universe_id,
            cutoff=request.cutoff,
            source_mode=result.receipt.source_mode,
            source_version=result.receipt.source_version,
            dataset_id=request.dataset_id,
            request_hash=result.receipt.request_hash,
            content_hash=content_hash,
            row_count=len(ordered),
            bars=ordered,
            lineage=lineage,
            quality_report_hash=canonical_sha256(quality),
            artifact_id=artifact_id,
            created_at=result.receipt.fetched_at,
            runtime_output_hashes=dict(runtime_output_hashes or {}),
            official_verification_receipt_id=(
                str(trusted_verification["verification_receipt_id"]) if verification else None
            ),
            official_verification_receipt_hash=(
                str(trusted_verification["verification_receipt_hash"]) if verification else None
            ),
            official_data_binding_hash=(
                str(trusted_verification["data_binding_hash"]) if verification else None
            ),
        )
        return snapshot, quality


def assert_snapshot_fresh(
    snapshot: MarketDataSnapshot,
    *,
    reference_time: str,
    max_age_days: int,
) -> None:
    """Propagate stale snapshot state instead of silently refreshing it."""

    if max_age_days < 0:
        raise QuantContractError("max_age_days cannot be negative")
    cutoff = _parse_rfc3339(snapshot.cutoff)
    reference = _parse_rfc3339(reference_time)
    age_seconds = (reference - cutoff).total_seconds()
    if age_seconds < 0:
        raise QuantContractError("snapshot cutoff cannot be after reference_time")
    if age_seconds > max_age_days * 86400:
        raise QuantContractError("market data snapshot is stale; explicit refresh is required")
