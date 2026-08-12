import React, { FormEvent, useEffect, useMemo, useState } from "react";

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
  readSurface(surface: CareerSurfaceId, episodeId?: string): Promise<CareerView>;
  createEpisode(input: {
    profileId: string;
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
}

const API_ROOT = "/api/v1/templates/career_sim";

async function requestJson(fetcher: typeof fetch, path: string, init?: RequestInit): Promise<any> {
  const response = await fetcher(`${API_ROOT}${path}`, {
    credentials: "same-origin",
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  const body = await response.json();
  if (!response.ok || body.api_version !== "career-api/v1") throw new Error(body.message ?? `Career API ${response.status}`);
  return body;
}

export function createCareerHttpClient(
  governance: { coreRunId: string },
  fetcher: typeof fetch = fetch,
): CareerClient {
  const readSurface = async (surface: CareerSurfaceId, episodeId?: string): Promise<CareerView> => {
    const suffix = episodeId ? `?episode_id=${encodeURIComponent(episodeId)}` : "";
    const body = await requestJson(fetcher, `/surfaces/${surface}${suffix}`);
    return body.view;
  };
  const profile = (profileId: string) => ({
    profile_id: profileId, version: "1.0.0", months: 48,
    starting_role: "associate", starting_wealth: 100, monthly_income: 100,
    monthly_expense: 60, model_budget_usd: 3, max_model_calls_per_month: 7,
    simulator_mode: "reference", simulator_version: "career-reference-simulator/1.0.0",
  });
  return {
    readSurface,
    async createEpisode(input) {
      const body = await requestJson(fetcher, "/episodes", { method: "POST", body: JSON.stringify({
        profile: profile(input.profileId),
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
      const idempotencyKey = `ui:${episodeId}:${crypto.randomUUID()}`;
      const prepared = await requestJson(fetcher, `/episodes/${episodeId}/actions/prepare`, {
        method: "POST", body: JSON.stringify({ action: wireAction, core_run_id: governance.coreRunId, idempotency_key: idempotencyKey }),
      });
      const body = await requestJson(fetcher, `/episodes/${episodeId}/steps`, { method: "POST", body: JSON.stringify({
        action: wireAction, core_run_id: governance.coreRunId, idempotency_key: idempotencyKey,
        runtime_receipt_id: prepared.prepared.runtime_receipt_id,
        prepared_action_id: prepared.prepared.prepared_action_id,
        approval_id: prepared.prepared.approval_id,
      }) });
      return body.view ?? readSurface("state", episodeId);
    },
    async resumeEpisode(episodeId) { return readSurface("state", episodeId); },
    async replayEpisode(episodeId) {
      const body = await requestJson(fetcher, `/episodes/${episodeId}/replay?core_run_id=${encodeURIComponent(governance.coreRunId)}`, { method: "POST" });
      return body.view ?? readSurface("replay", episodeId);
    },
    async runBenchmark(profileId, seeds) {
      const body = await requestJson(fetcher, "/benchmarks", { method: "POST", body: JSON.stringify({ profile: profile(profileId), seeds }) });
      return body.view;
    },
    async proposeMemory(episodeId, summary, sourceRefs) {
      const body = await requestJson(fetcher, `/episodes/${episodeId}/memory`, { method: "POST", body: JSON.stringify({ summary, source_refs: sourceRefs }) });
      return body.view;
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
      const result = await client.createEpisode({
        profileId: String(data.get("profileId")),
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
      <label>Profile <input name="profileId" defaultValue="bdci_2026_career" required /></label>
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

export function CareerSimExtension({
  client,
  initialSurface = "home",
  initialEpisodeId,
}: {
  client: CareerClient;
  initialSurface?: CareerSurfaceId;
  initialEpisodeId?: string;
}) {
  const [surface, setSurface] = useState<CareerSurfaceId>(initialSurface);
  const [episodeId, setEpisodeId] = useState<string | undefined>(initialEpisodeId);
  const [view, setView] = useState<CareerView>({
    surface: initialSurface,
    state: "loading",
    title: "Career Sim",
    items: [],
    actionsBoundToMisCore: true,
  });

  const label = useMemo(() => SURFACES.find((item) => item.id === surface)?.label ?? surface, [surface]);
  const load = () => {
    setView((current) => ({ ...current, surface, title: label, state: "loading" }));
    void client.readSurface(surface, episodeId).then(setView).catch((cause) => setView({
      surface,
      state: "error",
      title: label,
      items: [],
      error: { code: "career_surface_read_failed", message: cause instanceof Error ? cause.message : "Read failed" },
      actionsBoundToMisCore: true,
    }));
  };
  useEffect(load, [client, episodeId, label, surface]);

  return (
    <section aria-label="Career Sim">
      <header>
        <h1>{label}</h1>
        <p>Episode: {episodeId ?? "none"}</p>
        {view.state === "degraded" && <p role="status">Degraded: {view.degradedReason}</p>}
      </header>
      <nav aria-label="Career surfaces">
        {SURFACES.map((item) => (
          <button key={item.id} type="button" aria-current={surface === item.id ? "page" : undefined} onClick={() => setSurface(item.id)}>
            {item.label}
          </button>
        ))}
      </nav>
      <StatePanel view={view} retry={load} />
      {surface === "episode-create" && <EpisodeCreate client={client} onCreated={(id) => { setEpisodeId(id); setSurface("state"); }} />}
      {surface === "benchmark" && (
        <button type="button" onClick={() => client.runBenchmark("bdci_2026_career", [7, 11, 19]).then(setView)}>
          Run three-seed benchmark
        </button>
      )}
      <EpisodeActions
        client={client}
        surface={surface}
        episodeId={episodeId}
        stateHash={typeof view.summary?.state_hash === "string" ? view.summary.state_hash : undefined}
        refresh={(next) => next ? setView(next) : load()}
      />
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
