import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Box,
  CheckCircle2,
  ChevronRight,
  Database,
  HeartPulse,
  Layers3,
  LockKeyhole,
  Package,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Wrench,
} from "lucide-react";
import { pick, usePreferences } from "../../context/PreferencesContext";
import {
  loadTemplatePlatformSnapshot,
  ProductProfileV1,
  TemplateInstallationV1,
  TemplatePackageV1,
  useLiveData,
} from "../../data/liveApi";
import { StatusBadge } from "../shared/StatusBadge";
import { TemplateLifecycleConsole } from "./TemplateLifecycleConsole";

type View = "catalog" | "installed" | "profiles" | "health";

const surface = {
  background: "var(--mis-surface)",
  border: "1px solid var(--mis-border)",
};

function Panel({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <section className={`rounded-lg ${className}`} style={surface}>{children}</section>;
}

function EmptyState({ title, body }: { title: string; body: string }) {
  return (
    <div className="flex min-h-56 flex-col items-center justify-center px-6 text-center">
      <Box size={28} style={{ color: "var(--mis-muted)" }} />
      <div className="mt-3 text-sm font-semibold" style={{ color: "var(--mis-text)" }}>{title}</div>
      <p className="mt-1 max-w-lg text-xs leading-relaxed" style={{ color: "var(--mis-dim)" }}>{body}</p>
    </div>
  );
}

function LoadingState() {
  return (
    <div className="space-y-3" aria-label="Loading template platform">
      {[0, 1, 2].map((item) => (
        <div key={item} className="h-24 animate-pulse rounded-lg" style={{ background: "var(--mis-surface2)" }} />
      ))}
    </div>
  );
}

function ErrorState({ message, retry, copy }: { message: string; retry: () => void; copy: Record<string, string> }) {
  const denied = /401|403|forbidden|unauthorized/i.test(message);
  return (
    <Panel className="p-6">
      <div className="flex items-start gap-3">
        {denied ? <LockKeyhole size={18} style={{ color: "var(--mis-warning)" }} /> : <AlertTriangle size={18} style={{ color: "var(--mis-warning)" }} />}
        <div className="min-w-0 flex-1">
          <div className="text-sm font-semibold" style={{ color: "var(--mis-text)" }}>{denied ? copy.permissionDenied : copy.loadFailed}</div>
          <p className="mt-1 break-words text-xs" style={{ color: "var(--mis-dim)" }}>{message}</p>
          <button type="button" onClick={retry} className="mt-4 inline-flex items-center gap-2 rounded px-3 py-2 text-xs font-semibold" style={{ background: "rgba(46,134,171,0.15)", color: "var(--mis-primary)" }}>
            <RefreshCw size={13} /> {copy.retry}
          </button>
        </div>
      </div>
    </Panel>
  );
}

function PackageCard({ item, selected, onSelect }: { item: TemplatePackageV1; selected: boolean; onSelect: () => void }) {
  const manifest = item.manifest;
  return (
    <button
      type="button"
      onClick={onSelect}
      className="min-h-40 rounded-lg p-4 text-left transition-colors focus:outline-none focus:ring-2"
      style={{
        background: selected ? "rgba(34,211,238,0.08)" : "var(--mis-surface2)",
        border: `1px solid ${selected ? "rgba(34,211,238,0.38)" : "var(--mis-border)"}`,
      }}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Package size={14} style={{ color: selected ? "var(--mis-cyan)" : "var(--mis-muted)" }} />
            <span className="truncate text-sm font-semibold" style={{ color: "var(--mis-text)" }}>{manifest.name}</span>
          </div>
          <div className="mt-1 font-mono text-[10px]" style={{ color: "var(--mis-muted)" }}>{item.template_id} · v{item.version}</div>
        </div>
        <StatusBadge status={item.status} />
      </div>
      <p className="mt-3 line-clamp-2 text-[11px] leading-relaxed" style={{ color: "var(--mis-dim)" }}>{manifest.description}</p>
      <div className="mt-3 flex items-center justify-between text-[10px]" style={{ color: "var(--mis-muted)" }}>
        <span>{manifest.publisher}</span>
        <span className="inline-flex items-center gap-1">{manifest.agents.length} agents <ChevronRight size={11} /></span>
      </div>
    </button>
  );
}

function PackageDetail({ item, installation, copy, onCompleted }: { item: TemplatePackageV1; installation?: TemplateInstallationV1; copy: Record<string, string>; onCompleted: () => void }) {
  const manifest = item.manifest;
  return (
    <div className="space-y-4">
      <Panel className="p-4">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-semibold" style={{ color: "var(--mis-text)" }}>{manifest.name}</h2>
              <StatusBadge status={installation?.state || item.status} />
            </div>
            <p className="mt-2 max-w-3xl text-xs leading-relaxed" style={{ color: "var(--mis-dim)" }}>{manifest.description}</p>
          </div>
          <div className="grid grid-cols-2 gap-x-8 gap-y-2 text-[11px] lg:min-w-80">
            <span style={{ color: "var(--mis-muted)" }}>{copy.version}</span><span className="font-mono" style={{ color: "var(--mis-text)" }}>{item.version}</span>
            <span style={{ color: "var(--mis-muted)" }}>{copy.compatibility}</span><StatusBadge status={item.compatibility_status === "compatible" ? "ready" : "blocked"} label={item.compatibility_status} />
            <span style={{ color: "var(--mis-muted)" }}>{copy.signature}</span><span style={{ color: "var(--mis-dim)" }}>{item.signature_status}</span>
            <span style={{ color: "var(--mis-muted)" }}>{copy.minMis}</span><span className="font-mono" style={{ color: "var(--mis-dim)" }}>{manifest.min_mis_version}</span>
          </div>
        </div>
      </Panel>
      <TemplateLifecycleConsole
        key={`${item.publisher}:${item.template_id}:${item.version}:${installation?.revision ?? "uninstalled"}`}
        item={item}
        installation={installation}
        copy={copy}
        onCompleted={onCompleted}
      />

      <div className="grid gap-4 xl:grid-cols-2">
        <Panel className="p-4">
          <div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--mis-text)" }}><Wrench size={14} style={{ color: "var(--mis-cyan)" }} />{copy.permissionsTools}</div>
          <div className="mt-3 space-y-2">
            {manifest.tools.length === 0 ? <p className="text-xs" style={{ color: "var(--mis-muted)" }}>{copy.noTools}</p> : manifest.tools.map((tool) => (
              <div key={tool.id} className="flex items-center justify-between gap-3 rounded p-2.5" style={{ background: "var(--mis-surface2)" }}>
                <div className="min-w-0"><div className="truncate font-mono text-[10px]" style={{ color: "var(--mis-text)" }}>{tool.id}</div><div className="mt-1 text-[10px]" style={{ color: "var(--mis-muted)" }}>{tool.side_effect || "none"} · approval {tool.approval || "policy"}</div></div>
                <StatusBadge status={tool.risk === "high" || tool.risk === "critical" ? "attention" : "ready"} label={tool.risk || "bounded"} />
              </div>
            ))}
          </div>
        </Panel>
        <Panel className="p-4">
          <div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--mis-text)" }}><Layers3 size={14} style={{ color: "var(--mis-purple)" }} />{copy.versionsUpgrades}</div>
          <div className="mt-3 space-y-3 text-xs">
            <div className="flex justify-between"><span style={{ color: "var(--mis-muted)" }}>{copy.availableVersion}</span><span className="font-mono" style={{ color: "var(--mis-text)" }}>{item.version}</span></div>
            <div className="flex justify-between"><span style={{ color: "var(--mis-muted)" }}>{copy.installedVersion}</span><span className="font-mono" style={{ color: "var(--mis-text)" }}>{installation?.version || copy.notInstalled}</span></div>
            <div className="rounded p-3 text-[11px] leading-relaxed" style={{ background: "rgba(122,90,248,0.08)", color: "var(--mis-dim)" }}>
              {copy.upgradeBoundary}
            </div>
          </div>
        </Panel>
      </div>

      <Panel className="p-4">
        <div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--mis-text)" }}><ShieldCheck size={14} style={{ color: "var(--mis-success)" }} />{copy.installPreview}</div>
        <div className="mt-3 grid gap-3 md:grid-cols-3">
          {[
            [copy.agents, manifest.agents.length],
            [copy.workflows, manifest.workflows.length],
            [copy.permissions, manifest.permissions.length],
          ].map(([label, value]) => <div key={label} className="rounded p-3" style={{ background: "var(--mis-surface2)" }}><div className="text-[10px]" style={{ color: "var(--mis-muted)" }}>{label}</div><div className="mt-1 text-lg font-semibold" style={{ color: "var(--mis-text)" }}>{value}</div></div>)}
        </div>
        <p className="mt-3 text-[11px] leading-relaxed" style={{ color: "var(--mis-dim)" }}>{copy.approvalBoundary}</p>
      </Panel>
    </div>
  );
}

