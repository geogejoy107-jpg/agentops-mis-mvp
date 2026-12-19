import { lazy, Suspense } from "react";
import { BrowserRouter, Routes, Route, Navigate } from "react-router";
import { AppShell } from "./components/layout/AppShell";
import { PreferencesProvider } from "./context/PreferencesContext";
import { AuthGate } from "./components/auth/AuthGate";
import ResearchLabExtension from "../../../../templates/research_lab/ui/ResearchLabExtension";
const CareerSimExtension = lazy(() =>
  import("../../../../templates/career_sim/ui/CareerSimExtension").then((module) => ({
    default: module.CareerSimExtension,
  })),
);
const QuantResearchExtension = lazy(() => import("../../../../templates/quant_research/ui/QuantResearchExtension"));

const WorkspaceHome = lazy(() => import("./components/pages/WorkspaceHome").then((m) => ({ default: m.WorkspaceHome })));
const PixelOffice = lazy(() => import("./components/pages/PixelOffice").then((m) => ({ default: m.PixelOffice })));
const MyTasks = lazy(() => import("./components/pages/MyTasks").then((m) => ({ default: m.MyTasks })));
const AIEmployees = lazy(() => import("./components/pages/AIEmployees").then((m) => ({ default: m.AIEmployees })));
const WorkerConsole = lazy(() => import("./components/pages/WorkerConsole").then((m) => ({ default: m.WorkerConsole })));
const CodexConnection = lazy(() => import("./components/pages/CodexConnection").then((m) => ({ default: m.CodexConnection })));
const CustomerDispatchDesk = lazy(() => import("./components/pages/CustomerDispatchDesk").then((m) => ({ default: m.CustomerDispatchDesk })));
const ApprovalsInbox = lazy(() => import("./components/pages/ApprovalsInbox").then((m) => ({ default: m.ApprovalsInbox })));
const MemoryLibrary = lazy(() => import("./components/pages/MemoryLibrary").then((m) => ({ default: m.MemoryLibrary })));
const Reports = lazy(() => import("./components/pages/Reports").then((m) => ({ default: m.Reports })));
const ControlTower = lazy(() => import("./components/pages/ControlTower").then((m) => ({ default: m.ControlTower })));
const EvaluationRoom = lazy(() => import("./components/pages/EvaluationRoom").then((m) => ({ default: m.EvaluationRoom })));
const AgentDetail = lazy(() => import("./components/pages/AgentDetail").then((m) => ({ default: m.AgentDetail })));
const TaskDetail = lazy(() => import("./components/pages/TaskDetail").then((m) => ({ default: m.TaskDetail })));
const RunDetail = lazy(() => import("./components/pages/RunDetail").then((m) => ({ default: m.RunDetail })));
const RunLedger = lazy(() => import("./components/pages/RunLedger").then((m) => ({ default: m.RunLedger })));
const ToolCallLedger = lazy(() => import("./components/pages/ToolCallLedger").then((m) => ({ default: m.ToolCallLedger })));
const RuntimeConnectors = lazy(() => import("./components/pages/RuntimeConnectors").then((m) => ({ default: m.RuntimeConnectors })));
const NotionBase = lazy(() => import("./components/pages/NotionBase").then((m) => ({ default: m.NotionBase })));
const TemplateSwitching = lazy(() => import("./components/pages/TemplateSwitching").then((m) => ({ default: m.TemplateSwitching })));
const AuditCenter = lazy(() => import("./components/pages/AuditCenter").then((m) => ({ default: m.AuditCenter })));
const CustomerProjectReport = lazy(() => import("./components/pages/CustomerProjectReport").then((m) => ({ default: m.CustomerProjectReport })));
const PrivateHostAcceptance = lazy(() => import("./components/pages/PrivateHostAcceptance").then((m) => ({ default: m.PrivateHostAcceptance })));
const AccountSecurity = lazy(() => import("./components/pages/AccountSecurity").then((m) => ({ default: m.AccountSecurity })));
const ExperimentDetail = lazy(() => import("./components/pages/ExperimentDetail").then((m) => ({ default: m.ExperimentDetail })));
const Experiments = lazy(() => import("./components/pages/Experiments").then((m) => ({ default: m.Experiments })));

export default function App() {
  return (
    <PreferencesProvider>
      <BrowserRouter>
        <AuthGate>
          <AppShell>
            <Suspense fallback={<div className="p-6 text-sm" style={{ color: "var(--mis-dim)" }}>Loading workspace…</div>}>
            <Routes>
              <Route path="/" element={<Navigate to="/workspace" replace />} />
              <Route path="/workspace" element={<WorkspaceHome />} />
              <Route path="/workspace/pixel-office" element={<PixelOffice />} />
              <Route path="/workspace/tasks" element={<MyTasks />} />
              <Route path="/workspace/agents" element={<AIEmployees />} />
              <Route path="/workspace/dispatch" element={<CustomerDispatchDesk />} />
              <Route path="/workspace/workers" element={<WorkerConsole />} />
              <Route path="/workspace/approvals" element={<ApprovalsInbox />} />
              <Route path="/workspace/memory" element={<MemoryLibrary />} />
              <Route path="/workspace/experiments" element={<Experiments />} />
              <Route path="/workspace/experiments/:id" element={<ExperimentDetail />} />
              <Route path="/solutions/research_lab/*" element={<ResearchLabExtension />} />
              <Route path="/solutions/career_sim/*" element={<CareerSimExtension />} />
              <Route path="/solutions/quant_research/*" element={<QuantResearchExtension />} />
              <Route path="/workspace/reports" element={<Reports />} />
              <Route path="/workspace/account" element={<AccountSecurity />} />
              <Route path="/workspace/customer-projects/:projectId/report" element={<CustomerProjectReport />} />
              <Route path="/admin" element={<ControlTower />} />
              <Route path="/admin/codex" element={<Navigate to="/admin/connectors/codex" replace />} />
              <Route path="/admin/evaluations" element={<EvaluationRoom />} />
              <Route path="/admin/agents/:id" element={<AgentDetail />} />
              <Route path="/admin/tasks/:id" element={<TaskDetail />} />
              <Route path="/admin/runs" element={<RunLedger />} />
              <Route path="/admin/runs/:id" element={<RunDetail />} />
              <Route path="/admin/toolcalls" element={<ToolCallLedger />} />
              <Route path="/admin/connectors" element={<RuntimeConnectors />} />
              <Route path="/admin/connectors/codex" element={<CodexConnection />} />
              <Route path="/admin/bases/notion" element={<NotionBase />} />
              <Route path="/admin/templates" element={<TemplateSwitching />} />
              <Route path="/admin/audit" element={<AuditCenter />} />
              <Route path="/admin/private-host-acceptance" element={<PrivateHostAcceptance />} />
            </Routes>
            </Suspense>
          </AppShell>
        </AuthGate>
      </BrowserRouter>
    </PreferencesProvider>
  );
}
