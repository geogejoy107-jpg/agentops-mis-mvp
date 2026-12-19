# AgentOps MIS Repository Instructions

These rules apply to every human or AI agent working in this repository.

## 1. Authority Order

Use the following sources for different kinds of truth:

1. **GitHub repository, branch, commit, PR, and test output** for code facts.
2. **AgentOps MIS SQLite/API ledger** for runs, tool calls, approvals, artifacts, evaluations, memory review, and audit facts.
3. **Platform exact matrix, defect ledger, and decisions/backlog** under
   `docs/templates/platform/` for current release, blocker, priority, decision,
   and executable-backlog truth.
4. **Notion MIS Project Ledger and `docs/project/`** as retained historical
   provenance and candidate project deltas; they cannot override item 3.
5. **Chat history** only as source material. It is not a canonical project database.

When sources conflict, stop and reconcile them instead of silently choosing the most convenient one.

## 2. Mandatory Preflight

Before analysis, planning, coding, architecture work, or priority changes, state and verify:

```text
repository:
branch:
commit:
current milestone:
current objective:
relevant approved decisions:
open P0/P1 items:
known risks / unknowns:
```

If branch or commit cannot be verified, write `Unknown` and do not infer current implementation from memory.

## 3. Required Reading Order

Read these files before meaningful work:

1. `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`
2. `docs/templates/platform/DEFECT_LEDGER_V1.md`
3. `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`
4. `docs/project/DECISIONS.md` as retained decision history
5. `docs/project/PROJECT_STATE.md`, `BACKLOG.md`, and `HANDOFF.md` as superseded project history only
6. `PROJECT_SPEC.md`
7. `AGENT_WORKFLOW.md`
8. `BASE_INDEX.md`
9. task-specific specs, code, tests, and audit evidence

Search the existing implementation before adding a parallel path.

## 4. Project Delta Rule

Do not preserve entire answers as project memory. Record only the change relative to existing project state.

Classify each durable item as one of:

```text
Decision | Proposal | Requirement | Task | Risk | Evidence | Question | Handoff
```

Before creating a new item, check whether it:

```text
duplicates | updates | supersedes | conflicts_with
```

New ideas start as `Inbox` or `Proposed`. Only human-reviewed `Approved` or verified `Implemented` items may change canonical project state.

## 5. Execution Rules

- Create and verify an Agent Plan before meaningful changes.
- Manage slow live runtimes, CI, browser builds, and subagent work as asynchronous lanes. Do not sit idle waiting for Hermes/OpenClaw/CI/subagents unless their result is on the immediate critical path; while a lane is running, continue non-overlapping implementation, verification, docs/spec updates, or another independent lane.
- Treat async lane management as a hard execution requirement, not a style preference. If any command, CI run, live runtime, browser build, or subagent is expected to take more than about 60 seconds, immediately switch to another safe useful lane and poll/merge the slow result later.
- After starting any >60s command, CI run, live runtime, browser build, or subagent, schedule the next safe lane before the first poll. Polling first counts as serial waiting unless no independent safe lane exists or the pending result is the immediate critical path.
- In fast product-delivery mode, keep a compact commander board of running lanes, merged results, blockers, and next lane. Merge useful completed lane results immediately; do not wait for every subagent/check to finish before continuing safe mainline work.
- Make the commander board explicit before any intentional wait during substantial product work, especially when Hermes/OpenClaw, CI, browser, or subagent lanes are running.
- If two or more independent work items exist, start or continue another lane before waiting. Serial waiting is allowed only after recording the concrete blocker or no-safe-lane reason.
- Preserve this async execution mode across resumes, context compaction, and heartbeat continuations; resumed threads should continue the active lane board instead of restarting into serial waiting.
- Do not batch-close or parallel-close subagents for tidiness. Close only when resource limits require it, and never make cleanup the critical path while coding/verification can continue.
- In AgentOps MIS fast mode, use subagents, parallel reads/checks, background commands, and independent verification lanes as execution accelerators, not just audit helpers. If a subagent is slow or unavailable, keep the main thread moving on the highest-value safe slice and merge late results when they arrive.
- Use subagents for disjoint implementation, verification, docs/spec, and integration lanes whenever that accelerates delivery; do not reserve them only for late audit/acceptance review.
- Before any intentional wait in substantial product work, state the lane board and the concrete reason no independent safe lane can proceed.
- If a resume, context compaction, or long tool output leaves the thread idle, recover by inspecting active lanes, advancing one independent safe slice, and polling/merging pending lanes afterward.
- Do not let an Agent self-approve its own high-risk plan.
- Keep plan, run, tool, approval, artifact, evaluation, and audit evidence linked.
- Preserve workspace, scope, redaction, confirm-run, and external-write boundaries.
- Never use a status change as a substitute for real execution evidence.
- For AgentOps MIS product-readiness, dogfood, demo, or customer-usefulness claims, use real Hermes/OpenClaw execution whenever the local runtimes are available and explicitly authorized. Mock adapter evidence is CI/offline fallback only, must be labeled as such, and must never be presented as product-level completion.
- Do not commit secrets, raw private transcripts, raw prompts/responses, temporary databases, generated indexes, runtime logs, or caches.

## 6. Verification and Handoff

Run the smallest useful check for the touched surface. Record failures honestly.

At the end of substantive work:

1. update platform current-truth, defect, or decisions/backlog documents only when governed evidence changes their facts;
2. update `docs/project/` history only to correct historical provenance, never to reintroduce a current release or priority claim;
3. write a concise evidence handoff with exact branch and commit in the current platform authority;
4. keep `NOT_RELEASED` until the Final Pack receipt path is genuinely eligible and verified;
5. emit a Project Delta, or explicitly state `No canonical project-state change`.

Detailed operating rules live in `docs/project/PROJECT_OPERATING_RULES.md` and the repo-local skill at `.agents/skills/project-ledger/SKILL.md`.
