# Shared openJiuwen Runtime v1

The runtime is pinned to `openjiuwen==0.1.16`, upstream annotated tag
`v0.1.16` (tag object `3a322735253ce43b576620eeba41e7689e883864`),
which peels to source commit `1bd42cfebfc45205cfd81183f8fa7ba254a566d2`.
The downloaded universal wheel hash is frozen in
`template_runtime/openjiuwen-lock-v1.json`.

The adapter is fail closed:

- Python must satisfy `>=3.11,<3.14`.
- The installed distribution must match the exact pin.
- A configured provider adapter must be present.
- A completed result must contain an Artifact-style `output_ref`.
- Prompts, responses, tokens, credentials, or other raw secret-bearing fields
  are rejected and are never written to the runtime ledger.
- Missing dependencies, version mismatch, provider errors, and malformed
  receipts produce `unavailable`, `degraded`, or `failed`; none is reported as
  completed.

Interrupt/resume uses a persisted checkpoint. Tool approval pauses bind an MIS
Approval to an exact action hash. Before contacting the provider, Core consumes
the PreparedAction and commits a durable resume-intent token derived from the
runtime request, checkpoint, action hash and Approval. Provider resume and
reconcile receipts must echo that token; crash recovery is reconcile-only and
never sends resume twice. Resume, reconcile and cancel persistence use a
bounded database owner lease derived from the enforced 30-second gateway
timeout plus a 90-second safety margin. A follower cannot overwrite an active
owner. Cancel arriving behind active resume/reconcile is durably queued, then
the owner sends cancel exactly once after its result is persisted. An expired
owner is recovered through token-bound reconcile without repeating an
uncertain resume or cancel.
Runtime
receipts store only identifiers, references, counts, costs, latency, state, and
hashes.

The current product candidate does not install third-party runtime dependencies
implicitly. Operators install the frozen wheel and dependency lock in a
governed environment, then run compatibility and real-provider acceptance.
Until that evidence exists, product health must continue to report the runtime
as unavailable.

Before installation, run `scripts/verify_openjiuwen_wheel.py <wheel>`. It checks
the frozen filename/SHA-256, distribution/version/Python Metadata and the
presence of Runner, TeamRunner, WorkflowAgent, multi-agent team and workflow
modules without importing or executing third-party code. This structural check
does not replace dependency-closure locking or real provider acceptance.

Online pip target resolution produced six independent 148-package closures,
each with exact distribution URL and SHA-256: CPython 3.11/3.12/3.13 on Darwin
arm64 and Linux x86_64 with glibc 2.28 or newer. The deterministic matrix lives
in `template_runtime/openjiuwen-resolution-lock-matrix-v1.json`; regenerate it
from the six pip reports with
`scripts/generate_openjiuwen_resolution_candidate.py`. Python 3.14 remains an
explicit fail-closed host boundary because the frozen upstream wheel declares
`Requires-Python: >=3.11,<3.14`. Darwin isolated install/import evidence is
local; Linux installation readback remains a required Linux CI gate. A real
configured Agent/Swarm provider receipt remains external.
