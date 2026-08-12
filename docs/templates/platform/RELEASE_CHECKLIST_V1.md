# Template Platform v1 Release Checklist

This is a candidate checklist, not a release receipt. Canonical promotion,
main merge, tag and deployment remain prohibited until every applicable gate
passes on the exact integration commit.

- Verify the final-pack SHA256 and the frozen contract/base SHAs.
- Verify C0/C1/C2/C3 commit ancestry and independent review PASS receipts.
- Run Python 3.11 and 3.14 suites; run schema tests with jsonschema installed.
- Run `npm ci`, production build, npm audit and browser E2E on the exact commit.
- Run `scripts/template_platform_http_smoke.py` against a temporary and deployed
  origin; verify machine read/write scope separation and all security headers.
- Exercise migration upgrade, forced failure, backup readback, rollback and
  single-use restore.
- Exercise runtime unavailable, exact-pin provider, interrupt, checkpoint,
  forged Approval/PreparedAction, resume, cancel, reconcile and restart.
- Run cross-template namespace, workspace, permission and evidence isolation.
- Verify CSP/security headers at the deployed origin; run secret/dependency/SBOM
  scans and inspect all exceptions.
- Verify workspace metrics contain token/cost/latency and queue/lifecycle counts
  without raw payloads, secrets, prompts or responses.
- Generate exact source/build/profile/migration/test/evidence SHA256 files and
  generate the external RC SBOM with
  `python3 scripts/generate_template_sbom.py --source-commit $(git rev-parse HEAD) --output /tmp/SBOM_RC.json`.
  The tracked candidate intentionally retains a non-self-referential source
  placeholder; only the external artifact may claim the exact commit, and its
  printed SHA256 must be read back before promotion.
- Obtain real Research, Career and Quant integration receipts. Mock/fixture
  receipts must remain labelled and cannot satisfy these gates.
- Create MIS Artifact/Evaluation/Handoff records, then independently read back
  every ID and content hash.
- Prepare the PR; only after governed approval and branch checks may it be
  merged, tagged or deployed. Read back deployed health/version/migrations.
