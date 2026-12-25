import {
  type Boot,
  CONFIDENCE_LABELS,
  formatDateTime,
  formatDelta,
  PROVIDER_META,
  type ProviderProbe,
  ROAD_DIM_KEYS,
  ROAD_DIM_LABELS,
  TRAIL_DIM_KEYS,
  TRAIL_DIM_LABELS,
  WS_STATUS_LABELS,
} from "../api";
import {
  ActivityIcon,
  BellIcon,
  CheckCircleIcon,
  ChevronRightIcon,
  CpuIcon,
  MountainIcon,
  RouteIcon,
  UploadIcon,
} from "./Icons";
import { ProgressBar, StatusPill, statusTone } from "./UiPrimitives";

export function AbilityOverview({
  boot,
  probes,
  feishuConfigured,
  onNavigate,
  showGuide,
  onDismissGuide,
}: {
  boot?: Boot;
  probes?: ProviderProbe[];
  feishuConfigured?: boolean;
  onNavigate: (page: string, tab?: string) => void;
  showGuide: boolean;
  onDismissGuide: () => void;
}) {
  const latest = boot?.latest;
  const activeProbe = probes?.find((p) => p.provider === boot?.provider);
  const aiReady = Boolean(activeProbe?.tested || activeProbe?.available);
  const hasActivities = (boot?.activity_count ?? 0) > 0;

  // Cold-start 3-step interactive onboarding when no activities yet
  if (!latest && !hasActivities && showGuide) {
    const steps = [
      {
        num: "01",
        title: "配置 AI 评分引擎",
        desc: activeProbe?.tested
          ? `${PROVIDER_META[boot!.provider].label} 已通过真实样例校验`
          : activeProbe?.available
            ? `${PROVIDER_META[boot!.provider].label} 已就绪，建议运行一次样例测试`
            : "选择本地 CLI（agy / traecli / codex）或标准 LLM API",
        done: Boolean(activeProbe?.tested),
        ready: aiReady,
        actionLabel: "配置 AI 引擎",
        icon: <CpuIcon size={17} />,
        onClick: () => onNavigate("系统设置", "AI"),
      },
      {
        num: "02",
        title: "配置飞书推送（可选）",
        desc: feishuConfigured
          ? "已配置飞书推送渠道，支持战报卡与指令触发"
          : "配置群机器人 Webhook 或自建应用长连接私聊指令",
        done: Boolean(feishuConfigured),
        ready: Boolean(feishuConfigured),
        actionLabel: "配置飞书",
        icon: <BellIcon size={17} />,
        onClick: () => onNavigate("系统设置", "飞书"),
      },
      {
        num: "03",
        title: "导入首份跑步历史",
        desc: "上传佳明官方全量 ZIP（推荐零频控）或配置 Personal API Key",
        done: hasActivities,
        ready: boot?.garmin.mode !== "none",
        actionLabel: "前往导入",
        icon: <UploadIcon size={17} />,
        onClick: () => onNavigate("同步中心"),
      },
    ];

    return (
      <section className="surface-card overflow-hidden mb-5">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 bg-gradient-to-r from-coral-soft/70 via-white to-white px-5 py-4">
          <div className="flex items-center gap-3">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-coral text-white shadow-sm">
              <ActivityIcon size={18} />
            </span>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-bold text-ink">欢迎使用 Chasqui · 首次使用引导</h2>
                <StatusPill tone="coral">冷启动准备</StatusPill>
              </div>
              <p className="text-xs text-ink-muted mt-0.5">
                完成以下 3 步即可在本地跑通「数据同步 → FIT 6 步校准 → AI 双轨打分 → 飞书推卡」闭环。
              </p>
            </div>
          </div>
          <button
            type="button"
            className="btn-ghost text-xs"
            onClick={onDismissGuide}
          >
            收起引导
          </button>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 divide-y md:divide-y-0 md:divide-x divide-slate-100">
          {steps.map((step) => (
            <button
              key={step.num}
              type="button"
              onClick={step.onClick}
              className="group flex flex-col justify-between p-4 text-left transition hover:bg-slate-50/90"
            >
              <div>
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-2 text-xs font-mono font-semibold text-ink-subtle">
                    <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-slate-100 text-ink group-hover:bg-white group-hover:shadow-card transition">
                      {step.icon}
                    </span>
                    STEP {step.num}
                  </span>
                  {step.done ? (
                    <StatusPill tone="success">
                      <CheckCircleIcon size={12} />
                      已完成
                    </StatusPill>
                  ) : step.ready ? (
                    <StatusPill tone="info">已配置</StatusPill>
                  ) : (
                    <StatusPill tone="neutral">待配置</StatusPill>
                  )}
                </div>
                <p className="mt-3 text-sm font-semibold text-ink">{step.title}</p>
                <p className="mt-1 text-xs leading-relaxed text-ink-muted">{step.desc}</p>
              </div>
              <span className="mt-3 inline-flex items-center gap-1 text-xs font-semibold text-coral group-hover:translate-x-0.5 transition-transform">
                {step.actionLabel}
                <ChevronRightIcon size={14} />
              </span>
            </button>
          ))}
        </div>
      </section>
    );
  }

  // Dual Ability + Telemetry Summary Strip (compact & information-rich)
  const garminLabel =
    boot?.garmin.mode === "personal_api"
      ? "Personal API Key"
      : boot?.garmin.mode === "password"
        ? "账密会话"
        : "未授权";
  const garminTone =
    !boot || boot.garmin.mode === "none"
      ? "neutral"
      : boot.garmin.invalid || boot.garmin.cooldown_until > Date.now() / 1000
        ? "danger"
        : "success";

  return (
    <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 mb-5">
      {/* Road Ability Card */}
      <article className="surface-card lg:col-span-5 p-4 flex flex-col justify-between">
        <div>
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-road-soft text-road">
                <RouteIcon size={16} />
              </span>
              <div>
                <p className="text-xs font-semibold text-ink-muted">路跑综合能力分</p>
                <p className="text-[11px] text-ink-subtle">Road Ability · 五维加权</p>
              </div>
            </div>
            <div className="text-right">
              <div className="flex items-baseline justify-end gap-1.5">
                <span className="text-3xl font-bold tracking-tight text-ink tabular-nums">
                  {latest ? latest.road_ability_score.toFixed(1) : "—"}
                </span>
                {latest?.road_delta != null && (
                  <StatusPill
                    tone={
                      latest.road_delta > 0
                        ? "success"
                        : latest.road_delta < 0
                          ? "danger"
                          : "neutral"
                    }
                  >
                    {formatDelta(latest.road_delta)}
                  </StatusPill>
                )}
              </div>
            </div>
          </div>

          {latest?.road_five_dimensions ? (
            <div className="mt-3.5 grid grid-cols-5 gap-2">
              {ROAD_DIM_KEYS.map((key) => {
                const val = latest.road_five_dimensions![key];
                return (
                  <div key={key} className="rounded-lg bg-slate-50 px-2 py-1.5">
                    <div className="flex items-baseline justify-between gap-1">
                      <span className="text-[10px] text-ink-subtle truncate">
                        {ROAD_DIM_LABELS[key]?.slice(0, 2) ?? key}
                      </span>
                      <span className="text-xs font-bold text-ink tabular-nums">
                        {val.toFixed(0)}
                      </span>
                    </div>
                    <ProgressBar value={val} tone="road" height={4} className="mt-1" />
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="mt-3 text-xs text-ink-subtle">
              导入并完成首次 AI 评分后，此处将显示路跑五维能力分与预估完赛区间。
            </p>
          )}
        </div>

        {latest?.estimated_race_times && (
          <div className="mt-3 pt-2.5 border-t border-slate-100 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-muted tabular-nums">
            <span className="text-ink-subtle font-medium">预估参考</span>
            <span>5K <strong className="text-ink">{latest.estimated_race_times["5k"]}</strong></span>
            <span>10K <strong className="text-ink">{latest.estimated_race_times["10k"]}</strong></span>
            <span>半马 <strong className="text-ink">{latest.estimated_race_times.half_marathon}</strong></span>
            <span>全马 <strong className="text-ink">{latest.estimated_race_times.marathon}</strong></span>
          </div>
        )}
      </article>

      {/* Trail Ability Card */}
      <article className="surface-card lg:col-span-4 p-4 flex flex-col justify-between">
        <div>
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-trail-soft text-trail">
                <MountainIcon size={16} />
              </span>
              <div>
                <p className="text-xs font-semibold text-ink-muted">越野跑能力值</p>
                <p className="text-[11px] text-ink-subtle">
                  {latest
                    ? CONFIDENCE_LABELS[latest.trail_confidence] ?? latest.trail_confidence
                    : "Trail Ability · 路跑底座 + 专项"}
                </p>
              </div>
            </div>
            <div className="flex items-baseline gap-1.5">
              <span className="text-3xl font-bold tracking-tight text-ink tabular-nums">
                {latest ? latest.trail_ability_score.toFixed(1) : "—"}
              </span>
              {latest?.trail_delta != null && (
                <StatusPill
                  tone={
                    latest.trail_delta > 0
                      ? "success"
                      : latest.trail_delta < 0
                        ? "danger"
                        : "neutral"
                  }
                >
                  {formatDelta(latest.trail_delta)}
                </StatusPill>
              )}
            </div>
          </div>

          {latest?.trail_breakdown ? (
            <div className="mt-3.5 grid grid-cols-2 gap-2">
              {TRAIL_DIM_KEYS.map((key) => {
                const val = latest.trail_breakdown![key];
                return (
                  <div key={key} className="rounded-lg bg-slate-50 px-2.5 py-1.5">
                    <div className="flex items-center justify-between text-[11px]">
                      <span className="text-ink-subtle">{TRAIL_DIM_LABELS[key] ?? key}</span>
                      <span className="font-bold text-ink tabular-nums">{val.toFixed(1)}</span>
                    </div>
                    <ProgressBar value={val} tone="trail" height={4} className="mt-1" />
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="mt-3 text-xs text-ink-subtle">
              越野跑能力值以路跑能力分为底座，结合爬坡 VAM 与起伏 GAP 动态校准。
            </p>
          )}
        </div>
      </article>

      {/* Local Archive & System Telemetry Card */}
      <article className="surface-card lg:col-span-3 p-4 flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <p className="text-xs font-semibold text-ink-muted">本机运行概览</p>
          <span className="font-mono text-[11px] text-ink-subtle">
            v{boot?.health?.version ?? "0.1.0"}
          </span>
        </div>

        <div className="mt-2.5 space-y-2 text-xs">
          <div className="flex items-center justify-between">
            <span className="text-ink-subtle">本地归档记录</span>
            <button
              type="button"
              onClick={() => onNavigate("跑步记录")}
              className="font-bold text-ink hover:text-coral tabular-nums transition"
            >
              {boot?.activity_count ?? 0} 条 ›
            </button>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-ink-subtle">佳明通道</span>
            <StatusPill tone={garminTone} dot>
              {boot?.garmin.invalid ? "授权失效" : garminLabel}
            </StatusPill>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-ink-subtle">飞书长连接</span>
            <StatusPill tone={statusTone(boot?.feishu_ws ?? "disabled")} dot>
              {WS_STATUS_LABELS[boot?.feishu_ws ?? "disabled"] ?? boot?.feishu_ws ?? "—"}
            </StatusPill>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-ink-subtle">最近同步</span>
            <span className="font-mono text-[11px] text-ink-muted tabular-nums">
              {formatDateTime(boot?.last_sync)}
            </span>
          </div>
        </div>
      </article>
    </section>
  );
}
