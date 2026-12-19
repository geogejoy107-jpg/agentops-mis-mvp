# Private Host Doctor Action Acceptance

Record date: 2026-07-23.

Classification: **HISTORICAL_PRIVATE_HOST_DOCTOR_EVIDENCE**.

Current candidate state: **NOT_RELEASED**; `canonical=false`.
Release authority: `release_authority=false`.

Historical provenance only: this record does not choose current priority,
installed-version authority, or release status. Current authority is limited to:

- `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`
- `docs/templates/platform/DEFECT_LEDGER_V1.md`
- `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`

Recorded status on 2026-07-23: source implementation and deterministic smoke
were complete; installed preview.41 predated this correction.

## Product Problem

`agentops host doctor` previously returned generic setup instructions even when
the production UI, Owner login and the advanced Tailscale profile were already
ready. A healthy Host therefore told an operator to install and sign in to
Tailscale again. This was misleading and increased the apparent setup cost.

## Contract

For the source slice recorded on 2026-07-23, Doctor actions were derived from
the gates available to that slice:

- a healthy Host with a running Tailscale identity returns no setup actions;
- a missing custom/development UI returns only the bounded build action, while
  a missing managed UI tells the customer to repair or reinstall the package;
- Tailscale guidance appears only when it is unavailable, stopped or missing a
  DNS identity, and is explicitly labeled as an optional private Console path;
- first-Owner bootstrap and stopped-Host recovery actions remain intact;
- the command remains read-only and does not inspect credentials, modify the
  ledger or change network configuration.

## Verification

```bash
python3 -m py_compile agentops_mis_cli/host.py \
  scripts/private_host_doctor_actions_smoke.py
python3 scripts/private_host_doctor_actions_smoke.py
```

The smoke covers ready, missing-UI, missing-Tailscale, stopped-Tailscale and
Owner-bootstrap states without starting a Host or invoking Tailscale.

A read-only source check was also run against the installed release root:

```bash
AGENTOPS_INSTALL_ROOT="$HOME/.local/share/agentops-mis" \
  ./scripts/agentops host doctor
```

The projection reported all gates ready, Host and Human access ready, Tailscale
running with a DNS identity, and an empty `next_actions` list. This command used
the source implementation with installed package metadata; it did not replace
or mutate the installed release.

## Release Boundary

At the 2026-07-23 observation, installed
`v1.6.0-private-host-preview.41` supplied the physical-runtime evidence for
that dated record and still contained the old generic Doctor copy. The record
left exact-package installation and second-device attribution open. Those are
historical open gates, not current instructions; their present disposition and
priority come only from the platform authority documents above.
