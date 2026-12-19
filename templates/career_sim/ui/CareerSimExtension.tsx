import React, { FormEvent, useEffect, useMemo, useState } from "react";
import "./career-sim.css";

export type CareerSurfaceState =
  | "loading"
  | "empty"
  | "ready"
  | "degraded"
  | "error"
  | "recovery"
  | "permission_denied";

export type CareerSurfaceId =
  | "home"
  | "profiles"
  | "episodes"
  | "episode-create"
  | "timeline"
  | "state"
  | "events"
  | "decisions"
  | "energy"
  | "relationships"
  | "skills-health-wealth"
  | "risks"
  | "reviews"
  | "promotions"
  | "replay"
  | "benchmark"
  | "reports"
  | "memory"
  | "runtime-health"
  | "settings";

function currentCareerSurface(): CareerSurfaceId {
  if (typeof window === "undefined") return "home";
  const candidate = window.location.pathname.split("/").filter(Boolean).at(-1);
  return SURFACES.some((item) => item.id === candidate)
    ? candidate as CareerSurfaceId
    : "home";
}

export interface CareerApiError {
  code: string;
  message: string;
  recovery?: string;
}

export interface CareerView {
  surface: CareerSurfaceId;
  state: CareerSurfaceState;
  title: string;
  summary?: Record<string, string | number | boolean>;
  items: Array<Record<string, unknown>>;
  error?: CareerApiError;
  degradedReason?: string;
  actionsBoundToMisCore: true;
}

export interface CareerActionInput {
  actionId: string;
  reason: string;
  expectedStateHash: string;
  allocation: {
    performance: number;
    learning: number;
    relationships: number;
    recovery: number;
  };
}

export interface CareerClient {
  resolveProfile(profileId: string): Promise<Record<string, unknown>>;
  readSurface(surface: CareerSurfaceId, episodeId?: string): Promise<CareerView>;
  createEpisode(input: {
    profile: Record<string, unknown>;
    seed: number;
    coreProjectId: string;
    coreTaskId: string;
    corePlanId: string;
    coreRunId: string;
  }): Promise<{ episodeId: string }>;
  submitAction(episodeId: string, action: CareerActionInput): Promise<CareerView>;
  resumeEpisode(episodeId: string): Promise<CareerView>;
  replayEpisode(episodeId: string): Promise<CareerView>;
  runBenchmark(profileId: string, seeds: number[]): Promise<CareerView>;
  proposeMemory(episodeId: string, summary: string, sourceRefs: string[]): Promise<CareerView>;
  readReport(episodeId: string, terminalAcceptanceReceiptId?: string): Promise<CareerView>;
  exportOfficialSubmission(episodeId: string, terminalAcceptanceReceiptId: string): Promise<CareerView>;
}

const API_ROOT = "/api/v1/templates/career_sim";
const OFFICIAL_PROFILE_ID = "bdci_2026_career";
const REFERENCE_PROFILE_ID = "career_reference_v1";