function InstalledView({ installations, copy }: { installations: TemplateInstallationV1[]; copy: Record<string, string> }) {
  if (!installations.length) return <Panel><EmptyState title={copy.noInstalled} body={copy.noInstalledBody} /></Panel>;
  return <Panel className="overflow-hidden"><div className="overflow-x-auto"><table className="w-full min-w-[760px] text-xs"><thead><tr style={{ color: "var(--mis-muted)", borderBottom: "1px solid var(--mis-border)" }}>{[copy.template, copy.version, copy.profile, copy.state, copy.revision, copy.updated].map((label) => <th key={label} className="px-4 py-3 text-left font-medium">{label}</th>)}</tr></thead><tbody>{installations.map((item) => <tr key={item.template_id} style={{ borderTop: "1px solid var(--mis-border)" }}><td className="px-4 py-3 font-mono" style={{ color: "var(--mis-text)" }}>{item.template_id}</td><td className="px-4 py-3" style={{ color: "var(--mis-dim)" }}>{item.version}</td><td className="px-4 py-3" style={{ color: "var(--mis-dim)" }}>{item.profile_id || "—"}</td><td className="px-4 py-3"><StatusBadge status={item.state} /></td><td className="px-4 py-3" style={{ color: "var(--mis-dim)" }}>r{item.revision}</td><td className="px-4 py-3" style={{ color: "var(--mis-muted)" }}>{item.updated_at}</td></tr>)}</tbody></table></div></Panel>;
}

