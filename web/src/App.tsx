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
  ArrowLeftIcon,
  BarChartIcon,
  FileTextIcon,
  LogOutIcon,
  RefreshIcon,
  SettingsIcon,
  TerminalIcon,
} from "./components/Icons";
import LoginView from "./components/LoginView";
import { StatusPill, Toast } from "./components/UiPrimitives";
import { isRootTabRoute, settingsTabToHash, useNavigation } from "./lib/navigation";
import Activities from "./pages/Activities";
import ActivityDetail from "./pages/ActivityDetail";
import Dashboard from "./pages/Dashboard";
import Reports from "./pages/Reports";
import SettingsPage from "./pages/Settings";
import SyncCenter from "./pages/SyncCenter";

const NAV_ITEMS = [
  { id: "能力总览", shortLabel: "总览", hash: "#/", icon: <BarChartIcon size={18} />, desktopIcon: <BarChartIcon size={15} /> },
  { id: "跑步记录", shortLabel: "记录", hash: "#/activities", icon: <ActivityIcon size={18} />, desktopIcon: <ActivityIcon size={15} /> },
  { id: "周期复盘", shortLabel: "复盘", hash: "#/reports", icon: <FileTextIcon size={18} />, desktopIcon: <FileTextIcon size={15} /> },
  { id: "同步中心", shortLabel: "同步", hash: "#/sync", icon: <TerminalIcon size={18} />, desktopIcon: <TerminalIcon size={15} /> },
  { id: "系统设置", shortLabel: "设置", hash: "#/settings", icon: <SettingsIcon size={18} />, desktopIcon: <SettingsIcon size={15} /> },
] as const;

