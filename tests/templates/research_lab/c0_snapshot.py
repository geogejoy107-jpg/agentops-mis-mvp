"""Immutable C0 test dependency exported from the reviewed implementation commit."""

from __future__ import annotations

import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

C0_IMPLEMENTATION_COMMIT = "aa667fcc012a5eed4a6e823741d8867f750417a1"


@contextmanager
def exported_c0(root: Path) -> Iterator[Path]:
    repository = root.parent / "agentops-mis-template-platform-runtime"
    if not (repository / ".git").exists():
        raise AssertionError("exact C0 platform runtime checkout is required")
    # Export the immutable object directly.  Requiring a sibling worktree's
    # mutable HEAD/index to remain frozen serializes otherwise independent C0
    # and C1 work and can accidentally import no additional assurance: neither
    # HEAD nor the index participates in `git archive <exact-object>`.
    object_type = subprocess.run(
        ("git", "cat-file", "-t", C0_IMPLEMENTATION_COMMIT),
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    resolved = subprocess.run(
        ("git", "rev-parse", f"{C0_IMPLEMENTATION_COMMIT}^{{commit}}"),
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if object_type != "commit" or resolved != C0_IMPLEMENTATION_COMMIT:
        raise AssertionError("C0 implementation dependency is not the exact commit object")
    with tempfile.TemporaryDirectory(prefix="research-c0-export-") as raw:
        destination = Path(raw)
        archive = destination / "c0.tar"
        subprocess.run(("git", "archive", "--format=tar", f"--output={archive}", C0_IMPLEMENTATION_COMMIT), cwd=repository, check=True)
        export = destination / "source"
        export.mkdir()
        with tarfile.open(archive, "r:") as handle:
            for member in handle.getmembers():
                target = (export / member.name).resolve()
                if export.resolve() not in target.parents and target != export.resolve():
                    raise AssertionError("C0 archive path escapes export root")
            handle.extractall(export)
        yield export