function ProfilesView({ profiles, copy }: { profiles: ProductProfileV1[]; copy: Record<string, string> }) {
  if (!profiles.length) return <Panel><EmptyState title={copy.noProfiles} body={copy.noProfilesBody} /></Panel>;
  return <div className="grid gap-3 lg:grid-cols-2">{profiles.map((item) => <Panel key={item.profile_id} className="p-4"><div className="flex items-start justify-between gap-3"><div><div className="text-sm font-semibold" style={{ color: "var(--mis-text)" }}>{item.profile.name}</div><div className="mt-1 font-mono text-[10px]" style={{ color: "var(--mis-muted)" }}>{item.profile_id} · {item.template_id}</div></div><StatusBadge status={item.status} /></div><p className="mt-3 text-[11px] leading-relaxed" style={{ color: "var(--mis-dim)" }}>{item.profile.description}</p></Panel>)}</div>;
}

export function TemplateSwitching() {
  const { locale } = usePreferences();
  const [view, setView] = useState<View>("catalog");
  const [selectedId, setSelectedId] = useState("");
  const { data, loading, error, refresh } = useLiveData(loadTemplatePlatformSnapshot, []);
  const copy = useMemo(() => pick(locale, {
    en: {
      title: "Template Platform", subtitle: "Governed packages, product profiles, lifecycle state, permissions, and runtime diagnostics.", catalog: "Catalog", installed: "Installed", profiles: "Product profiles", health: "Health & diagnostics", loadFailed: "Template Platform could not be loaded", permissionDenied: "Template Platform access denied", retry: "Retry", noPackages: "No validated template packages", noPackagesBody: "The registry is reachable, but no packages have been registered. Register a signed or explicitly candidate-scoped manifest to begin.", noInstalled: "No templates installed", noInstalledBody: "Installation state is empty for this workspace. Use a governed lifecycle preview and matching MIS Approval before execution.", noProfiles: "No product profiles", noProfilesBody: "No bounded product profiles are registered yet.", version: "Version", compatibility: "Compatibility", signature: "Signature", minMis: "Minimum MIS", permissionsTools: "Permissions & tools", noTools: "This manifest declares no tools.", versionsUpgrades: "Versions & upgrades", availableVersion: "Available", installedVersion: "Installed", notInstalled: "Not installed", upgradeBoundary: "Upgrade, rollback, disable, and uninstall execute only after a fresh preview, exact action hash, MIS Approval, transactional readback, and receipt.", installPreview: "Install preview", agents: "Agents", workflows: "Workflows", permissions: "Permissions", approvalBoundary: "Preview is non-mutating. Installation never starts from this screen without an exact, approved lifecycle operation.", template: "Template", profile: "Profile", state: "State", revision: "Revision", updated: "Updated", platform: "Platform registry", runtime: "openJiuwen runtime", canonical: "Canonical promotion", canonicalOff: "Off by contract", reasons: "Reasons", counts: "Registry counts", degradedBody: "The platform is usable in a bounded mode, but one or more runtime dependencies are unavailable. No false success is reported.", healthyBody: "Registry schema and bounded lifecycle services are ready.", recovery: "Recovery", recoveryBody: "Retry diagnostics after restoring the exact pinned dependency/provider. Failed operations remain receipt-bound and replay-safe.", packageDetail: "Package detail", usage: "Workspace usage", requests: "Runtime requests", receipts: "Runtime receipts", tokens: "Tokens", cost: "Cost USD", latency: "Latency ms", lifecycleConsole: "Governed lifecycle", lifecycleBoundary: "Prepare is non-mutating. Binding and execution still require exact Core Approval, PreparedAction, Run and Audit readback.", operation: "Operation", targetVersion: "Target version", runId: "Core Run ID", auditId: "Run-bound Audit ID", idempotencyKey: "Idempotency key", prepareAction: "Prepare action", operationId: "Operation ID", preparedAction: "PreparedAction type", approvalId: "Core Approval ID", bindApproval: "Bind approval", executeAction: "Execute once", executionComplete: "Receipt readback",
    },
    zh: {
      title: "模板平台", subtitle: "统一查看受治理模板包、产品配置、生命周期、权限和运行时诊断。", catalog: "模板目录", installed: "已安装", profiles: "产品配置", health: "健康与诊断", loadFailed: "模板平台加载失败", permissionDenied: "无权访问模板平台", retry: "重试", noPackages: "暂无已验证模板包", noPackagesBody: "注册表已连通，但还没有模板包。请先注册带签名或明确标记为候选范围的 Manifest。", noInstalled: "当前工作区未安装模板", noInstalledBody: "安装状态为空。执行前必须先生成受治理预览并绑定匹配的 MIS 审批。", noProfiles: "暂无产品配置", noProfilesBody: "尚未注册有边界的产品配置。", version: "版本", compatibility: "兼容性", signature: "签名", minMis: "最低 MIS", permissionsTools: "权限与工具", noTools: "该 Manifest 未声明工具。", versionsUpgrades: "版本与升级", availableVersion: "可用版本", installedVersion: "已安装版本", notInstalled: "未安装", upgradeBoundary: "升级、回滚、禁用和卸载仅在重新预览、精确 action hash、MIS 审批、事务读回和回执全部成立后执行。", installPreview: "安装预览", agents: "Agent", workflows: "工作流", permissions: "权限", approvalBoundary: "预览不会写入状态。没有精确审批的生命周期操作，本页面不会直接安装。", template: "模板", profile: "配置", state: "状态", revision: "修订", updated: "更新时间", platform: "平台注册表", runtime: "openJiuwen 运行时", canonical: "权威晋升", canonicalOff: "按契约关闭", reasons: "原因", counts: "注册表计数", degradedBody: "平台仍可在受限模式工作，但部分运行时依赖不可用；系统不会伪报成功。", healthyBody: "注册表结构和受治理生命周期服务已就绪。", recovery: "恢复方式", recoveryBody: "恢复精确锁定的依赖和 Provider 后重试诊断。失败操作仍受回执约束并可安全重放。", packageDetail: "模板详情", usage: "工作区用量", requests: "运行请求", receipts: "运行回执", tokens: "Token", cost: "成本 USD", latency: "延迟 ms", lifecycleConsole: "受治理生命周期", lifecycleBoundary: "预览不修改状态；绑定和执行仍需精确回读 Core Approval、PreparedAction、Run 与 Audit。", operation: "操作", targetVersion: "目标版本", runId: "Core Run ID", auditId: "绑定该 Run 的 Audit ID", idempotencyKey: "幂等键", prepareAction: "生成预览", operationId: "操作 ID", preparedAction: "PreparedAction 类型", approvalId: "Core Approval ID", bindApproval: "绑定审批", executeAction: "单次执行", executionComplete: "回执读回",
    },
  }), [locale]);

  useEffect(() => {
    if (!selectedId && data?.templates.length) setSelectedId(data.templates[0].template_id);
  }, [data, selectedId]);

  const selected = data?.templates.find((item) => item.template_id === selectedId) || data?.templates[0];
  const installation = data?.installations.find((item) => item.template_id === selected?.template_id);
  const nav: Array<[View, string, React.ReactNode]> = [["catalog", copy.catalog, <Package size={13} />], ["installed", copy.installed, <Database size={13} />], ["profiles", copy.profiles, <SlidersHorizontal size={13} />], ["health", copy.health, <HeartPulse size={13} />]];

  return (
    <div className="w-full space-y-4">
      <header className="flex flex-col gap-4 xl:flex-row xl:items-end xl:justify-between">
        <div><h1 className="text-xl font-semibold" style={{ color: "var(--mis-text)" }}>{copy.title}</h1><p className="mt-1 max-w-3xl text-xs" style={{ color: "var(--mis-dim)" }}>{copy.subtitle}</p></div>
        <div className="flex flex-wrap gap-1 rounded-lg p-1" style={{ ...surface, background: "var(--mis-surface2)" }}>{nav.map(([id, label, icon]) => <button key={id} type="button" onClick={() => setView(id)} className="inline-flex items-center gap-1.5 rounded px-3 py-2 text-[11px] font-semibold" style={{ background: view === id ? "var(--mis-surface)" : "transparent", color: view === id ? "var(--mis-cyan)" : "var(--mis-dim)", border: view === id ? "1px solid var(--mis-border)" : "1px solid transparent" }}>{icon}{label}</button>)}</div>
      </header>

      {loading ? <LoadingState /> : error ? <ErrorState message={error} retry={refresh} copy={copy} /> : data ? (
        <>
          {view === "catalog" && (data.templates.length === 0 ? <Panel><EmptyState title={copy.noPackages} body={copy.noPackagesBody} /></Panel> : <div className="grid gap-4 xl:grid-cols-[360px_minmax(0,1fr)]"><Panel className="p-3"><div className="mb-3 flex items-center gap-2 px-1 text-sm font-semibold" style={{ color: "var(--mis-text)" }}><Sparkles size={14} style={{ color: "var(--mis-cyan)" }} />{copy.catalog}</div><div className="space-y-2">{data.templates.map((item) => <PackageCard key={`${item.publisher}:${item.template_id}:${item.version}`} item={item} selected={item.template_id === selected?.template_id} onSelect={() => setSelectedId(item.template_id)} />)}</div></Panel>{selected ? <PackageDetail item={selected} installation={installation} copy={copy} onCompleted={refresh} /> : null}</div>)}
          {view === "installed" && <InstalledView installations={data.installations} copy={copy} />}
          {view === "profiles" && <ProfilesView profiles={data.profiles} copy={copy} />}
          {view === "health" && <div className="grid gap-4 xl:grid-cols-2">{[[copy.platform, data.platformHealth], [copy.runtime, data.runtimeHealth]].map(([label, health]) => { const item = health as typeof data.platformHealth; const ready = item.status === "ready"; return <Panel key={label as string} className="p-4"><div className="flex items-center justify-between gap-3"><div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--mis-text)" }}>{ready ? <CheckCircle2 size={15} style={{ color: "var(--mis-success)" }} /> : <AlertTriangle size={15} style={{ color: "var(--mis-warning)" }} />}{label as string}</div><StatusBadge status={item.status} /></div><p className="mt-3 text-[11px] leading-relaxed" style={{ color: "var(--mis-dim)" }}>{ready ? copy.healthyBody : copy.degradedBody}</p>{item.reasons?.length ? <div className="mt-3"><div className="text-[10px] font-semibold uppercase tracking-wide" style={{ color: "var(--mis-muted)" }}>{copy.reasons}</div><div className="mt-2 flex flex-wrap gap-1.5">{item.reasons.map((reason) => <StatusBadge key={reason} status="attention" label={reason} />)}</div></div> : null}{item.counts ? <div className="mt-3 grid grid-cols-2 gap-2">{Object.entries(item.counts).map(([key, value]) => <div key={key} className="rounded p-2" style={{ background: "var(--mis-surface2)" }}><div className="text-[10px]" style={{ color: "var(--mis-muted)" }}>{key}</div><div className="mt-1 text-sm font-semibold" style={{ color: "var(--mis-text)" }}>{value}</div></div>)}</div> : null}<div className="mt-4 flex items-center justify-between border-t pt-3 text-[11px]" style={{ borderColor: "var(--mis-border)", color: "var(--mis-muted)" }}><span>{copy.canonical}</span><StatusBadge status="disabled" label={copy.canonicalOff} /></div></Panel>; })}<Panel className="p-4 xl:col-span-2"><div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--mis-text)" }}><Database size={14} style={{ color: "var(--mis-cyan)" }} />{copy.usage}</div><div className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-5">{[[copy.requests, data.metrics.runtime.requests], [copy.receipts, data.metrics.runtime.receipts], [copy.tokens, data.metrics.runtime.input_tokens + data.metrics.runtime.output_tokens + data.metrics.runtime.reasoning_tokens], [copy.cost, data.metrics.runtime.cost_usd], [copy.latency, data.metrics.runtime.latency_ms]].map(([label, value]) => <div key={label} className="rounded p-3" style={{ background: "var(--mis-surface2)" }}><div className="text-[10px]" style={{ color: "var(--mis-muted)" }}>{label}</div><div className="mt-1 text-sm font-semibold" style={{ color: "var(--mis-text)" }}>{value}</div></div>)}</div></Panel><Panel className="p-4 xl:col-span-2"><div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--mis-text)" }}><RefreshCw size={14} style={{ color: "var(--mis-primary)" }} />{copy.recovery}</div><p className="mt-2 text-[11px] leading-relaxed" style={{ color: "var(--mis-dim)" }}>{copy.recoveryBody}</p><button type="button" onClick={refresh} className="mt-3 inline-flex items-center gap-2 rounded px-3 py-2 text-xs font-semibold" style={{ background: "rgba(46,134,171,0.15)", color: "var(--mis-primary)" }}><RefreshCw size={13} />{copy.retry}</button></Panel></div>}
        </>
      ) : null}
    </div>
  );
}