export default function App() {
  const { route, backContext, exitNotice, clearExitNotice, navigate, navigateTab, back } =
    useNavigation();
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

  const navigateHash = useCallback(
    (hash: string) => {
      navigate(hash);
    },
    [navigate]
  );

  const navigateSettings = useCallback(
    (tab = "档案") => {
      navigateTab(settingsTabToHash(tab));
    },
    [navigateTab]
  );

  const setSettingsTab = useCallback(
    (tab: string) => {
      navigate(settingsTabToHash(tab), { replace: true });
    },
    [navigate]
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

  const activeNavId = route.page === "活动详情" ? "跑步记录" : route.page;
  const isMobileSubPage = !isRootTabRoute(route);
  const mobileSubPageTitle =
    route.page === "活动详情"
      ? "跑步复盘详情"
      : route.page === "周期复盘" && route.reportId
        ? "周期复盘报告"
        : route.page;

  const settingsTab = route.page === "系统设置" ? route.settingsTab : "档案";

  return (
    <div className="min-h-screen flex flex-col bg-canvas text-ink">
      {/* Sticky Adaptive Top Bar */}
      <header className="sticky top-0 z-30 border-b border-slate-200/90 bg-white/95 backdrop-blur-md">
        {/* Mobile Sub-page Native Back Header (< md on ActivityDetail / Report Detail) */}
        {isMobileSubPage && (
          <div className="md:hidden h-14 px-2 flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => back(backContext.fromHash)}
              aria-label={`返回${backContext.fromLabel}`}
              className="inline-flex items-center gap-1 rounded-xl px-2.5 py-2 text-sm font-semibold text-ink active:bg-slate-100 transition min-h-[44px]"
            >
              <ArrowLeftIcon size={18} className="text-ink" />
              <span className="max-w-[96px] truncate">{backContext.fromLabel}</span>
            </button>
            <span className="text-sm font-bold text-ink truncate px-1">{mobileSubPageTitle}</span>
            <button
              type="button"
              onClick={() => navigateTab("#/")}
              aria-label="回到能力总览"
              className="inline-flex items-center justify-center rounded-xl px-2.5 py-2 text-xs font-medium text-ink-muted active:bg-slate-100 transition min-h-[44px] min-w-[44px]"
            >
              总览
            </button>
          </div>
        )}

        {/* Primary Header (Always shown on desktop; shown on mobile root tabs) */}
        <div
          className={`mx-auto max-w-6xl px-3.5 sm:px-6 h-14 md:h-16 items-center justify-between gap-2.5 ${
            isMobileSubPage ? "hidden md:flex" : "flex"
          }`}
        >
          {/* Brand Lockup (Always cleanly visible from 320px to desktop on root pages) */}
          <button
            type="button"
            onClick={() => navigateTab("#/")}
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

          {/* Primary Segmented Navigation (Desktop >= md) */}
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
                  onClick={() => navigateTab(item.hash)}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm transition whitespace-nowrap ${
                    active
                      ? "bg-white font-semibold text-ink shadow-card"
                      : "font-medium text-ink-muted hover:text-ink"
                  }`}
                >
                  <span aria-hidden="true" className={active ? "text-coral" : "text-slate-400"}>
                    {item.desktopIcon}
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
              className="btn-coral min-h-[36px] sm:min-h-0 py-1.5 px-3 sm:px-3.5 text-xs sm:text-sm"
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
      </header>

      {/* Floating Status Toast (clears bottom tab bar on mobile) */}
      <Toast
        message={notice}
        isError={isError}
        onClose={() => setNotice("")}
        aboveTabBar={!isMobileSubPage}
      />

      {/* Mobile Root Exit-Guard Toast ("再按一次返回将退出当前页面") */}
      {!notice && exitNotice && (
        <Toast
          message={exitNotice}
          onClose={clearExitNotice}
          aboveTabBar={!isMobileSubPage}
          subtle
        />
      )}

      {/* Workspace Body */}
      <main
        className={`flex-1 mx-auto w-full max-w-6xl px-3.5 sm:px-6 py-4 sm:py-5 ${
          isMobileSubPage ? "pb-[max(1.5rem,env(safe-area-inset-bottom))]" : "pb-tabbar md:pb-6"
        }`}
      >
        {boot.error && (
          <div className="mb-4 flex items-center gap-2.5 rounded-2xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
            <AlertCircleIcon size={18} className="text-rose-600 shrink-0" />
            <span>无法连接本地后端服务：{boot.error.message}</span>
          </div>
        )}

        <div key={route.page === "活动详情" ? `detail-${route.activityId}` : route.page} className="page-enter">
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
              backLabel={backContext.fromLabel}
              onBack={() => back(backContext.fromHash)}
            />
          )}

          {route.page === "周期复盘" && (
            <Reports
              selectedReportId={route.reportId}
              command={command}
              onSelectReport={(rid, replace) =>
                rid
                  ? navigate(`#/reports/${encodeURIComponent(rid)}`, { replace })
                  : back("#/reports")
              }
              onBackToList={() => back("#/reports")}
              onOpenActivity={(actId) =>
                navigateHash(`#/activities/${encodeURIComponent(actId)}`)
              }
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
        </div>
      </main>

      {/* Desktop Footer (Hidden on mobile so Bottom Tab Bar feels native) */}
      <footer className="hidden md:block border-t border-slate-200/70 bg-white/60 mt-8">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 py-4 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-subtle">
          <span>Chasqui（查斯基）· 单进程本地跑步分析与 AI 私教工作台</span>
          <span className="font-mono">
            v{boot.data?.health?.version ?? "0.2.0"} · 数据仅存本机 data/ 目录
          </span>
        </div>
      </footer>

      {/* Modern Fixed Mobile Bottom Tab Bar (Thumb-reachable, frosted glass, hidden on sub-pages) */}
      {!isMobileSubPage && (
        <nav
          aria-label="移动端主导航"
          className="md:hidden fixed bottom-0 inset-x-0 z-30 border-t border-slate-200/90 bg-white/95 backdrop-blur-lg pb-safe shadow-[0_-4px_20px_rgba(22,32,42,0.06)]"
        >
          <div className="grid grid-cols-5 h-[60px] px-1">
            {NAV_ITEMS.map((item) => {
              const active = activeNavId === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  aria-label={item.id}
                  aria-current={active ? "page" : undefined}
                  onClick={() => navigateTab(item.hash)}
                  className={`relative flex flex-col items-center justify-center gap-0.5 rounded-xl transition active:scale-95 ${
                    active ? "text-coral" : "text-ink-muted"
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className={`relative flex h-7 w-11 items-center justify-center rounded-full transition-colors ${
                      active ? "bg-coral-soft text-coral" : "text-slate-500"
                    }`}
                  >
                    {item.icon}
                    {item.id === "同步中心" && runningCount > 0 && (
                      <span className="absolute top-0.5 right-2 h-2 w-2 rounded-full bg-coral ring-2 ring-white animate-pulse-dot" />
                    )}
                    {item.id === "同步中心" && runningCount === 0 && pausedCount > 0 && (
                      <span className="absolute top-0.5 right-2 h-2 w-2 rounded-full bg-amber-500 ring-2 ring-white" />
                    )}
                  </span>
                  <span className={`text-[11px] leading-none ${active ? "font-bold" : "font-medium"}`}>
                    {item.shortLabel}
                  </span>
                </button>
              );
            })}
          </div>
        </nav>
      )}
    </div>
  );
}
