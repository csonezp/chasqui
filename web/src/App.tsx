import { useCallback, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  api,
  type AuthSession,
  type Boot,
  type Command,
  PROVIDER_META,
  type ProviderProbe,
  setAuthRequiredHandler,
  type Settings,
  type Task,
  useData,
} from "./api";
import {
  ActivityIcon,
  AlertCircleIcon,
  BarChartIcon,
  FileTextIcon,
  LogOutIcon,
  RefreshIcon,
  SettingsIcon,
  TerminalIcon,
} from "./components/Icons";
import LoginView from "./components/LoginView";
import { StatusPill, Toast } from "./components/UiPrimitives";
import Activities from "./pages/Activities";
import ActivityDetail from "./pages/ActivityDetail";
import Dashboard from "./pages/Dashboard";
import Reports from "./pages/Reports";
import SettingsPage from "./pages/Settings";
import SyncCenter from "./pages/SyncCenter";

type RouteState =
  | { page: "能力总览" }
  | { page: "跑步记录" }
  | { page: "活动详情"; activityId: string }
  | { page: "周期复盘"; reportId: string }
  | { page: "同步中心" }
  | { page: "系统设置" };

function parseHash(rawHash: string): RouteState {
  const cleaned = rawHash.replace(/^#/, "").replace(/\/+$/, "") || "/";
  if (cleaned === "/" || cleaned === "/dashboard") {
    return { page: "能力总览" };
  }
  if (cleaned === "/activities") {
    return { page: "跑步记录" };
  }
  if (cleaned.startsWith("/activities/")) {
    const id = decodeURIComponent(cleaned.slice("/activities/".length));
    if (id) return { page: "活动详情", activityId: id };
  }
  if (cleaned === "/reports") {
    return { page: "周期复盘", reportId: "" };
  }
  if (cleaned.startsWith("/reports/")) {
    const id = decodeURIComponent(cleaned.slice("/reports/".length));
    return { page: "周期复盘", reportId: id };
  }
  if (cleaned === "/sync") {
    return { page: "同步中心" };
  }
  if (cleaned === "/settings") {
    return { page: "系统设置" };
  }
  return { page: "能力总览" };
}

const NAV_ITEMS = [
  { id: "能力总览", hash: "#/", icon: <BarChartIcon size={15} /> },
  { id: "跑步记录", hash: "#/activities", icon: <ActivityIcon size={15} /> },
  { id: "周期复盘", hash: "#/reports", icon: <FileTextIcon size={15} /> },
  { id: "同步中心", hash: "#/sync", icon: <TerminalIcon size={15} /> },
  { id: "系统设置", hash: "#/settings", icon: <SettingsIcon size={15} /> },
] as const;

export default function App() {
  const [route, setRoute] = useState<RouteState>(() => parseHash(window.location.hash));
  const [settingsTab, setSettingsTab] = useState<string>("档案");
  const [notice, setNotice] = useState("");
  const [isError, setIsError] = useState(false);
  const [syncingNow, setSyncingNow] = useState(false);
  const [forcedLogin, setForcedLogin] = useState(false);

  const client = useQueryClient();
  const session = useData<AuthSession>("/auth/session", 0);

  const needsAuth =
    forcedLogin || Boolean(session.data?.enabled && !session.data?.authenticated);
  const queriesEnabled = Boolean(session.data && !needsAuth);

  useEffect(() => {
    setAuthRequiredHandler(() => setForcedLogin(true));
    return () => setAuthRequiredHandler(null);
  }, []);

  useEffect(() => {
    const onHash = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const navigateHash = useCallback((hash: string) => {
    if (window.location.hash === hash) {
      setRoute(parseHash(hash));
    } else {
      window.location.hash = hash;
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);

  const navigateSettings = useCallback(
    (tab = "档案") => {
      setSettingsTab(tab);
      navigateHash("#/settings");
    },
    [navigateHash]
  );

  const boot = useData<Boot>("/bootstrap", 5000, queriesEnabled);
  const tasks = useData<Task[]>("/tasks", 5000, queriesEnabled);
  const probes = useData<ProviderProbe[]>("/ai/providers/probe", 0, queriesEnabled);
  const settings = useData<Settings>("/settings", 0, queriesEnabled);

  const command: Command = async (message, work) => {
    try {
      await work();
      setNotice(message);
      setIsError(false);
      await client.invalidateQueries();
      return true;
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "操作失败，请检查配置或服务状态");
      setIsError(true);
      return false;
    }
  };

  if (session.isLoading && !session.data) {
    return (
      <div className="min-h-screen bg-canvas flex items-center justify-center text-sm text-ink-subtle">
        正在连接 Chasqui 本地工作台…
      </div>
    );
  }

  if (needsAuth) {
    return (
      <LoginView
        onSuccess={async () => {
          setForcedLogin(false);
          await client.invalidateQueries();
        }}
      />
    );
  }

  const runningCount = (tasks.data ?? []).filter((t) =>
    ["running", "queued"].includes(t.status)
  ).length;
  const pausedCount = (tasks.data ?? []).filter((t) =>
    ["paused", "interrupted"].includes(t.status)
  ).length;
  const activeProviderLabel = boot.data?.provider
    ? PROVIDER_META[boot.data.provider].label
    : "—";

  const activeNavId =
    route.page === "活动详情" ? "跑步记录" : route.page;

  return (
    <div className="min-h-screen flex flex-col bg-canvas text-ink">
      {/* Sticky Top Header */}
      <header className="sticky top-0 z-30 border-b border-slate-200/90 bg-white/95 backdrop-blur-md">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 h-16 flex items-center justify-between gap-2.5">
          {/* Brand Lockup (Always cleanly visible from 320px to desktop) */}
          <button
            type="button"
            onClick={() => navigateHash("#/")}
            className="flex items-center gap-2.5 min-w-0 text-left focus:outline-none"
          >
            <img
              src="/chasqui-lockup.svg"
              alt="Chasqui"
              width={132}
              height={38}
              className="block h-8 sm:h-9 w-auto shrink-0"
            />
            <span className="hidden xl:inline-flex items-center rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 font-mono text-[10px] font-semibold text-ink-subtle">
              LOCAL · v{boot.data?.health?.version ?? "0.2.0"}
            </span>
          </button>

          {/* Primary Segmented Navigation (Desktop) */}
          <nav
            aria-label="主导航"
            className="hidden md:inline-flex items-center rounded-xl bg-slate-100 p-1"
          >
            {NAV_ITEMS.map((item) => {
              const active = activeNavId === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => navigateHash(item.hash)}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm transition whitespace-nowrap ${
                    active
                      ? "bg-white font-semibold text-ink shadow-card"
                      : "font-medium text-ink-muted hover:text-ink"
                  }`}
                >
                  <span aria-hidden="true" className={active ? "text-coral" : "text-slate-400"}>
                    {item.icon}
                  </span>
                  <span>{item.id}</span>
                  {item.id === "同步中心" && runningCount > 0 && (
                    <span
                      aria-hidden="true"
                      className="h-2 w-2 rounded-full bg-coral animate-pulse-dot"
                    />
                  )}
                  {item.id === "同步中心" && runningCount === 0 && pausedCount > 0 && (
                    <span
                      aria-hidden="true"
                      className="h-2 w-2 rounded-full bg-amber-500"
                    />
                  )}
                  {item.id === "跑步记录" && (boot.data?.activity_count ?? 0) > 0 && (
                    <span
                      aria-hidden="true"
                      className="rounded-md bg-slate-200/80 px-1.5 py-0.2 font-mono text-[11px] font-semibold text-ink-muted tabular-nums"
                    >
                      {boot.data?.activity_count}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>

          {/* Right Action Cluster */}
          <div className="flex items-center gap-2 shrink-0">
            <div className="hidden xl:flex items-center">
              <StatusPill tone="neutral" dot>
                {activeProviderLabel}
              </StatusPill>
            </div>
            <button
              type="button"
              className="btn-coral py-1.5 px-3 sm:px-3.5 text-xs sm:text-sm"
              disabled={syncingNow}
              onClick={async () => {
                setSyncingNow(true);
                try {
                  await command("增量同步任务已提交", () =>
                    api("/sync/incremental", "POST")
                  );
                } finally {
                  setSyncingNow(false);
                }
              }}
            >
              <RefreshIcon size={14} className={syncingNow ? "animate-spin" : ""} />
              <span className="hidden sm:inline">立即增量同步</span>
              <span className="sm:hidden">同步</span>
            </button>
            {(boot.data?.auth_enabled || session.data?.enabled) && (
              <button
                type="button"
                title="退出登录"
                aria-label="退出登录"
                className="rounded-xl border border-slate-200 p-2 text-ink-muted hover:bg-slate-100 hover:text-ink transition"
                onClick={async () => {
                  setForcedLogin(true);
                  await client.cancelQueries();
                  client.clear();
                  await api("/auth/logout", "POST");
                }}
              >
                <LogOutIcon size={15} />
              </button>
            )}
          </div>
        </div>

        {/* Mobile Navigation Strip */}
        <nav
          aria-label="移动端主导航"
          className="md:hidden border-t border-slate-100 bg-white px-2 py-1.5 grid grid-cols-5 gap-1"
        >
          {NAV_ITEMS.map((item) => {
            const active = activeNavId === item.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-label={item.id}
                onClick={() => navigateHash(item.hash)}
                className={`flex flex-col items-center justify-center gap-0.5 rounded-lg py-1 text-[11px] transition ${
                  active
                    ? "bg-coral-soft font-semibold text-coral"
                    : "font-medium text-ink-muted"
                }`}
              >
                <span aria-hidden="true">{item.icon}</span>
                <span className="truncate">{item.id.slice(0, 2)}</span>
              </button>
            );
          })}
        </nav>
      </header>

      {/* Floating Status Toast */}
      <Toast message={notice} isError={isError} onClose={() => setNotice("")} />

      {/* Workspace Body */}
      <main className="flex-1 mx-auto w-full max-w-6xl px-4 sm:px-6 py-5">
        {boot.error && (
          <div className="mb-4 flex items-center gap-2.5 rounded-2xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
            <AlertCircleIcon size={18} className="text-rose-600" />
            <span>无法连接本地后端服务：{boot.error.message}</span>
          </div>
        )}

        {route.page === "能力总览" && (
          <Dashboard
            boot={boot.data}
            probes={probes.data}
            feishuConfigured={Boolean(settings.data && settings.data.feishu.mode !== "off")}
            onNavigateHash={navigateHash}
            onNavigateSettings={navigateSettings}
          />
        )}

        {route.page === "跑步记录" && (
          <Activities
            command={command}
            onOpenDetail={(actId) => navigateHash(`#/activities/${encodeURIComponent(actId)}`)}
          />
        )}

        {route.page === "活动详情" && (
          <ActivityDetail
            key={route.activityId}
            id={route.activityId}
            command={command}
            onBack={() => navigateHash("#/activities")}
          />
        )}

        {route.page === "周期复盘" && (
          <Reports
            selectedReportId={route.reportId}
            command={command}
            onSelectReport={(rid) =>
              navigateHash(rid ? `#/reports/${encodeURIComponent(rid)}` : "#/reports")
            }
            onOpenActivity={(actId) => navigateHash(`#/activities/${encodeURIComponent(actId)}`)}
          />
        )}

        {route.page === "同步中心" && (
          <SyncCenter command={command} boot={boot.data} />
        )}

        {route.page === "系统设置" && (
          <SettingsPage
            command={command}
            tab={settingsTab}
            setTab={setSettingsTab}
          />
        )}
      </main>

      {/* Minimal Local Footer */}
      <footer className="border-t border-slate-200/70 bg-white/60 mt-8">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 py-4 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-subtle">
          <span>Chasqui（查斯基）· 单进程本地跑步分析与 AI 私教工作台</span>
          <span className="font-mono">
            v{boot.data?.health?.version ?? "0.2.0"} · 数据仅存本机 data/ 目录
          </span>
        </div>
      </footer>
    </div>
  );
}
