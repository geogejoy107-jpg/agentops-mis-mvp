import { useMemo, useState } from "react";
import { Link } from "react-router";
import { CheckCircle2, ClipboardCheck, Paperclip, Play, RotateCcw, ShieldCheck } from "lucide-react";
import {
  bindTemplateLifecycleApproval,
  executeTemplateLifecycle,
  prepareTemplateLifecycle,
  prepareTemplateGovernance,
  restoreTemplateLifecycle,
  startTemplateRuntime,
  controlTemplateRuntime,
  TemplateInstallationV1,
  TemplateLifecycleOperationV1,
  TemplateLifecycleReceiptV1,
  TemplatePackageV1,
} from "../../data/liveApi";
import { StatusBadge } from "../shared/StatusBadge";

const fieldClass = "w-full rounded border px-3 py-2 text-xs outline-none focus:ring-2";
const fieldStyle = { background: "var(--mis-surface2)", borderColor: "var(--mis-border)", color: "var(--mis-text)" };

export function TemplateLifecycleConsole({
  item,
  installation,
  copy,
  onCompleted,
}: {
  item: TemplatePackageV1;
  installation?: TemplateInstallationV1;
  copy: Record<string, string>;
  onCompleted: () => void;
}) {
  const defaultOperation = installation ? "upgrade" : "install";
  const [operation, setOperation] = useState(defaultOperation);
  const [runId, setRunId] = useState("");
  const [auditId, setAuditId] = useState("");
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const [approvalId, setApprovalId] = useState("");
  const [artifactIds, setArtifactIds] = useState("");
  const [backupId, setBackupId] = useState("");
  const [runtimeRequestId, setRuntimeRequestId] = useState("");
  const [runtimeProjectId, setRuntimeProjectId] = useState("");
  const [runtimeAgentId, setRuntimeAgentId] = useState("");
  const [runtimeModel, setRuntimeModel] = useState("");
  const [runtimePolicyHash, setRuntimePolicyHash] = useState("");
  const [runtimeInputRef, setRuntimeInputRef] = useState("");
  const [runtimeResult, setRuntimeResult] = useState<Record<string, unknown> | null>(null);
  const [prepared, setPrepared] = useState<TemplateLifecycleOperationV1 | null>(null);
  const [receipt, setReceipt] = useState<TemplateLifecycleReceiptV1 | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const targetRequired = useMemo(() => ["install", "upgrade"].includes(operation), [operation]);

  async function prepare() {
    setBusy(true); setError(""); setReceipt(null);
    try {
      const result = await prepareTemplateLifecycle({
        template_id: item.template_id,
        operation,
        ...(targetRequired ? { target_version: item.version } : {}),
        idempotency_key: idempotencyKey,
        run_id: runId,
        audit_id: auditId,
      });
      setPrepared(result);
    } catch (value) { setError(value instanceof Error ? value.message : String(value)); }
    finally { setBusy(false); }
  }

  async function bindApproval() {
    if (!prepared) return;
    setBusy(true); setError("");
    try { setPrepared(await bindTemplateLifecycleApproval(prepared.operation_id, approvalId)); }
    catch (value) { setError(value instanceof Error ? value.message : String(value)); }
    finally { setBusy(false); }
  }

  async function createGovernance() {
    if (!prepared) return;
    setBusy(true); setError("");
    try {
      const result = await prepareTemplateGovernance(prepared.operation_id);
      setApprovalId(result.approval.approval_id);
    } catch (value) { setError(value instanceof Error ? value.message : String(value)); }
    finally { setBusy(false); }
  }

  async function execute() {
    if (!prepared) return;
    setBusy(true); setError("");
    try {
      setReceipt(await executeTemplateLifecycle(prepared.operation_id, {
        run_id: runId,
        audit_id: auditId,
        artifact_ids: artifactIds.split(",").map((value) => value.trim()).filter(Boolean),
      }));
      onCompleted();
    } catch (value) { setError(value instanceof Error ? value.message : String(value)); }
    finally { setBusy(false); }
  }

  async function restore() {
    if (!prepared) return;
    setBusy(true); setError("");
    try {
      await restoreTemplateLifecycle(prepared.operation_id, { backup_id: backupId, action_hash: prepared.action_hash, run_id: runId, audit_id: auditId });
      onCompleted();
    } catch (value) { setError(value instanceof Error ? value.message : String(value)); }
    finally { setBusy(false); }
  }

  async function startRuntime() {
    setBusy(true); setError("");
    try {
      const result = await startTemplateRuntime({
        runtime_request_id: runtimeRequestId, project_id: runtimeProjectId,
        template_id: item.template_id, run_id: runId, agent_id: runtimeAgentId,
        provider: "openjiuwen", model: runtimeModel, policy_hash: runtimePolicyHash,
        idempotency_key: `${runtimeRequestId}:start`, input_ref: runtimeInputRef,
      });
      setRuntimeResult(result as unknown as Record<string, unknown>);
    } catch (value) { setError(value instanceof Error ? value.message : String(value)); }
    finally { setBusy(false); }
  }

  async function runtimeControl(action: "interrupt" | "cancel" | "reconcile") {
    setBusy(true); setError("");
    try {
      const body = action === "interrupt"
        ? { reason: "operator interrupt" }
        : action === "cancel"
          ? { action_hash: String(runtimeResult?.cancel_action_hash || "") }
          : {};
      const result = await controlTemplateRuntime(runtimeRequestId, action, body);
      setRuntimeResult(result as unknown as Record<string, unknown>);
    } catch (value) { setError(value instanceof Error ? value.message : String(value)); }
    finally { setBusy(false); }
  }

  return (
    <section className="rounded-lg p-4" style={{ background: "var(--mis-surface)", border: "1px solid var(--mis-border)" }}>
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--mis-text)" }}><ShieldCheck size={14} style={{ color: "var(--mis-success)" }} />{copy.lifecycleConsole}</div>
        <StatusBadge status={receipt ? "completed" : prepared?.status || "preview"} />
      </div>
      <p className="mt-2 text-[11px] leading-relaxed" style={{ color: "var(--mis-dim)" }}>{copy.lifecycleBoundary}</p>
      <div className="mt-4 grid gap-3 md:grid-cols-2">
        <label className="text-[10px]" style={{ color: "var(--mis-muted)" }}>{copy.operation}<select value={operation} onChange={(event) => { setOperation(event.target.value); setPrepared(null); setReceipt(null); }} disabled={Boolean(prepared)} className={`${fieldClass} mt-1`} style={fieldStyle}>{["install", "activate", "disable", "upgrade", "rollback", "uninstall"].map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        <label className="text-[10px]" style={{ color: "var(--mis-muted)" }}>{copy.targetVersion}<input value={targetRequired ? item.version : installation?.version || item.version} disabled className={`${fieldClass} mt-1`} style={fieldStyle} /></label>
        <label className="text-[10px]" style={{ color: "var(--mis-muted)" }}>{copy.runId}<input value={runId} onChange={(event) => setRunId(event.target.value)} disabled={Boolean(prepared)} className={`${fieldClass} mt-1`} style={fieldStyle} autoComplete="off" /></label>
        <label className="text-[10px]" style={{ color: "var(--mis-muted)" }}>{copy.auditId}<input value={auditId} onChange={(event) => setAuditId(event.target.value)} disabled={Boolean(prepared)} className={`${fieldClass} mt-1`} style={fieldStyle} autoComplete="off" /></label>
        <label className="text-[10px] md:col-span-2" style={{ color: "var(--mis-muted)" }}>{copy.idempotencyKey}<input value={idempotencyKey} onChange={(event) => setIdempotencyKey(event.target.value)} disabled={Boolean(prepared)} className={`${fieldClass} mt-1`} style={fieldStyle} autoComplete="off" /></label>
      </div>
      {!prepared ? <button type="button" disabled={busy || !runId || !auditId || !idempotencyKey} onClick={prepare} className="mt-4 inline-flex items-center gap-2 rounded px-3 py-2 text-xs font-semibold disabled:opacity-40" style={{ background: "rgba(46,134,171,0.15)", color: "var(--mis-primary)" }}><ClipboardCheck size={13} />{copy.prepareAction}</button> : (
        <div className="mt-4 space-y-3">
          <div className="rounded p-3 font-mono text-[10px] leading-relaxed" style={{ background: "var(--mis-surface2)", color: "var(--mis-dim)" }}><div>{copy.operationId}: {prepared.operation_id}</div><div className="break-all">action_hash: {prepared.action_hash}</div><div>{copy.preparedAction}: {prepared.prepared_action_requirement?.action_type || "—"}</div></div>
          {!prepared.approval_id ? <div className="space-y-2"><div className="flex flex-col gap-2 md:flex-row"><input value={approvalId} onChange={(event) => setApprovalId(event.target.value)} placeholder={copy.approvalId} className={fieldClass} style={fieldStyle} autoComplete="off" /><button type="button" disabled={busy} onClick={createGovernance} className="inline-flex shrink-0 items-center justify-center gap-2 rounded px-3 py-2 text-xs font-semibold disabled:opacity-40" style={{ background: "rgba(46,134,171,0.15)", color: "var(--mis-primary)" }}><ShieldCheck size={13} />Create Core approval</button><button type="button" disabled={busy || !approvalId} onClick={bindApproval} className="inline-flex shrink-0 items-center justify-center gap-2 rounded px-3 py-2 text-xs font-semibold disabled:opacity-40" style={{ background: "rgba(122,90,248,0.14)", color: "var(--mis-purple)" }}><ShieldCheck size={13} />{copy.bindApproval}</button></div>{approvalId ? <Link to="/workspace/approvals" className="text-[11px] underline" style={{ color: "var(--mis-cyan)" }}>Review pending Core approval {approvalId}</Link> : null}</div> : <div className="space-y-2"><label className="flex items-center gap-2 text-[10px]" style={{ color: "var(--mis-muted)" }}><Paperclip size={12} />Artifact IDs (comma separated)<input value={artifactIds} onChange={(event) => setArtifactIds(event.target.value)} className={fieldClass} style={fieldStyle} /></label><button type="button" disabled={busy} onClick={execute} className="inline-flex items-center gap-2 rounded px-3 py-2 text-xs font-semibold disabled:opacity-40" style={{ background: "rgba(34,197,94,0.14)", color: "var(--mis-success)" }}><Play size={13} />{copy.executeAction}</button></div>}
          {prepared.status === "failed" ? <div className="flex gap-2"><input value={backupId} onChange={(event) => setBackupId(event.target.value)} placeholder="Migration backup ID" className={fieldClass} style={fieldStyle} /><button type="button" disabled={busy || !backupId} onClick={restore} className="inline-flex items-center gap-2 rounded px-3 py-2 text-xs"><RotateCcw size={13} />Restore</button></div> : null}
        </div>
      )}
      {error ? <div className="mt-3 break-words rounded p-3 text-[11px]" role="alert" style={{ background: "rgba(245,158,11,0.10)", color: "var(--mis-warning)" }}>{error}</div> : null}
      {receipt ? <div className="mt-3 flex items-start gap-2 rounded p-3 text-[11px]" style={{ background: "rgba(34,197,94,0.10)", color: "var(--mis-success)" }}><CheckCircle2 size={14} className="mt-0.5 shrink-0" /><div><div>{copy.executionComplete}: {receipt.final_state} · v{receipt.final_version}</div><div className="mt-1 break-all font-mono text-[10px]">{receipt.receipt_hash}</div></div></div> : null}
      <details className="mt-4 rounded p-3" style={{ background: "var(--mis-surface2)" }}>
        <summary className="cursor-pointer text-xs font-semibold" style={{ color: "var(--mis-text)" }}>openJiuwen runtime controls</summary>
        <div className="mt-3 grid gap-2 md:grid-cols-2">
          {[[runtimeRequestId, setRuntimeRequestId, "Runtime request ID"], [runtimeProjectId, setRuntimeProjectId, "Project ID"], [runtimeAgentId, setRuntimeAgentId, "Agent ID"], [runtimeModel, setRuntimeModel, "Model"], [runtimePolicyHash, setRuntimePolicyHash, "Policy SHA-256"], [runtimeInputRef, setRuntimeInputRef, "artifact:input ID"]].map(([value, setter, placeholder]) => <input key={String(placeholder)} value={String(value)} onChange={(event) => (setter as (value: string) => void)(event.target.value)} placeholder={String(placeholder)} className={fieldClass} style={fieldStyle} />)}
        </div>
        <div className="mt-3 flex flex-wrap gap-2"><button type="button" disabled={busy} onClick={startRuntime} className="rounded px-3 py-2 text-xs">Start</button>{(["interrupt", "cancel", "reconcile"] as const).map((action) => <button key={action} type="button" disabled={busy || !runtimeRequestId || (action === "cancel" && !runtimeResult?.cancel_action_hash)} onClick={() => runtimeControl(action)} className="rounded px-3 py-2 text-xs">{action}</button>)}</div>
        {runtimeResult ? <pre className="mt-2 overflow-auto text-[10px]" style={{ color: "var(--mis-dim)" }}>{JSON.stringify(runtimeResult, null, 2)}</pre> : null}
      </details>
    </section>
  );
}
