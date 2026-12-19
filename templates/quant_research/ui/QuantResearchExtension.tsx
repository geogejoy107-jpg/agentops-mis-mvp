import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import "./quant-research.css";

export type QuantApiRecord = {
  id: string;
  status?: string;
  title?: string;
  name?: string;
  summary?: string;
  artifact_ids?: string[];
  evaluation_ids?: string[];
  [key: string]: unknown;
};

export type QuantApiEnvelope = {
  status: "ready" | "degraded" | "error";
  items: QuantApiRecord[];
  next_action?: string;
  correlation_id?: string;
  error_code?: string;
  permission_denied?: boolean;
};

type Surface = {
  slug: string;
  label: string;
  resource: string;
  primaryAction?: string;
};

const surfaces: Surface[] = [
  { slug: "home", label: "Quant Home", resource: "receipts", primaryAction: "resume" },
  { slug: "universes", label: "Universes", resource: "universes", primaryAction: "create" },
  { slug: "data_sources", label: "Data Sources", resource: "sources", primaryAction: "configure" },
  { slug: "snapshots", label: "Snapshots", resource: "snapshots", primaryAction: "snapshot" },
  { slug: "research_theses", label: "Research Theses", resource: "theses", primaryAction: "create" },
  { slug: "signals", label: "Signals", resource: "signals", primaryAction: "evaluate" },
  { slug: "candidates", label: "Candidates", resource: "candidates" },
  { slug: "portfolio_builder", label: "Portfolio Builder", resource: "portfolios", primaryAction: "construct" },
  { slug: "risk_limits", label: "Risk Limits", resource: "risk", primaryAction: "risk-check" },
  { slug: "backtest_protocols", label: "Backtest Protocols", resource: "protocols", primaryAction: "create" },
  { slug: "backtest_runs", label: "Backtest Runs", resource: "backtests", primaryAction: "backtest" },
  { slug: "trades", label: "Trades", resource: "trades" },
  { slug: "metrics", label: "Metrics", resource: "metrics" },
  { slug: "evidence_claims", label: "Evidence / Claims", resource: "claims" },
  { slug: "reports", label: "Reports", resource: "reports", primaryAction: "report" },
  { slug: "memory", label: "Memory", resource: "memory-candidates", primaryAction: "propose" },
  { slug: "runtime_health", label: "Runtime Health", resource: "health", primaryAction: "reconcile" },
  { slug: "settings", label: "Settings", resource: "settings", primaryAction: "configure" },
];

function safeSlug(value: string | null): string {
  return surfaces.some((surface) => surface.slug === value) ? String(value) : "home";
}

function currentSlug(): string {
  if (typeof window === "undefined") return "home";
  const pathSlug = window.location.pathname.split("/").filter(Boolean).at(-1) ?? null;
  return safeSlug(pathSlug);
}

function currentCoreRefs(): { projectId: string; runId: string } {
  if (typeof window === "undefined") return { projectId: "", runId: "" };
  const params = new URLSearchParams(window.location.search);
  return {
    projectId: params.get("project_id")?.trim() ?? "",
    runId: params.get("run_id")?.trim() ?? "",
  };
}

function recordLabel(item: QuantApiRecord): string {
  return String(item.title ?? item.name ?? item.id);
}

