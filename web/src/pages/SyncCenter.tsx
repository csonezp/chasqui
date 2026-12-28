import { useEffect, useRef, useState } from "react";
import {
  api,
  type Boot,
  CARD_TYPE_LABELS,
  type Command,
  formatActiveEngineLabel,
  formatBytes,
  formatCountdown,
  formatDateTime,
  formatTimeOnly,
  type NotificationItem,
  prefix,
  type Settings,
  STATES,
  type Task,
  TASK_TYPE_LABELS,
  uploadZipFile,
  useData,
} from "../api";
import {
  AlertCircleIcon,
  BellIcon,
  CheckCircleIcon,
  ClockIcon,
  KeyIcon,
  PauseIcon,
  PlayIcon,
  RefreshIcon,
  ShieldIcon,
  SparklesIcon,
  TerminalIcon,
  UploadIcon,
} from "../components/Icons";
import {
  ConfirmModal,
  EmptyState,
  PasswordInput,
  ProgressBar,
  StatusPill,
  statusTone,
  ToggleSwitch,
} from "../components/UiPrimitives";

interface LogEntry {
  id: number;
  time: string;
  stage: string;
  message: string;
  kind: string;
}

const ACTIVE_TASK_STATES = new Set(["running", "queued"]);
const RESUMABLE_TASK_STATES = new Set(["paused", "interrupted", "failed"]);

