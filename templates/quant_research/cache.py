"""Content-addressed market-data cache with no silent update semantics."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re

from .models import QuantContractError


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class CacheReceipt:
    content_hash: str
    relative_path: str
    size_bytes: int
    created: bool


class ContentAddressedCache:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink():
            raise QuantContractError("cache root cannot be a symlink")

    def put_immutable(self, payload: bytes) -> CacheReceipt:
        content_hash = hashlib.sha256(payload).hexdigest()
        target = self._target(content_hash)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists():
            if target.is_symlink() or hashlib.sha256(target.read_bytes()).hexdigest() != content_hash:
                raise QuantContractError("cache hash path is tampered")
            return CacheReceipt(content_hash, str(target.relative_to(self.root)), len(payload), False)
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.chmod(0o600)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return CacheReceipt(content_hash, str(target.relative_to(self.root)), len(payload), True)

    def read_verified(self, content_hash: str) -> bytes:
        target = self._target(content_hash)
        if not target.is_file() or target.is_symlink():
            raise QuantContractError("cache entry is absent or unsafe")
        payload = target.read_bytes()
        if hashlib.sha256(payload).hexdigest() != content_hash:
            raise QuantContractError("cache entry integrity mismatch")
        return payload

    def _target(self, content_hash: str) -> Path:
        if not _SHA256.fullmatch(content_hash):
            raise QuantContractError("cache key must be lowercase sha256")
        target = (self.root / content_hash[:2] / content_hash[2:]).resolve()
        if self.root not in target.parents:
            raise QuantContractError("cache path escaped root")
        return target