export default function QuantResearchExtension() {
  const initialRefs = useMemo(currentCoreRefs, []);
  const [projectId, setProjectId] = useState(initialRefs.projectId);
  const [runId, setRunId] = useState(initialRefs.runId);
  const [active, setActive] = useState(currentSlug);
  const [payload, setPayload] = useState<QuantApiEnvelope | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const surface = useMemo(
    () => surfaces.find((candidate) => candidate.slug === active) ?? surfaces[0],
    [active],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    if (!projectId) {
      setPayload(null);
      setError("quant.core_project_reference_required");
      setLoading(false);
      return;
    }
    try {
      const params = new URLSearchParams({ project_id: projectId });
      const response = await fetch(`/api/v1/templates/quant_research/${surface.resource}?${params}`, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      const body = (await response.json()) as QuantApiEnvelope;
      if (response.status === 401 || response.status === 403 || body.permission_denied) {
        setPayload({ ...body, permission_denied: true });
        return;
      }
      if (!response.ok) throw new Error(body.error_code ?? `HTTP ${response.status}`);
      setPayload(body);
      setSelectedId((previous) => previous || body.items?.[0]?.id || "");
    } catch (cause) {
      setPayload(null);
      setError(cause instanceof Error ? cause.message : "quant_research.ui_load_failed");
    } finally {
      setLoading(false);
    }
  }, [projectId, surface.resource]);

  useEffect(() => void load(), [load]);

  const selectSurface = (slug: string) => {
    setActive(slug);
    setPayload(null);
    setSelectedId("");
    if (typeof window !== "undefined") {
      window.history.pushState(
        {},
        "",
        `/solutions/quant_research/${slug}${window.location.search}`,
      );
    }
  };

  const runAction = async (event: FormEvent) => {
    event.preventDefault();
    if (!surface.primaryAction) return;
    if (!projectId || !runId) {
      setError("quant.core_project_and_run_references_required");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const response = await fetch(
        `/api/v1/templates/quant_research/${surface.resource}/${surface.primaryAction}?${new URLSearchParams({ project_id: projectId, run_id: runId })}`,
        {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({
            selected_id: selectedId || null,
            idempotency_key: `quant-ui:${surface.slug}:${selectedId || "new"}`,
            confirm_run: false,
            broker_order_execution: "deny",
          }),
        },
      );
      const body = (await response.json()) as QuantApiEnvelope;
      if (response.status === 401 || response.status === 403 || body.permission_denied) {
        setPayload({ ...body, permission_denied: true });
        return;
      }
      if (!response.ok) throw new Error(body.error_code ?? `HTTP ${response.status}`);
      setPayload(body);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "quant_research.ui_action_failed");
    } finally {
      setBusy(false);
    }
  };

  const filtered = (payload?.items ?? []).filter((item) =>
    recordLabel(item).toLowerCase().includes(query.trim().toLowerCase()),
  );
  const selected = filtered.find((item) => item.id === selectedId) ?? filtered[0];

  return (
    <section className="quant-app" aria-label="Quant Research">
      <header className="quant-header">
        <div>
          <p className="quant-kicker">Research only · Live trading denied</p>
          <h1>Quant Research</h1>
          <p>Snapshot → research → portfolio → risk → backtest → evidence.</p>
        </div>
        <div className={`quant-health quant-health--${payload?.status ?? "unknown"}`}>
          {payload?.status ?? (loading ? "loading" : "unknown")}
        </div>
      </header>

      <nav className="quant-nav" aria-label="Quant product sections">
        {surfaces.map((item) => (
          <button
            key={item.slug}
            type="button"
            className={item.slug === active ? "is-active" : ""}
            onClick={() => selectSurface(item.slug)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      <main className="quant-main">
        <form
          className="quant-toolbar"
          onSubmit={(event) => {
            event.preventDefault();
            if (typeof window !== "undefined") {
              const url = new URL(window.location.href);
              projectId ? url.searchParams.set("project_id", projectId) : url.searchParams.delete("project_id");
              runId ? url.searchParams.set("run_id", runId) : url.searchParams.delete("run_id");
              window.history.replaceState({}, "", url);
            }
            void load();
          }}
        >
          <label>
            <span>Core project ref</span>
            <input value={projectId} onChange={(event) => setProjectId(event.target.value.trim())} placeholder="project:…" required />
          </label>
          <label>
            <span>Core run ref (actions)</span>
            <input value={runId} onChange={(event) => setRunId(event.target.value.trim())} placeholder="run:…" />
          </label>
          <button type="submit" disabled={!projectId || loading || busy}>Bind Core scope</button>
        </form>
        <div className="quant-toolbar">
          <div>
            <h2>{surface.label}</h2>
            <p>All numeric values must resolve to immutable artifacts.</p>
          </div>
          <label>
            <span>Filter</span>
            <input value={query} onChange={(event) => setQuery(event.target.value)} />
          </label>
          <button type="button" onClick={() => void load()} disabled={loading || busy}>
            Refresh
          </button>
        </div>

        {loading && <div className="quant-state" role="status">Loading governed read model…</div>}
        {!loading && error && (
          <div className="quant-state quant-state--error" role="alert">
            <strong>Unable to load this surface.</strong>
            <code>{error}</code>
            <button type="button" onClick={() => void load()}>Retry</button>
          </div>
        )}
        {!loading && payload?.permission_denied && (
          <div className="quant-state quant-state--denied" role="alert">
            <strong>Permission denied</strong>
            <p>Request the namespaced Quant permission through MIS Core.</p>
          </div>
        )}
        {!loading && payload?.status === "degraded" && !payload.permission_denied && (
          <div className="quant-state quant-state--degraded" role="status">
            <strong>Degraded — no false success.</strong>
            <p>{payload.next_action ?? "Inspect Runtime Health and reconcile the shared runtime."}</p>
          </div>
        )}
        {!loading && !error && !payload?.permission_denied && filtered.length === 0 && (
          <div className="quant-state">
            <strong>No records yet.</strong>
            <p>Configure the required inputs; fixtures cannot satisfy real-data gates.</p>
          </div>
        )}

        {!loading && filtered.length > 0 && !payload?.permission_denied && (
          <div className="quant-grid">
            <div className="quant-list" role="list">
              {filtered.map((item) => (
                <button
                  role="listitem"
                  type="button"
                  key={item.id}
                  className={item.id === selected?.id ? "is-selected" : ""}
                  onClick={() => setSelectedId(item.id)}
                >
                  <strong>{recordLabel(item)}</strong>
                  <span>{item.status ?? "recorded"}</span>
                </button>
              ))}
            </div>
            {selected && (
              <article className="quant-detail">
                <h3>{recordLabel(selected)}</h3>
                <p>{String(selected.summary ?? "Structured domain record")}</p>
                <dl>
                  {Object.entries(selected)
                    .filter(([key]) => !["summary", "artifact_ids", "evaluation_ids"].includes(key))
                    .slice(0, 12)
                    .map(([key, value]) => (
                      <div key={key}><dt>{key}</dt><dd>{String(value)}</dd></div>
                    ))}
                </dl>
                <div className="quant-evidence">
                  <h4>Evidence</h4>
                  {[...(selected.artifact_ids ?? []), ...(selected.evaluation_ids ?? [])].map((ref) => (
                    <a key={ref} href={`/runs/evidence/${encodeURIComponent(ref)}`}>{ref}</a>
                  ))}
                  {!selected.artifact_ids?.length && !selected.evaluation_ids?.length && (
                    <span>Evidence pending — delivery actions remain unavailable.</span>
                  )}
                </div>
              </article>
            )}
          </div>
        )}

        {surface.primaryAction && !payload?.permission_denied && (
          <form className="quant-action" onSubmit={runAction}>
            <div>
              <strong>{surface.primaryAction}</strong>
              <p>Submit to MIS Core. Approval/confirm-run is evaluated by the shared platform.</p>
            </div>
            <button type="submit" disabled={busy || loading}>
              {busy ? "Submitting…" : "Prepare action"}
            </button>
          </form>
        )}
      </main>

      <footer className="quant-footer">
        Not investment advice · broker_order_execution=deny · correlation {payload?.correlation_id ?? "pending"}
      </footer>
    </section>
  );
}