export default function SyncCenter({
  command,
  boot,
}: {
  command: Command;
  boot?: Boot;
}) {
  // Garmin auth state
  const [authTab, setAuthTab] = useState<"key" | "password">("key");
  const [apiKey, setApiKey] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [mfaSessionId, setMfaSessionId] = useState("");
  const [mfaCode, setMfaCode] = useState("");
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));

  // Backfill state (independent from replay!)
  const [backfillTab, setBackfillTab] = useState<"zip" | "api">("zip");
  const [apiSyncStart, setApiSyncStart] = useState("");
  const [zipRange, setZipRange] = useState("recent");
  const [zipStart, setZipStart] = useState("");
  const [zipEnd, setZipEnd] = useState("");
  let zipRangeError = "";
  if (zipRange === "custom") {
    if (!zipStart && !zipEnd) zipRangeError = "请至少选择一个日期。";
    else if (zipStart && zipEnd && zipStart > zipEnd) zipRangeError = "开始日期不能晚于结束日期。";
  }
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadStats, setUploadStats] = useState<{
    name: string;
    loaded: number;
    total: number;
  } | null>(null);

  // Replay studio state (dedicated date picker & window size)
  const [requestedGranularity, setGranularity] = useState<"per_item" | "window_batch">("per_item");
  const [windowSize, setWindowSize] = useState(5);
  const [recalibrateFit, setRecalibrateFit] = useState(false);
  const [replayStartDate, setReplayStartDate] = useState("");

  // Mobile section switcher (< lg) to avoid 6000px endless scroll while keeping all 5 bands visible on desktop
  const [mobileSection, setMobileSection] = useState<"import" | "tasks" | "policy">("import");

  // Task & SSE state
  const [selectedTaskId, setSelectedTaskId] = useState("");
  const [taskFilter, setTaskFilter] = useState<"all" | "active" | "issue">("all");
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [sseConnected, setSseConnected] = useState(false);
  const [streamEpoch, setStreamEpoch] = useState(0);
  const logBoxRef = useRef<HTMLDivElement>(null);

  // Confirmation modal state
  const [confirmState, setConfirmState] = useState<{
    title: string;
    description: string;
    confirmLabel: string;
    danger?: boolean;
    onConfirm: () => void;
  } | null>(null);

  const tasks = useData<Task[]>("/tasks", 2500);
  const outbox = useData<NotificationItem[]>("/notifications/outbox", 4000);
  const settings = useData<Settings>("/settings");

  const cooldownUntil = boot?.garmin.cooldown_until ?? 0;
  const inCooldown = cooldownUntil > nowSec;

  useEffect(() => {
    if (!inCooldown) return;
    const timer = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [inCooldown]);

  const activeTaskId = selectedTaskId || tasks.data?.[0]?.task_id || "";
  const activeTask = tasks.data?.find((t) => t.task_id === activeTaskId);

  // Connect persisted SSE stream without wiping logs during normal state progression
  useEffect(() => {
    if (!activeTaskId) {
      setLogs([]);
      setSseConnected(false);
      return;
    }
    setLogs([]);
    let seq = 0;
    const stream = new EventSource(prefix + `/tasks/${activeTaskId}/events`);
    setSseConnected(true);

    const onEvent = (ev: Event) => {
      const me = ev as MessageEvent;
      let parsed: Record<string, unknown> = {};
      try {
        parsed = JSON.parse(me.data) as Record<string, unknown>;
      } catch {
        parsed = { message: me.data };
      }
      seq += 1;
      const entry: LogEntry = {
        id: Number(me.lastEventId) || seq,
        time: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
        stage: String(parsed.stage || parsed.status || ev.type),
        message: String(parsed.message || parsed.stage || parsed.status || ""),
        kind: ev.type,
      };
      setLogs((prev) => {
        if (prev.some((item) => item.id === entry.id && me.lastEventId)) return prev;
        return [...prev.slice(-119), entry];
      });
      if (ev.type === "done") {
        setSseConnected(false);
        stream.close();
      }
    };

    ["stage", "progress", "log", "error", "done"].forEach((type) =>
      stream.addEventListener(type, onEvent)
    );
    stream.onerror = () => {
      setSseConnected(false);
    };

    return () => {
      setSseConnected(false);
      stream.close();
    };
  }, [activeTaskId, streamEpoch]);

  useEffect(() => {
    const el = logBoxRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [logs]);

  const queueTask = async (path: string, body?: unknown, successMsg = "后台任务已提交") =>
    command(successMsg, async () => {
      const result = await api<{ task_id: string; joined?: boolean }>(path, "POST", body);
      setSelectedTaskId(result.task_id);
      setStreamEpoch((n) => n + 1);
    });

  async function handleZipUpload(file?: File) {
    if (!file || uploading || zipRangeError) return;
    const dates = new URLSearchParams();
    if (zipRange === "recent") dates.set("recent_three_months", "true");
    if (zipRange === "custom") {
      if (zipStart) dates.set("start_date", zipStart);
      if (zipEnd) dates.set("end_date", zipEnd);
    }
    setUploading(true);
    setUploadStats({ name: file.name, loaded: 0, total: file.size });
    try {
      await command("官方 ZIP 已接收并进入后台解析队列", async () => {
        const res = await uploadZipFile(file, (loaded, total) => {
          setUploadStats({ name: file.name, loaded, total });
        }, dates);
        setSelectedTaskId(res.task_id);
        setStreamEpoch((n) => n + 1);
      });
    } finally {
      setUploading(false);
      setUploadStats(null);
    }
  }

  const filteredTasks = (tasks.data ?? []).filter((t) => {
    if (taskFilter === "active") return ACTIVE_TASK_STATES.has(t.status);
    if (taskFilter === "issue") return RESUMABLE_TASK_STATES.has(t.status);
    return true;
  });

  const activeProviderLabel = formatActiveEngineLabel(boot);
  const canBatch = boot?.collaboration_mode === "algo_score_ai_review" || boot?.collaboration_mode === "local_only";
  const granularity = canBatch ? requestedGranularity : "per_item";
  const runningTasksCount = (tasks.data ?? []).filter((t) => ACTIVE_TASK_STATES.has(t.status)).length;
  const issueTasksCount = (tasks.data ?? []).filter((t) => RESUMABLE_TASK_STATES.has(t.status)).length;
  const liveBannerTask = (tasks.data ?? []).find(
    (t) => ACTIVE_TASK_STATES.has(t.status) || RESUMABLE_TASK_STATES.has(t.status)
  );

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Mobile Section Switcher (< lg) */}
      <div className="lg:hidden sticky top-14 z-20 -mx-3.5 px-3.5 py-2 bg-canvas/95 backdrop-blur-md border-b border-slate-200/70 space-y-2">
        <div
          role="tablist"
          aria-label="同步中心分区"
          className="grid grid-cols-3 rounded-xl bg-slate-200/70 p-1 text-xs font-medium"
        >
          {(
            [
              ["import", "导入与授权", 0],
              ["tasks", "任务与日志", runningTasksCount || issueTasksCount],
              ["policy", "重评与策略", 0],
            ] as const
          ).map(([key, label, badge]) => {
            const active = mobileSection === key;
            return (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setMobileSection(key)}
                className={`inline-flex items-center justify-center gap-1.5 rounded-lg py-2 transition ${
                  active
                    ? "bg-white text-ink font-bold shadow-card"
                    : "text-ink-muted"
                }`}
              >
                <span>{label}</span>
                {badge > 0 && (
                  <span
                    className={`inline-flex h-4 min-w-[16px] items-center justify-center rounded-full px-1 font-mono text-[10px] font-bold text-white ${
                      runningTasksCount > 0 ? "bg-coral" : "bg-amber-500"
                    }`}
                  >
                    {badge}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {/* Always-accessible live task banner when viewing other sections on mobile */}
        {liveBannerTask && mobileSection !== "tasks" && (
          <button
            type="button"
            onClick={() => {
              setSelectedTaskId(liveBannerTask.task_id);
              setMobileSection("tasks");
            }}
            className="w-full rounded-xl border border-coral-border bg-white px-3 py-2 flex items-center justify-between gap-2 text-left shadow-card active:scale-[0.99]"
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5">
                <span
                  className={`h-2 w-2 rounded-full shrink-0 ${
                    ACTIVE_TASK_STATES.has(liveBannerTask.status)
                      ? "bg-coral animate-pulse-dot"
                      : "bg-amber-500"
                  }`}
                />
                <span className="text-xs font-bold text-ink truncate">
                  {TASK_TYPE_LABELS[liveBannerTask.task_type] ?? liveBannerTask.task_type}
                </span>
                <span className="font-mono text-[11px] text-ink-subtle tabular-nums shrink-0">
                  {liveBannerTask.processed_items}/{liveBannerTask.total_items || "?"}
                </span>
              </div>
              <p className="text-[11px] text-ink-muted truncate mt-0.5">
                {liveBannerTask.current_message}
              </p>
            </div>
            <span className="text-xs font-semibold text-coral shrink-0">查看日志 ›</span>
          </button>
        )}
      </div>

      {/* Band 1: Garmin Auth + Historical Backfill */}
      <div
        className={`grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-5 ${
          mobileSection === "import" ? "grid" : "hidden lg:grid"
        }`}
      >
        {/* Card 1: Garmin CN Auth */}
        <article className="surface-card p-5 flex flex-col justify-between">
          <div>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-100 text-ink">
                  <KeyIcon size={18} />
                </span>
                <div>
                  <h2 className="text-base font-bold text-ink">佳明国区授权</h2>
                  <p className="text-xs text-ink-subtle">
                    connect.garmin.cn · 官方只读 Personal API Key 优先
                  </p>
                </div>
              </div>
              <StatusPill
                tone={
                  !boot || boot.garmin.mode === "none"
                    ? "neutral"
                    : boot.garmin.invalid || inCooldown
                      ? "danger"
                      : "success"
                }
                dot
              >
                {boot?.garmin.invalid
                  ? "Key / 会话失效"
                  : inCooldown
                    ? "频控冷却中"
                    : boot?.garmin.mode === "personal_api"
                      ? "Personal API Key"
                      : boot?.garmin.mode === "password"
                        ? "账密会话有效"
                        : "未配置授权"}
              </StatusPill>
            </div>

            {inCooldown && (
              <div className="mt-3.5 flex items-center gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900">
                <AlertCircleIcon size={16} className="text-amber-600" />
                <span>
                  已触发佳明 429 频控熔断，冷却剩余{" "}
                  <strong className="font-mono tabular-nums">{formatCountdown(cooldownUntil)}</strong>
                  （至 {new Date(cooldownUntil * 1000).toLocaleString("zh-CN")}）
                </span>
              </div>
            )}

            {boot?.garmin.invalid && (
              <div className="mt-3.5 flex items-center gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-800">
                <AlertCircleIcon size={16} className="text-rose-600" />
                <span>当前授权已失效或被撤销，请更新 Personal API Key 或重新授权。</span>
              </div>
            )}

            {/* Auth Mode Switcher */}
            <div className="mt-4 inline-flex rounded-xl bg-slate-100 p-1 text-xs font-medium">
              <button
                type="button"
                onClick={() => setAuthTab("key")}
                className={`rounded-lg px-3 py-1.5 transition ${
                  authTab === "key"
                    ? "bg-white text-ink shadow-card font-semibold"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                Personal API Key（推荐）
              </button>
              <button
                type="button"
                onClick={() => setAuthTab("password")}
                className={`rounded-lg px-3 py-1.5 transition ${
                  authTab === "password"
                    ? "bg-white text-ink shadow-card font-semibold"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                账密 + MFA（备选）
              </button>
            </div>

            {authTab === "key" ? (
              <div className="mt-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-slate-50 px-3 py-2 text-xs text-ink-muted">
                  <span>
                    已存 Key：
                    <strong className="font-mono text-ink ml-1">
                      {boot?.garmin.api_key || "未保存"}
                    </strong>
                  </span>
                  <span className="font-mono text-[11px] text-ink-subtle">
                    最近鉴权：{formatDateTime(boot?.garmin.last_auth)}
                  </span>
                </div>

                <div>
                  <label htmlFor="garmin-api-key" className="field-label">
                    Personal API Key（仅本机 chmod 600 保存）
                  </label>
                  <PasswordInput
                    id="garmin-api-key"
                    value={apiKey}
                    onChange={setApiKey}
                    placeholder="粘贴你在 connect.garmin.cn 生成的只读 Key"
                  />
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={!apiKey.trim()}
                    onClick={() =>
                      command("佳明只读 API Key 已保存", async () => {
                        await api("/garmin/auth/personal-api-key", "PUT", {
                          api_key: apiKey.trim(),
                        });
                        setApiKey("");
                      })
                    }
                  >
                    保存 Key
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={boot?.garmin.mode === "none"}
                    onClick={() =>
                      command("佳明连通性测试通过", () => api("/garmin/auth/test", "POST"))
                    }
                  >
                    测试连通
                  </button>
                  <button
                    type="button"
                    className="btn-ghost text-rose-600 hover:bg-rose-50 hover:text-rose-700"
                    disabled={boot?.garmin.mode === "none"}
                    onClick={() =>
                      setConfirmState({
                        title: "清除本机佳明授权？",
                        description:
                          "将删除本地保存的 Personal API Key 与会话令牌，不影响已归档的跑步记录和评分结果。",
                        confirmLabel: "确认清除",
                        danger: true,
                        onConfirm: () => {
                          setConfirmState(null);
                          void command("已清除本机佳明授权", () =>
                            api("/garmin/auth/logout", "POST")
                          );
                        },
                      })
                    }
                  >
                    清除授权
                  </button>
                </div>

                <details className="rounded-xl border border-slate-100 bg-slate-50/70 px-3.5 py-2.5 text-xs text-ink-muted">
                  <summary className="cursor-pointer font-semibold text-ink">
                    如何生成佳明国区 Personal API Key？
                  </summary>
                  <ol className="mt-2 list-decimal list-inside space-y-1 leading-relaxed">
                    <li>登录佳明国区网页端（connect.garmin.cn）</li>
                    <li>进入「账号设置 → 个人 API Key」创建只读 Key（建议有效期 180–365 天）</li>
                    <li>将生成的 Key 粘贴至上方保存，点击「测试连通」即可自动换取 24 小时令牌</li>
                  </ol>
                </details>
              </div>
            ) : (
              <div className="mt-4 space-y-3">
                {boot?.garmin.mode === "personal_api" && (
                  <div className="rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900">
                    当前正在使用 <strong>Personal API Key</strong>。若需改用账密通道，请先切回左侧点击「清除授权」。
                  </div>
                )}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label htmlFor="garmin-email" className="field-label">
                      佳明国区账号（邮箱/手机号）
                    </label>
                    <input
                      id="garmin-email"
                      className="field-input"
                      autoComplete="username"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      placeholder="runner@example.com"
                    />
                  </div>
                  <div>
                    <label htmlFor="garmin-password" className="field-label">
                      登录密码（仅当次鉴权使用，绝不落盘）
                    </label>
                    <PasswordInput
                      id="garmin-password"
                      value={password}
                      onChange={setPassword}
                      autoComplete="current-password"
                      placeholder="输入佳明密码"
                    />
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={!email.trim() || !password}
                    onClick={() =>
                      command("账密授权请求已处理", async () => {
                        try {
                          const res = await api<{ session_id?: string; mfa_required?: boolean }>(
                            "/garmin/auth/login",
                            "POST",
                            { email: email.trim(), password }
                          );
                          setMfaSessionId(res.session_id || "");
                        } finally {
                          setPassword("");
                        }
                      })
                    }
                  >
                    发起登录授权
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={boot?.garmin.mode === "none"}
                    onClick={() =>
                      command("佳明连通性测试通过", () => api("/garmin/auth/test", "POST"))
                    }
                  >
                    测试会话
                  </button>
                </div>

                {mfaSessionId && (
                  <div className="rounded-xl border border-coral-border bg-coral-soft/60 p-3.5 space-y-2.5">
                    <p className="text-xs font-semibold text-ink">
                      需要二次验证（MFA）：请输入手机或邮箱收到的验证码
                    </p>
                    <div className="flex gap-2">
                      <input
                        className="field-input max-w-[200px] font-mono"
                        value={mfaCode}
                        onChange={(e) => setMfaCode(e.target.value)}
                        placeholder="6 位验证码"
                      />
                      <button
                        type="button"
                        className="btn-coral"
                        disabled={!mfaCode.trim()}
                        onClick={() =>
                          command("MFA 验证通过，会话已保存", async () => {
                            await api("/garmin/auth/mfa", "POST", {
                              session_id: mfaSessionId,
                              code: mfaCode.trim(),
                            });
                            setMfaSessionId("");
                            setMfaCode("");
                          })
                        }
                      >
                        提交验证码
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </article>

        {/* Card 2: Historical Backfill Dual Entry */}
        <article className="surface-card p-5 flex flex-col justify-between">
          <div>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-coral-soft text-coral">
                  <UploadIcon size={18} />
                </span>
                <div>
                  <h2 className="text-base font-bold text-ink">历史全量导入</h2>
                  <p className="text-xs text-ink-subtle">
                    双入口共用三级去重、FIT 校准与初始能力基线报告
                  </p>
                </div>
              </div>
              <StatusPill tone="coral">零频控推荐 ZIP</StatusPill>
            </div>

            <div className="mt-4 inline-flex rounded-xl bg-slate-100 p-1 text-xs font-medium">
              <button
                type="button"
                onClick={() => setBackfillTab("zip")}
                className={`rounded-lg px-3 py-1.5 transition ${
                  backfillTab === "zip"
                    ? "bg-white text-ink shadow-card font-semibold"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                官方全量 ZIP 导入
              </button>
              <button
                type="button"
                onClick={() => setBackfillTab("api")}
                className={`rounded-lg px-3 py-1.5 transition ${
                  backfillTab === "api"
                    ? "bg-white text-ink shadow-card font-semibold"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                自动 API 全量同步
              </button>
            </div>

            {backfillTab === "zip" ? (
              <div className="mt-4 space-y-3">
                <fieldset disabled={uploading} className="space-y-3">
                  <label className="block">
                    <span className="field-label">ZIP 导入日期范围</span>
                    <select className="field-input" value={zipRange} onChange={(e) => setZipRange(e.target.value)}>
                      <option value="recent">最近三个月</option>
                      <option value="custom">自选日期</option>
                      <option value="all">全部历史</option>
                    </select>
                  </label>
                  {zipRange === "custom" && (
                    <div className="grid grid-cols-2 gap-3">
                      <label className="block">
                        <span className="field-label">开始日期</span>
                        <input type="date" className="field-input" value={zipStart} max={zipEnd || undefined}
                          onChange={(e) => setZipStart(e.target.value)} />
                      </label>
                      <label className="block">
                        <span className="field-label">结束日期</span>
                        <input type="date" className="field-input" value={zipEnd} min={zipStart || undefined}
                          onChange={(e) => setZipEnd(e.target.value)} />
                      </label>
                    </div>
                  )}
                  {zipRange !== "all" && (
                    <p className="text-xs text-ink-muted">
                      按活动开始日期筛选，含首尾两天{settings.data ? `（${settings.data.sync.timezone}）` : ""}。
                      {zipRange === "recent" && "从三个月前的同日算到今天。"}
                    </p>
                  )}
                  {zipRangeError && <p role="alert" className="text-xs text-amber-700">{zipRangeError}</p>}
                </fieldset>
                <label
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragging(true);
                  }}
                  onDragLeave={() => setDragging(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragging(false);
                    void handleZipUpload(e.dataTransfer.files[0]);
                  }}
                  className={`flex flex-col items-center justify-center rounded-2xl border-2 border-dashed px-5 py-7 text-center transition cursor-pointer ${
                    uploading
                      ? "border-coral bg-coral-soft/50 cursor-wait"
                      : dragging
                        ? "border-coral bg-coral-soft/70"
                        : "border-slate-300 bg-slate-50/70 hover:border-coral/70 hover:bg-coral-soft/30"
                  }`}
                >
                  <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-white text-coral shadow-card border border-slate-200/80 mb-3">
                    <UploadIcon size={20} />
                  </div>
                  {uploading && uploadStats ? (
                    <div className="w-full max-w-xs space-y-2">
                      <p className="text-sm font-semibold text-ink truncate">
                        正在流式上传 {uploadStats.name}
                      </p>
                      <ProgressBar
                        value={uploadStats.loaded}
                        max={uploadStats.total || 1}
                        tone="coral"
                        height={8}
                      />
                      <p className="text-xs font-mono text-ink-muted tabular-nums">
                        {formatBytes(uploadStats.loaded)} / {formatBytes(uploadStats.total)} ·{" "}
                        {uploadStats.total > 0
                          ? Math.round((uploadStats.loaded / uploadStats.total) * 100)
                          : 0}
                        %（请勿关闭页面）
                      </p>
                    </div>
                  ) : (
                    <>
                      <p className="text-sm font-semibold text-ink">
                        拖拽佳明官方导出 .zip 到此处，或点击选择文件
                      </p>
                      <p className="mt-1 text-xs text-ink-subtle">
                        支持 1GB+ 大包流式解压，自动过滤跑步类原始 FIT 与汇总 JSON，无需提前登录佳明
                      </p>
                    </>
                  )}
                  <input
                    type="file"
                    accept=".zip"
                    disabled={uploading || Boolean(zipRangeError)}
                    className="sr-only"
                    onChange={(e) => {
                      void handleZipUpload(e.target.files?.[0]);
                      e.target.value = "";
                    }}
                  />
                </label>

                <details className="rounded-xl border border-slate-100 bg-slate-50/70 px-3.5 py-2.5 text-xs text-ink-muted">
                  <summary className="cursor-pointer font-semibold text-ink">
                    如何从佳明官网导出历史全量数据包？
                  </summary>
                  <ol className="mt-2 list-decimal list-inside space-y-1 leading-relaxed">
                    <li>访问佳明国区账号管理页面，找到「数据管理 → 导出您的所有数据」</li>
                    <li>等待佳明发送邮件通知后下载完整的官方压缩包（.zip）</li>
                    <li>保持原 .zip 文件不要解压，直接拖入上方区域即可自动解析归档</li>
                  </ol>
                </details>
              </div>
            ) : (
              <div className="mt-4 space-y-3.5">
                <div className="rounded-xl border border-slate-200/80 bg-slate-50 p-3.5 text-xs text-ink-muted leading-relaxed">
                  适合历史记录较少（几十条以内）或补拉指定日期之后的场景。后端强制单线程串行拉取，每次下载 FIT 附带{" "}
                  <strong className="text-ink">2–4 秒随机间隔</strong> 并持久化断点，支持暂停与断点续传。
                </div>

                <div>
                  <label htmlFor="api-sync-start" className="field-label">
                    API 同步起始日期（留空表示同步全部历史）
                  </label>
                  <input
                    id="api-sync-start"
                    type="date"
                    className="field-input max-w-xs"
                    value={apiSyncStart}
                    onChange={(e) => setApiSyncStart(e.target.value)}
                  />
                </div>

                <div className="pt-1 flex flex-wrap items-center gap-2.5">
                  <button
                    type="button"
                    className="btn-primary"
                    onClick={() =>
                      queueTask(
                        "/sync/full",
                        { start_date: apiSyncStart || null },
                        "限速 API 全量同步任务已加入队列"
                      )
                    }
                  >
                    <RefreshIcon size={15} />
                    开始限速 API 全量同步
                  </button>
                  {boot?.garmin.mode === "none" && (
                    <span className="text-xs text-amber-700">提示：请先在左侧完成佳明授权</span>
                  )}
                </div>
              </div>
            )}
          </div>
        </article>
      </div>

      {/* Band 2: Published Initial Baseline Report (if present) */}
      {boot?.baseline && (
        <section
          className={`surface-card overflow-hidden border-coral-border/80 ${
            mobileSection === "import" ? "block" : "hidden lg:block"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 bg-gradient-to-r from-coral-soft/80 to-white px-5 py-3 border-b border-coral-border/40">
            <div className="flex items-center gap-2">
              <SparklesIcon size={16} className="text-coral" />
              <span className="text-xs font-bold uppercase tracking-wider text-coral">
                INITIAL BASELINE REPORT · 初始能力基线报告
              </span>
            </div>
            <StatusPill tone="success">已发布</StatusPill>
          </div>
          <div className="p-5">
            <h3 className="text-lg font-bold text-ink">{boot.baseline.headline}</h3>
            <p className="mt-2 text-sm leading-relaxed text-ink-soft">{boot.baseline.summary}</p>
            {boot.baseline.recommendations.length > 0 && (
              <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-2.5">
                {boot.baseline.recommendations.map((rec, idx) => (
                  <div
                    key={idx}
                    className="flex items-start gap-2.5 rounded-xl bg-slate-50 px-3.5 py-2.5 text-xs text-ink"
                  >
                    <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-coral-soft text-coral font-mono font-bold text-[11px]">
                      {idx + 1}
                    </span>
                    <span className="leading-relaxed">{rec}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </section>
      )}

      {/* Band 3: Background Tasks Queue & Live SSE Terminal Console */}
      <section
        className={`surface-card overflow-hidden ${
          mobileSection === "tasks" ? "block" : "hidden lg:block"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-ink text-white">
              <TerminalIcon size={15} />
            </span>
            <div>
              <h2 className="text-sm font-bold text-ink">后台任务队列与实时进度（SSE）</h2>
              <p className="text-xs text-ink-subtle">
                单写互斥调度 · 基于 task_events + Last-Event-ID 持久化事件流，刷新不丢进度
              </p>
            </div>
          </div>

          <div className="inline-flex rounded-xl bg-slate-100 p-1 text-xs font-medium">
            {(
              [
                ["all", `全部 (${tasks.data?.length ?? 0})`],
                [
                  "active",
                  `进行中 (${(tasks.data ?? []).filter((t) => ACTIVE_TASK_STATES.has(t.status)).length})`,
                ],
                [
                  "issue",
                  `暂停/异常 (${(tasks.data ?? []).filter((t) => RESUMABLE_TASK_STATES.has(t.status)).length})`,
                ],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setTaskFilter(key)}
                className={`rounded-lg px-2.5 py-1 transition tabular-nums ${
                  taskFilter === key
                    ? "bg-white text-ink shadow-card font-semibold"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-12 divide-y lg:divide-y-0 lg:divide-x divide-slate-100">
          {/* Task list column */}
          <div className="lg:col-span-5 max-h-[260px] lg:max-h-[380px] overflow-y-auto thin-scroll p-3 space-y-1.5">
            {filteredTasks.length === 0 ? (
              <EmptyState
                icon={<ClockIcon size={20} />}
                title="暂无后台任务"
                description="上传官方 ZIP、触发佳明同步或启动串行重评后，实时任务会出现在这里。"
              />
            ) : (
              filteredTasks.map((row) => {
                const isSelected = row.task_id === activeTaskId;
                const isActive = ACTIVE_TASK_STATES.has(row.status);
                return (
                  <button
                    key={row.task_id}
                    type="button"
                    onClick={() => setSelectedTaskId(row.task_id)}
                    className={`w-full rounded-xl border p-3 text-left transition ${
                      isSelected
                        ? "border-coral/50 bg-coral-soft/45 shadow-card"
                        : "border-transparent hover:border-slate-200 hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-semibold text-ink truncate">
                        {TASK_TYPE_LABELS[row.task_type] ?? row.task_type}
                      </span>
                      <StatusPill
                        tone={statusTone(row.status)}
                        dot
                        pulse={isActive}
                      >
                        {STATES[row.status] ?? row.status}
                      </StatusPill>
                    </div>
                    <p className="mt-1 text-xs text-ink-muted truncate">
                      {row.current_message || "等待执行"}
                    </p>
                    <div className="mt-2 flex items-center justify-between text-[11px] text-ink-subtle font-mono tabular-nums">
                      <span>
                        进度 {row.processed_items}/{row.total_items || "?"}
                        {row.failed_items > 0 ? ` · 失败 ${row.failed_items}` : ""}
                      </span>
                      <span>{formatDateTime(row.created_at)}</span>
                    </div>
                  </button>
                );
              })
            )}
          </div>

          {/* Selected task monitor + SSE log console */}
          <div className="lg:col-span-7 p-4 flex flex-col justify-between gap-4 bg-slate-50/40">
            {activeTask ? (
              <>
                <div className="space-y-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <h3 className="text-sm font-bold text-ink">
                          {TASK_TYPE_LABELS[activeTask.task_type] ?? activeTask.task_type}
                        </h3>
                        <span className="rounded-md bg-slate-200/70 px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
                          #{activeTask.task_id.slice(0, 8)}
                        </span>
                      </div>
                      <p className="mt-0.5 text-xs text-ink-muted">
                        {activeTask.current_message}
                      </p>
                    </div>
                    <StatusPill
                      tone={statusTone(activeTask.status)}
                      dot
                      pulse={ACTIVE_TASK_STATES.has(activeTask.status)}
                    >
                      {STATES[activeTask.status] ?? activeTask.status}
                    </StatusPill>
                  </div>

                  {/* Progress telemetry */}
                  <div className="rounded-xl border border-slate-200/80 bg-white p-3 space-y-2">
                    <div className="flex items-center justify-between text-xs tabular-nums">
                      <span className="font-medium text-ink">
                        阶段：<span className="font-mono">{activeTask.current_stage}</span>
                      </span>
                      <span className="font-mono font-semibold text-ink">
                        {activeTask.total_items > 0
                          ? `${Math.min(100, Math.round((activeTask.processed_items / activeTask.total_items) * 100))}%`
                          : activeTask.status === "completed"
                            ? "100%"
                            : "进行中"}
                      </span>
                    </div>
                    <ProgressBar
                      value={activeTask.status === "completed" && !activeTask.total_items ? 100 : activeTask.processed_items}
                      max={activeTask.total_items || 100}
                      indeterminate={ACTIVE_TASK_STATES.has(activeTask.status) && !activeTask.total_items}
                      tone={
                        activeTask.status === "failed"
                          ? "danger"
                          : activeTask.status === "completed"
                            ? "success"
                            : activeTask.status === "paused" || activeTask.status === "interrupted"
                              ? "warning"
                              : "coral"
                      }
                      height={8}
                    />
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-ink-subtle tabular-nums">
                      <span>已处理 <strong className="text-ink">{activeTask.processed_items}</strong></span>
                      <span>总计 <strong className="text-ink">{activeTask.total_items || "—"}</strong></span>
                      <span>跳过 <strong className="text-ink">{activeTask.skipped_items}</strong></span>
                      <span>
                        失败{" "}
                        <strong className={activeTask.failed_items > 0 ? "text-rose-600" : "text-ink"}>
                          {activeTask.failed_items}
                        </strong>
                      </span>
                      {activeTask.checkpoint_activity_id && (
                        <span className="font-mono">
                          断点 {activeTask.checkpoint_activity_id.slice(0, 8)}
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Task controls */}
                  {(ACTIVE_TASK_STATES.has(activeTask.status) ||
                    RESUMABLE_TASK_STATES.has(activeTask.status)) && (
                    <div className="flex flex-wrap items-center gap-2">
                      {ACTIVE_TASK_STATES.has(activeTask.status) && (
                        <button
                          type="button"
                          className="btn-secondary"
                          onClick={() =>
                            command("已请求暂停当前任务", () =>
                              api(`/tasks/${activeTaskId}/pause`, "POST")
                            )
                          }
                        >
                          <PauseIcon size={14} />
                          暂停任务
                        </button>
                      )}
                      {RESUMABLE_TASK_STATES.has(activeTask.status) && (
                        <button
                          type="button"
                          className="btn-coral"
                          onClick={() =>
                            command("已请求沿用冻结配置从断点续跑", async () => {
                              await api(`/tasks/${activeTaskId}/resume`, "POST");
                              setStreamEpoch((n) => n + 1);
                            })
                          }
                        >
                          <PlayIcon size={14} />
                          沿用冻结配置续跑
                        </button>
                      )}
                      {(activeTask.status === "queued" ||
                        RESUMABLE_TASK_STATES.has(activeTask.status)) && (
                        <button
                          type="button"
                          className="btn-danger"
                          onClick={() =>
                            setConfirmState({
                              title: "取消该任务并释放队列？",
                              description:
                                "取消后未发布的评分草稿将丢弃，但已入库的原始 FIT 文件与旧版已发布评分完全不受影响。",
                              confirmLabel: "确认取消任务",
                              danger: true,
                              onConfirm: () => {
                                setConfirmState(null);
                                void command("任务已取消，队列已释放", () =>
                                  api(`/tasks/${activeTaskId}/cancel`, "POST")
                                );
                              },
                            })
                          }
                        >
                          取消并释放队列
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {/* Dark Terminal SSE Log Box */}
                <div className="rounded-xl bg-[#111821] text-slate-200 overflow-hidden border border-slate-800">
                  <div className="flex items-center justify-between border-b border-slate-800 px-3.5 py-2 text-[11px] font-mono text-slate-400">
                    <span className="inline-flex items-center gap-2">
                      <span
                        className={`h-2 w-2 rounded-full ${
                          sseConnected ? "bg-emerald-400 animate-pulse-dot" : "bg-slate-500"
                        }`}
                      />
                      {sseConnected ? "SSE 实时事件流" : "事件记录（已归档）"}
                    </span>
                    <span className="tabular-nums">{logs.length} 条事件</span>
                  </div>
                  <div
                    ref={logBoxRef}
                    className="h-44 overflow-y-auto thin-scroll p-3 font-mono text-xs leading-relaxed space-y-1"
                  >
                    {logs.length === 0 ? (
                      <p className="text-slate-500">等待任务事件推送…</p>
                    ) : (
                      logs.map((line, index) => (
                        <div key={`${line.id}-${index}`} className="flex items-start gap-2">
                          <span className="text-slate-500 shrink-0 tabular-nums">{line.time}</span>
                          <span
                            className={`shrink-0 rounded px-1.5 text-[10px] uppercase ${
                              line.kind === "done"
                                ? "bg-emerald-500/20 text-emerald-300"
                                : line.kind === "error"
                                  ? "bg-rose-500/20 text-rose-300"
                                  : "bg-slate-700 text-slate-300"
                            }`}
                          >
                            {line.stage}
                          </span>
                          <span className="text-slate-100 break-words">{line.message}</span>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              </>
            ) : (
              <div className="flex h-full items-center justify-center py-8">
                <EmptyState
                  icon={<TerminalIcon size={20} />}
                  title="选择左侧任务查看实时进度"
                  description="SSE 事件流仅输出脱敏进度与阶段摘要，绝不包含密钥、GPS 坐标或秒级健康数据。"
                />
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Band 4: Replay Studio + Daily Sync Policy */}
      <div
        className={`grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-5 ${
          mobileSection === "policy" ? "grid" : "hidden lg:grid"
        }`}
      >
        {/* Replay Studio */}
        <section className="surface-card p-5 space-y-4">
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-100 text-ink">
                <ShieldIcon size={18} />
              </span>
              <div>
                <h2 className="text-base font-bold text-ink">串行重新评分中心</h2>
                <p className="text-xs text-ink-subtle">
                  版本隔离与因果锁 · 整轮完成前旧版曲线始终可读
                </p>
              </div>
            </div>
            <StatusPill tone="neutral">{activeProviderLabel}</StatusPill>
          </div>

          <div className="rounded-xl border border-slate-200/80 bg-slate-50 px-3.5 py-2.5 text-xs text-ink-muted leading-relaxed">
            全量与区间重评始终严格<strong className="text-ink">串行逐条推进</strong>（等上一条产出结果后再处理下一条，避免并发污染长期因果曲线）；启动后自动冻结当前模式（<strong className="text-ink">{activeProviderLabel}</strong>）、档案与活动顺序，AI 重试耗尽后按本地分数继续。日常增量同步与单条重评则优先由本地算法即时出分，再异步进行 AI 评价与修正。
          </div>

          {/* Granularity radio cards */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <button
              type="button"
              onClick={() => setGranularity("per_item")}
              className={`rounded-xl border p-3 text-left transition ${
                granularity === "per_item"
                  ? "border-coral bg-coral-soft/50"
                  : "border-slate-200 hover:border-slate-300 bg-white"
              }`}
            >
              <p className="text-xs font-bold text-ink">逐条精细串行（默认）</p>
              <p className="mt-1 text-[11px] text-ink-muted">
                每条跑步独立调用 AI，产出完整私教长评与逐条滚动总分。
              </p>
            </button>
            <button
              type="button"
              disabled={!canBatch}
              onClick={() => setGranularity("window_batch")}
              className={`rounded-xl border p-3 text-left transition ${
                granularity === "window_batch"
                  ? "border-coral bg-coral-soft/50"
                  : "border-slate-200 hover:border-slate-300 bg-white"
              }`}
            >
              <p className="text-xs font-bold text-ink">窗口批量串行（高速）</p>
              <p className="mt-1 text-[11px] text-ink-muted">
                纯本地或只写评语时可按 5–10 条分批。AI 修正数值时逐条计算下一次基线。
              </p>
            </button>
          </div>

          {granularity === "window_batch" && (
            <div className="flex items-center justify-between gap-3 rounded-xl bg-slate-50 px-3.5 py-2.5">
              <label htmlFor="window-size" className="text-xs font-semibold text-ink">
                每批窗口条数（5–10 条）
              </label>
              <div className="flex items-center gap-1.5">
                {[5, 6, 8, 10].map((size) => (
                  <button
                    key={size}
                    id={size === 5 ? "window-size" : undefined}
                    type="button"
                    onClick={() => setWindowSize(size)}
                    className={`rounded-lg px-2.5 py-1 text-xs font-mono font-semibold transition ${
                      windowSize === size
                        ? "bg-ink text-white"
                        : "bg-white border border-slate-200 text-ink-muted hover:text-ink"
                    }`}
                  >
                    {size} 条
                  </button>
                ))}
              </div>
            </div>
          )}

          <ToggleSwitch
            checked={recalibrateFit}
            onChange={setRecalibrateFit}
            label="同时重跑 FIT 6 步自动校准"
            description="若刚调整过心率区间、最大心率或升级校准规则，建议勾选"
          />

          <div className="pt-2 border-t border-slate-100 space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-primary"
                onClick={() =>
                  setConfirmState({
                    title: "启动全量串行重新评分？",
                    description: `将使用当前生效引擎（${activeProviderLabel}）按时间从最早到最新顺序重评全部有效跑步记录，模式为「${
                      granularity === "per_item" ? "逐条精细串行" : `窗口批量（${windowSize} 条/批）`
                    }」。全部完成后自动切换生效。`,
                    confirmLabel: "确认开始全量重评",
                    onConfirm: () => {
                      setConfirmState(null);
                      void queueTask(
                        "/replays/full",
                        {
                          granularity,
                          window_size: windowSize,
                          recalibrate_fit: recalibrateFit,
                        },
                        "全量串行重评任务已加入队列"
                      );
                    },
                  })
                }
              >
                全量串行重评
              </button>
              <button
                type="button"
                className="btn-secondary"
                onClick={() =>
                  queueTask("/replays/retry-pending", undefined, "待评分和缺失评语的补偿任务已提交")
                }
              >
                补待评分活动与缺失评语
              </button>
            </div>

            <div className="flex flex-wrap items-end gap-2.5 pt-1">
              <div className="flex-1 min-w-[160px]">
                <label htmlFor="replay-start-date" className="field-label">
                  按起始日期向后串行重评
                </label>
                <input
                  id="replay-start-date"
                  type="date"
                  className="field-input"
                  value={replayStartDate}
                  onChange={(e) => setReplayStartDate(e.target.value)}
                />
              </div>
              <button
                type="button"
                className="btn-secondary"
                disabled={!replayStartDate}
                onClick={() =>
                  queueTask(
                    "/replays/range",
                    {
                      start_date: replayStartDate,
                      granularity,
                      window_size: windowSize,
                      recalibrate_fit: recalibrateFit,
                    },
                    `已提交从 ${replayStartDate} 起的区间串行重评`
                  )
                }
              >
                从该日期向后重评
              </button>
            </div>
          </div>
        </section>

        {/* Daily Sync Policy Scheduler */}
        {settings.data ? (
          <ScheduleCard initial={settings.data.sync} command={command} />
        ) : (
          <section className="surface-card p-5 flex items-center justify-center text-sm text-ink-subtle">
            正在读取日常同步策略…
          </section>
        )}
      </div>

      {/* Band 5: Feishu Notification Outbox */}
      <section
        className={`surface-card overflow-hidden ${
          mobileSection === "policy" ? "block" : "hidden lg:block"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-slate-100 text-ink">
              <BellIcon size={16} />
            </span>
            <div>
              <h2 className="text-sm font-bold text-ink">飞书通知发件箱（Outbox）</h2>
              <p className="text-xs text-ink-subtle">
                算分与推卡解耦 · Webhook 超时标为「超时待确认」防止盲目重发刷屏
              </p>
            </div>
          </div>
          <span className="text-xs text-ink-subtle font-mono tabular-nums">
            最近 {outbox.data?.length ?? 0} 条
          </span>
        </div>

        <div className="p-4">
          {!outbox.data?.length ? (
            <EmptyState
              icon={<BellIcon size={18} />}
              title="暂无飞书投递记录"
              description="在系统设置配置飞书渠道后，测试卡、单次战报与基线汇总的投递状态将实时显示在此。"
            />
          ) : (
            <>
              {/* Mobile Outbox Cards (< md) */}
              <div className="md:hidden space-y-2.5">
                {outbox.data.map((row) => (
                  <div
                    key={row.id}
                    className="rounded-xl border border-slate-200/80 bg-slate-50/60 p-3.5 space-y-2 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold text-ink">
                        {CARD_TYPE_LABELS[row.card_type] ?? row.card_type}
                      </span>
                      <StatusPill tone={statusTone(row.status)} dot>
                        {STATES[row.status] ?? row.status}
                      </StatusPill>
                    </div>
                    <div className="flex items-center justify-between font-mono text-[11px] text-ink-subtle tabular-nums">
                      <span>{formatDateTime(row.created_at) || formatTimeOnly(row.sent_at)}</span>
                      <span>重试 {row.attempt_count ?? 0} 次</span>
                    </div>
                    {(row.last_error || row.sent_at) && (
                      <p className="text-[11px] text-ink-muted leading-relaxed break-words">
                        {row.last_error || `送达于 ${formatDateTime(row.sent_at)}`}
                      </p>
                    )}
                    {["failed", "uncertain"].includes(row.status) && (
                      <button
                        type="button"
                        className="btn-secondary w-full py-2 text-xs"
                        onClick={() => {
                          if (row.status === "uncertain") {
                            setConfirmState({
                              title: "确认手动补发该条飞书通知？",
                              description:
                                "上次 Webhook 请求发生超时，飞书可能已经收到该卡片。请先在飞书群内确认未收到，再点击补发以避免重复刷屏。",
                              confirmLabel: "确认未收到并补发",
                              danger: true,
                              onConfirm: () => {
                                setConfirmState(null);
                                void command("已加入补发队列", () =>
                                  api(`/notifications/${row.id}/resend`, "POST", {
                                    confirmed: true,
                                  })
                                );
                              },
                            });
                          } else {
                            void command("已加入补发队列", () =>
                              api(`/notifications/${row.id}/resend`, "POST", {
                                confirmed: true,
                              })
                            );
                          }
                        }}
                      >
                        手动补发通知
                      </button>
                    )}
                  </div>
                ))}
              </div>

              {/* Desktop Outbox Table (>= md) */}
              <div className="hidden md:block overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-100 text-ink-subtle">
                    <th className="py-2 pr-4 font-semibold">卡片类型</th>
                    <th className="py-2 pr-4 font-semibold">投递状态</th>
                    <th className="py-2 pr-4 font-semibold">重试次数</th>
                    <th className="py-2 pr-4 font-semibold">创建时间</th>
                    <th className="py-2 pr-4 font-semibold">说明 / 错误详情</th>
                    <th className="py-2 text-right font-semibold">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {outbox.data.map((row) => (
                    <tr key={row.id} className="hover:bg-slate-50/70">
                      <td className="py-2.5 pr-4 font-semibold text-ink whitespace-nowrap">
                        {CARD_TYPE_LABELS[row.card_type] ?? row.card_type}
                      </td>
                      <td className="py-2.5 pr-4 whitespace-nowrap">
                        <StatusPill tone={statusTone(row.status)} dot>
                          {STATES[row.status] ?? row.status}
                        </StatusPill>
                      </td>
                      <td className="py-2.5 pr-4 font-mono text-ink-muted tabular-nums">
                        {row.attempt_count ?? 0}
                      </td>
                      <td className="py-2.5 pr-4 font-mono text-ink-subtle whitespace-nowrap tabular-nums">
                        {formatDateTime(row.created_at) || formatTimeOnly(row.sent_at)}
                      </td>
                      <td className="py-2.5 pr-4 text-ink-muted max-w-xs truncate">
                        {row.last_error || (row.sent_at ? `送达于 ${formatDateTime(row.sent_at)}` : "—")}
                      </td>
                      <td className="py-2.5 text-right whitespace-nowrap">
                        {["failed", "uncertain"].includes(row.status) ? (
                          <button
                            type="button"
                            className="btn-secondary py-1 px-2.5 text-xs"
                            onClick={() => {
                              if (row.status === "uncertain") {
                                setConfirmState({
                                  title: "确认手动补发该条飞书通知？",
                                  description:
                                    "上次 Webhook 请求发生超时，飞书可能已经收到该卡片。请先在飞书群内确认未收到，再点击补发以避免重复刷屏。",
                                  confirmLabel: "确认未收到并补发",
                                  danger: true,
                                  onConfirm: () => {
                                    setConfirmState(null);
                                    void command("已加入补发队列", () =>
                                      api(`/notifications/${row.id}/resend`, "POST", {
                                        confirmed: true,
                                      })
                                    );
                                  },
                                });
                              } else {
                                void command("已加入补发队列", () =>
                                  api(`/notifications/${row.id}/resend`, "POST", {
                                    confirmed: true,
                                  })
                                );
                              }
                            }}
                          >
                            补发
                          </button>
                        ) : (
                          <span className="text-ink-subtle">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            </>
          )}
        </div>
      </section>

      <ConfirmModal
        open={Boolean(confirmState)}
        title={confirmState?.title ?? ""}
        description={confirmState?.description ?? ""}
        confirmLabel={confirmState?.confirmLabel}
        danger={confirmState?.danger}
        onConfirm={() => confirmState?.onConfirm()}
        onCancel={() => setConfirmState(null)}
      />
    </div>
  );
}

function ScheduleCard({
  initial,
  command,
}: {
  initial: Settings["sync"];
  command: Command;
}) {
  const [sync, setSync] = useState(initial);
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (!dirty) setSync(initial);
  }, [initial, dirty]);

  const patch = <K extends keyof Settings["sync"]>(key: K, val: Settings["sync"][K]) => {
    setSync((prev) => ({ ...prev, [key]: val }));
    setDirty(true);
  };

  return (
    <section className="surface-card p-5 flex flex-col justify-between space-y-4">
      <div className="space-y-4">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-100 text-ink">
              <ClockIcon size={18} />
            </span>
            <div>
              <h2 className="text-base font-bold text-ink">日常定时同步策略</h2>
              <p className="text-xs text-ink-subtle">
                内置 APScheduler 调度器，保存即实时生效，无需配置 crontab
              </p>
            </div>
          </div>
          {dirty ? (
            <StatusPill tone="warning">未保存</StatusPill>
          ) : (
            <StatusPill tone={sync.enabled ? "success" : "neutral"} dot>
              {sync.enabled ? `每 ${sync.interval_minutes} 分钟` : "未开启定时"}
            </StatusPill>
          )}
        </div>

        <ToggleSwitch
          checked={sync.enabled}
          onChange={(v) => patch("enabled", v)}
          label="启用定时自动增量同步"
          description="定时同步和飞书「同步」只导入触发前 24 小时内的新跑步，已入库的活动直接跳过。"
        />

        {/* Frequency quick presets */}
        <div>
          <span className="field-label">轮询间隔（分钟）</span>
          <div className="flex flex-wrap items-center gap-2">
            {[15, 30, 60, 120].map((mins) => (
              <button
                key={mins}
                type="button"
                onClick={() => patch("interval_minutes", mins)}
                className={`rounded-lg px-3 py-1.5 text-xs font-mono font-semibold transition ${
                  sync.interval_minutes === mins
                    ? "bg-ink text-white"
                    : "border border-slate-200 bg-white text-ink-muted hover:text-ink"
                }`}
              >
                {mins}m
              </button>
            ))}
            <input
              aria-label="自定义间隔分钟"
              type="number"
              min={15}
              max={1440}
              className="field-input w-24 font-mono tabular-nums"
              value={sync.interval_minutes}
              onChange={(e) => patch("interval_minutes", Number(e.target.value))}
            />
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          <div>
            <label htmlFor="sync-lookback" className="field-label">
              网页手动增量回看（天）
            </label>
            <input
              id="sync-lookback"
              type="number"
              min={1}
              max={90}
              className="field-input font-mono tabular-nums"
              value={sync.lookback_days}
              onChange={(e) => patch("lookback_days", Number(e.target.value))}
            />
          </div>
          <div>
            <label htmlFor="sync-quiet-start" className="field-label">
              夜间静默开始
            </label>
            <input
              id="sync-quiet-start"
              type="time"
              className="field-input font-mono"
              value={sync.quiet_start}
              onChange={(e) => patch("quiet_start", e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="sync-quiet-end" className="field-label">
              夜间静默结束
            </label>
            <input
              id="sync-quiet-end"
              type="time"
              className="field-input font-mono"
              value={sync.quiet_end}
              onChange={(e) => patch("quiet_end", e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="sync-min-dist" className="field-label">
              最短有效距离（米）
            </label>
            <input
              id="sync-min-dist"
              type="number"
              min={0}
              className="field-input font-mono tabular-nums"
              value={sync.min_distance_m}
              onChange={(e) => patch("min_distance_m", Number(e.target.value))}
            />
          </div>
          <div>
            <label htmlFor="sync-min-dur" className="field-label">
              最短有效时长（秒）
            </label>
            <input
              id="sync-min-dur"
              type="number"
              min={0}
              className="field-input font-mono tabular-nums"
              value={sync.min_duration_s}
              onChange={(e) => patch("min_duration_s", Number(e.target.value))}
            />
          </div>
          <div>
            <label htmlFor="sync-tz" className="field-label">
              本地时区
            </label>
            <input
              id="sync-tz"
              className="field-input font-mono text-xs"
              value={sync.timezone}
              onChange={(e) => patch("timezone", e.target.value)}
            />
          </div>
        </div>

        <ToggleSwitch
          checked={sync.notify_changed}
          onChange={(v) => patch("notify_changed", v)}
          label="手动同步发现摘要变更后补推飞书通知"
          description="手动检查佳明历史活动时，距离或类型变化并重新完成评分后发送战报。"
        />
      </div>

      <div className="pt-2 border-t border-slate-100 flex items-center justify-between gap-2">
        <span className="text-xs text-ink-subtle">
          低于最短距离或时长的记录将自动归档为短记录
        </span>
        <button
          type="button"
          className="btn-primary shrink-0"
          onClick={async () => {
            const ok = await command("同步策略已保存并实时生效", () =>
              api("/settings/sync", "PUT", sync)
            );
            if (ok) setDirty(false);
          }}
        >
          <CheckCircleIcon size={15} />
          保存策略
        </button>
      </div>
    </section>
  );
}