async function requestJson(fetcher: typeof fetch, path: string, init?: RequestInit): Promise<any> {
  const response = await fetcher(`${API_ROOT}${path}`, {
    credentials: "same-origin",
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  const body = await response.json();
  if (body.api_version !== "career-api/v1") throw new Error(body.message ?? `Career API ${response.status}`);
  const truthfulDegraded = response.status === 503
    && body.false_success_omitted === true
    && body.view?.state === "degraded";
  if (!response.ok && !truthfulDegraded) throw new Error(body.message ?? `Career API ${response.status}`);
  return body;
}

export function createCareerHttpClient(
  governance: {
    coreRunId: string;
    resolveProfile(profileId: string): Promise<Record<string, unknown>>;
  },
  fetcher: typeof fetch = fetch,
): CareerClient {
  let activeCoreRunId = governance.coreRunId;
  const readSurface = async (surface: CareerSurfaceId, episodeId?: string): Promise<CareerView> => {
    const suffix = episodeId ? `?episode_id=${encodeURIComponent(episodeId)}` : "";
    const body = await requestJson(fetcher, `/surfaces/${surface}${suffix}`);
    return body.view;
  };
  return {
    readSurface,
    resolveProfile: governance.resolveProfile,
    async createEpisode(input) {
      activeCoreRunId = input.coreRunId;
      const body = await requestJson(fetcher, "/episodes", { method: "POST", body: JSON.stringify({
        profile: input.profile,
        seed: input.seed, core_project_id: input.coreProjectId,
        core_task_id: input.coreTaskId, core_plan_id: input.corePlanId, core_run_id: input.coreRunId,
      }) });
      return { episodeId: body.snapshot.episode_id };
    },
    async submitAction(episodeId, action) {
      const wireAction = {
        action_id: action.actionId, reason: action.reason,
        expected_state_hash: action.expectedStateHash, allocation: action.allocation,
      };
      const actionBinding = JSON.stringify([episodeId, wireAction]);
      const digest = await crypto.subtle.digest(
        "SHA-256", new TextEncoder().encode(actionBinding),
      );
      const idempotencyKey = `ui:${Array.from(new Uint8Array(digest), (byte) =>
        byte.toString(16).padStart(2, "0")).join("")}`;
      const prepared = await requestJson(fetcher, `/episodes/${episodeId}/actions/prepare`, {
        method: "POST", body: JSON.stringify({ action: wireAction, core_run_id: activeCoreRunId, idempotency_key: idempotencyKey }),
      });
      if (prepared.prepared.approval_required && prepared.prepared.approval_status !== "approved") {
        return {
          surface: "decisions", state: "recovery", title: "Approval required",
          items: [prepared.prepared],
          error: {
            code: "career_approval_pending",
            message: "The exact PreparedAction is waiting for a human MIS Core decision.",
            recovery: "Resume after the approval is approved; do not launch another action.",
          },
          actionsBoundToMisCore: true,
        };
      }
      const body = await requestJson(fetcher, `/episodes/${episodeId}/steps`, { method: "POST", body: JSON.stringify({
        action: wireAction, core_run_id: activeCoreRunId, idempotency_key: idempotencyKey,
        runtime_receipt_id: prepared.prepared.runtime_receipt_id,
        prepared_action_id: prepared.prepared.prepared_action_id,
        approval_id: prepared.prepared.approval_id,
      }) });
      return body.view ?? readSurface("state", episodeId);
    },
    async resumeEpisode(episodeId) {
      await requestJson(fetcher, `/episodes/${episodeId}/resume`, { method: "POST" });
      return readSurface("state", episodeId);
    },
    async replayEpisode(episodeId) {
      const body = await requestJson(fetcher, `/episodes/${episodeId}/replay?core_run_id=${encodeURIComponent(activeCoreRunId)}`, { method: "POST" });
      return body.view ?? readSurface("replay", episodeId);
    },
    async runBenchmark(profileId, seeds) {
      const profile = await governance.resolveProfile(profileId);
      const body = await requestJson(fetcher, "/benchmarks", { method: "POST", body: JSON.stringify({ profile, seeds }) });
      return body.view;
    },
    async proposeMemory(episodeId, summary, sourceRefs) {
      const body = await requestJson(fetcher, `/episodes/${episodeId}/memory`, { method: "POST", body: JSON.stringify({ summary, source_refs: sourceRefs }) });
      return body.view;
    },
    async readReport(episodeId, terminalAcceptanceReceiptId) {
      const suffix = terminalAcceptanceReceiptId
        ? `?terminal_acceptance_receipt_id=${encodeURIComponent(terminalAcceptanceReceiptId)}`
        : "";
      const body = await requestJson(fetcher, `/episodes/${episodeId}/report${suffix}`);
      return {
        surface: "reports", state: "ready", title: "Governed Career report",
        items: [body.report], actionsBoundToMisCore: true,
      };
    },
    async exportOfficialSubmission(episodeId, terminalAcceptanceReceiptId) {
      const body = await requestJson(fetcher, `/episodes/${episodeId}/submission`, {
        method: "POST",
        body: JSON.stringify({ terminal_acceptance_receipt_id: terminalAcceptanceReceiptId }),
      });
      return {
        surface: "reports", state: "ready", title: "Official Career submission",
        items: [body.submission], actionsBoundToMisCore: true,
      };
    },
  };
}

const SURFACES: ReadonlyArray<{ id: CareerSurfaceId; label: string }> = [
  { id: "home", label: "Career Home" },
  { id: "profiles", label: "Profiles" },
  { id: "episodes", label: "Episodes" },
  { id: "episode-create", label: "Episode Create / Configure" },
  { id: "timeline", label: "Monthly Timeline" },
  { id: "state", label: "Current State" },
  { id: "events", label: "Events / Inbox" },
  { id: "decisions", label: "Decision Workspace" },
  { id: "energy", label: "Energy Allocation" },
  { id: "relationships", label: "Relationships" },
  { id: "skills-health-wealth", label: "Skills / Health / Wealth" },
  { id: "risks", label: "Risk Register" },
  { id: "reviews", label: "Performance Reviews" },
  { id: "promotions", label: "Promotion History" },
  { id: "replay", label: "Replay" },
  { id: "benchmark", label: "Benchmark" },
  { id: "reports", label: "Reports" },
  { id: "memory", label: "Memory" },
  { id: "runtime-health", label: "Runtime Health" },
  { id: "settings", label: "Settings" },
] as const;

function StatePanel({ view, retry }: { view: CareerView; retry: () => void }) {
  if (view.state === "loading") return <div role="status">Loading Career state…</div>;
  if (view.state === "permission_denied") {
    return <div role="alert">Permission denied. Request the required MIS Core permission.</div>;
  }
  if (view.state === "error" || view.state === "recovery") {
    return (
      <div role="alert">
        <strong>{view.error?.code ?? "career_unknown_error"}</strong>
        <p>{view.error?.message ?? "Career surface failed."}</p>
        {view.error?.recovery && <p>{view.error.recovery}</p>}
        <button type="button" onClick={retry}>Retry readback</button>
      </div>
    );
  }
  return null;
}

function JsonItems({ items }: { items: CareerView["items"] }) {
  if (!items.length) return <p>No records in this workspace scope.</p>;
  return (
    <ol>
      {items.map((item, index) => (
        <li key={String(item.id ?? item.episode_id ?? index)}>
          <pre>{JSON.stringify(item, null, 2)}</pre>
        </li>
      ))}
    </ol>
  );
}

function EpisodeCreate({ client, onCreated }: { client: CareerClient; onCreated: (id: string) => void }) {
  const [error, setError] = useState<string>();
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    try {
      const profileId = String(data.get("profileId"));
      const profile = await client.resolveProfile(profileId);
      if (profile.profile_id !== profileId) throw new Error("Resolved profile id mismatch");
      const result = await client.createEpisode({
        profile,
        seed: Number(data.get("seed")),
        coreProjectId: String(data.get("coreProjectId")),
        coreTaskId: String(data.get("coreTaskId")),
        corePlanId: String(data.get("corePlanId")),
        coreRunId: String(data.get("coreRunId")),
      });
      onCreated(result.episodeId);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Episode creation failed");
    }
  }
  return (
    <form onSubmit={submit}>
      <label>
        Profile
        <select name="profileId" defaultValue={REFERENCE_PROFILE_ID} required>
          <option value={REFERENCE_PROFILE_ID}>Offline reference (reproducible, non-official)</option>
          <option value={OFFICIAL_PROFILE_ID}>BDCI 2026 official (requires configured resources)</option>
        </select>
      </label>
      <p>The official profile never falls back to the offline reference simulator.</p>
      <label>Seed <input name="seed" type="number" defaultValue="2026" required /></label>
      <label>Project ref <input name="coreProjectId" placeholder="project:…" required /></label>
      <label>Task ref <input name="coreTaskId" placeholder="task:…" required /></label>
      <label>Plan ref <input name="corePlanId" placeholder="plan:…" required /></label>
      <label>Run ref <input name="coreRunId" placeholder="run:…" required /></label>
      <button type="submit">Create governed episode</button>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

function EpisodeActions({
  client,
  surface,
  episodeId,
  stateHash,
  refresh,
}: {
  client: CareerClient;
  surface: CareerSurfaceId;
  episodeId?: string;
  stateHash?: string;
  refresh: (next?: CareerView) => void;
}) {
  if (!episodeId) return <p>Select or create an episode first.</p>;
  if (surface === "replay") {
    return <button type="button" onClick={() => client.replayEpisode(episodeId).then(refresh)}>Replay and verify hash</button>;
  }
  if (surface === "timeline" || surface === "state") {
    return <button type="button" onClick={() => client.resumeEpisode(episodeId).then(refresh)}>Resume from persistent state</button>;
  }
  if (surface === "decisions" || surface === "energy") {
    return (
      <button
        type="button"
        disabled={!stateHash}
        onClick={() => stateHash && client.submitAction(episodeId, {
          actionId: "focus_performance",
          reason: "Human-confirmed action from Decision Workspace",
          expectedStateHash: stateHash,
          allocation: { performance: 45, learning: 20, relationships: 20, recovery: 15 },
        }).then(refresh)}
      >
        Prepare action from current readback
      </button>
    );
  }
  return null;
}

function ReportActions({
  client, episodeId, refresh,
}: {
  client: CareerClient;
  episodeId?: string;
  refresh: (view: CareerView) => void;
}) {
  if (!episodeId) return <p>Select or create an episode first.</p>;
  async function exportSubmission(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const receiptId = String(new FormData(event.currentTarget).get("terminalReceiptId") ?? "");
    if (!receiptId) return;
    refresh(await client.exportOfficialSubmission(episodeId!, receiptId));
  }
  return (
    <div>
      <button type="button" onClick={() => client.readReport(episodeId).then(refresh)}>
        Build governed report
      </button>
      <form onSubmit={exportSubmission}>
        <label>
          Core terminal acceptance receipt
          <input name="terminalReceiptId" required />
        </label>
        <button type="submit">Export official submission</button>
      </form>
    </div>
  );
}

export function CareerSimExtension({
  client,
  initialSurface,
  initialEpisodeId,
}: {
  client?: CareerClient;
  initialSurface?: CareerSurfaceId;
  initialEpisodeId?: string;
}) {
  const startingSurface = initialSurface ?? currentCareerSurface();
  const activeClient = useMemo(() => client ?? createCareerHttpClient({
    coreRunId: "",
    async resolveProfile(profileId: string) {
      const body = await requestJson(fetch, `/profiles/${encodeURIComponent(profileId)}`);
      return body.profile;
    },
  }), [client]);
  const [surface, setSurface] = useState<CareerSurfaceId>(startingSurface);
  const [episodeId, setEpisodeId] = useState<string | undefined>(initialEpisodeId);
  const [view, setView] = useState<CareerView>({
    surface: startingSurface,
    state: "loading",
    title: "Career Sim",
    items: [],
    actionsBoundToMisCore: true,
  });

  const label = useMemo(() => SURFACES.find((item) => item.id === surface)?.label ?? surface, [surface]);
  const load = () => {
    setView((current) => ({ ...current, surface, title: label, state: "loading" }));
    void activeClient.readSurface(surface, episodeId).then(setView).catch((cause) => setView({
      surface,
      state: "error",
      title: label,
      items: [],
      error: { code: "career_surface_read_failed", message: cause instanceof Error ? cause.message : "Read failed" },
      actionsBoundToMisCore: true,
    }));
  };
  useEffect(load, [activeClient, episodeId, label, surface]);
  useEffect(() => {
    const onPopState = () => setSurface(currentCareerSurface());
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  return (
    <section className="career-sim" aria-label="Career Sim">
      <header>
        <h1>{label}</h1>
        <p>Episode: {episodeId ?? "none"}</p>
        {view.state === "degraded" && <p role="status">Degraded: {view.degradedReason}</p>}
      </header>
      <nav aria-label="Career surfaces">
        {SURFACES.map((item) => (
          <button key={item.id} type="button" aria-current={surface === item.id ? "page" : undefined} onClick={() => {
            setSurface(item.id);
            if (typeof window !== "undefined") {
              window.history.pushState({}, "", `/solutions/career_sim/${item.id}${window.location.search}`);
            }
          }}>
            {item.label}
          </button>
        ))}
      </nav>
      <StatePanel view={view} retry={load} />
      {surface === "episode-create" && <EpisodeCreate client={activeClient} onCreated={(id) => { setEpisodeId(id); setSurface("state"); }} />}
      {surface === "benchmark" && (
        <button type="button" onClick={() => activeClient.runBenchmark(REFERENCE_PROFILE_ID, [7, 11, 19]).then(setView)}>
          Run three-seed benchmark
        </button>
      )}
      <EpisodeActions
        client={activeClient}
        surface={surface}
        episodeId={episodeId}
        stateHash={typeof view.summary?.state_hash === "string" ? view.summary.state_hash : undefined}
        refresh={(next) => next ? setView(next) : load()}
      />
      {surface === "reports" && (
        <ReportActions client={activeClient} episodeId={episodeId} refresh={setView} />
      )}
      {view.state === "ready" || view.state === "degraded" || view.state === "empty" ? <JsonItems items={view.items} /> : null}
      <footer>All mutations require MIS Core identity, permission, Run and receipt bindings.</footer>
    </section>
  );
}

export const careerSimUiContract = {
  contractVersion: "career-ui/v1",
  routePrefix: "/solutions/career_sim/",
  surfaces: SURFACES,
  states: ["loading", "empty", "ready", "degraded", "error", "recovery", "permission_denied"],
  officialSimulatorFallback: false,
} as const;
