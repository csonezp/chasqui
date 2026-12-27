import { useState } from "react";
import {
  type Boot,
  CONFIDENCE_LABELS,
  type DashboardOverview,
  formatDateTime,
  formatDelta,
  formatDuration,
  formatPace,
  PROVIDER_META,
  type ProviderProbe,
  ROAD_DIM_KEYS,
  ROAD_DIM_LABELS,
  STATES,
  SUBTYPE_LABELS,
  TRAIL_DIM_KEYS,
  TRAIL_DIM_LABELS,
  useData,
} from "../api";
import {
  AbilityEvolutionChart,
  AbilityRadarChart,
  TrainingLoadChart,
  VolumeClimbChart,
} from "../components/Charts";
import {
  ActivityIcon,
  BarChartIcon,
  BellIcon,
  CalendarIcon,
  CheckCircleIcon,
  ChevronRightIcon,
  CpuIcon,
  ExternalLinkIcon,
  FileTextIcon,
  MountainIcon,
  RouteIcon,
  SparklesIcon,
  UploadIcon,
} from "../components/Icons";
import {
  EmptyState,
  ProgressBar,
  StatusPill,
  statusTone,
  subtypeTone,
  type Tone,
} from "../components/UiPrimitives";

const RANGES: { key: "3m" | "6m" | "1y" | "all"; label: string }[] = [
  { key: "3m", label: "近 3 月" },
  { key: "6m", label: "近 6 月" },
  { key: "1y", label: "近 1 年" },
  { key: "all", label: "全部" },
];

function loadTone(status: string): Tone {
  switch (status) {
    case "fresh":
      return "success";
    case "optimal":
      return "road";
    case "fatigued":
      return "warning";
    case "overreaching":
      return "danger";
    default:
      return "neutral";
  }
}

export default function Dashboard({
  boot,
  probes,
  feishuConfigured,
  onNavigateHash,
  onNavigateSettings,
}: {
  boot?: Boot;
  probes?: ProviderProbe[];
  feishuConfigured: boolean;
  onNavigateHash: (hash: string) => void;
  onNavigateSettings: (tab?: string) => void;
}) {
  const [range, setRange] = useState<"3m" | "6m" | "1y" | "all">("6m");
  const [compareRunId, setCompareRunId] = useState("");
  const [showRadar30d, setShowRadar30d] = useState(true);
  const [volumeGranularity, setVolumeGranularity] = useState<"weekly" | "monthly">("weekly");

  const queryPath = compareRunId
    ? `/dashboard?range=${range}&compare_run_id=${encodeURIComponent(compareRunId)}`
    : `/dashboard?range=${range}`;
  const dashboard = useData<DashboardOverview>(queryPath, 8000);

  const data = dashboard.data;
  const activeProbe = probes?.find((p) => p.provider === boot?.provider);
  const hasActivities = (data?.activity_count ?? boot?.activity_count ?? 0) > 0;

  // Cold-start experience: clean 3-step onboarding with zero fake charts or zeroed metrics
  if (dashboard.isLoading && !data) {
    return (
      <section className="surface-card p-10 text-center text-sm text-ink-subtle">
        正在聚合本地训练能力与负荷曲线…
      </section>
    );
  }

  if (!hasActivities) {
    const steps = [
      {
        num: "01",
        title: "选择评分引擎（支持离线算法）",
        desc: activeProbe?.tested
          ? `${PROVIDER_META[boot!.provider].label} 已通过样例校验，随时可用`
          : boot?.provider === "local_algo"
            ? "已选中零成本本地专业算法引擎，无需 API Key 即可开跑"
            : "支持本地专业算法（离线零成本）、本地 CLI 或标准 LLM API",
        done: Boolean(activeProbe?.tested || boot?.provider === "local_algo"),
        actionLabel: "配置评分引擎",
        icon: <CpuIcon size={18} />,
        onClick: () => onNavigateSettings("AI"),
      },
      {
        num: "02",
        title: "配置飞书推送（可选）",
        desc: feishuConfigured
          ? "已配置飞书推送渠道，支持战报卡、周报与状态速查"
          : "配置群机器人 Webhook 或自建应用长连接私聊指令",
        done: feishuConfigured,
        actionLabel: "配置飞书",
        icon: <BellIcon size={18} />,
        onClick: () => onNavigateSettings("飞书"),
      },
      {
        num: "03",
        title: "导入你的首份跑步记录",
        desc: "拖拽佳明官方导出 ZIP（零频控推荐）或授权 Personal API Key",
        done: false,
        actionLabel: "前往同步中心导入",
        icon: <UploadIcon size={18} />,
        onClick: () => onNavigateHash("#/sync"),
      },
    ];

    return (
      <div className="space-y-5">
        <section className="surface-card overflow-hidden">
          <div className="relative border-b border-slate-100 bg-gradient-to-br from-[#16202A] via-[#1F2D3A] to-[#283948] px-6 py-7 text-white">
            <div className="max-w-2xl space-y-2.5">
              <span className="inline-flex items-center gap-1.5 rounded-full bg-white/10 px-3 py-1 font-mono text-[11px] font-semibold tracking-wider text-coral-border">
                <SparklesIcon size={13} />
                CHASQUI · LOCAL RUNNING ANALYTICS
              </span>
              <h1 className="text-2xl sm:text-3xl font-bold tracking-tight">
                你的私人本地跑步数据与 AI 私教工作台
              </h1>
              <p className="text-sm leading-relaxed text-slate-300">
                所有原始 FIT 文件、GPS 坐标与生理记录均 100% 留存本机。完成下面 3 步，即可自动生成路跑/越野双轨能力雷达、秒级 FIT 复盘、GPS 离线染色轨迹与周期训练复盘报告。
              </p>
              <div className="pt-2 flex flex-wrap items-center gap-2.5">
                <button
                  type="button"
                  className="btn-coral"
                  onClick={() => onNavigateHash("#/sync")}
                >
                  <UploadIcon size={15} />
                  立即导入佳明 ZIP 或同步数据
                </button>
                <button
                  type="button"
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/20 bg-white/10 px-4 py-2 text-sm font-medium text-white transition hover:bg-white/15"
                  onClick={() => onNavigateSettings("AI")}
                >
                  <CpuIcon size={15} />
                  查看评分引擎设置
                </button>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 divide-y md:divide-y-0 md:divide-x divide-slate-100">
            {steps.map((step) => (
              <button
                key={step.num}
                type="button"
                onClick={step.onClick}
                className="group flex flex-col justify-between p-5 text-left transition hover:bg-slate-50/90"
              >
                <div>
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-2 font-mono text-xs font-semibold text-ink-subtle">
                      <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-slate-100 text-ink group-hover:bg-white group-hover:shadow-card transition">
                        {step.icon}
                      </span>
                      STEP {step.num}
                    </span>
                    {step.done ? (
                      <StatusPill tone="success">
                        <CheckCircleIcon size={12} />
                        已就绪
                      </StatusPill>
                    ) : (
                      <StatusPill tone="neutral">待完成</StatusPill>
                    )}
                  </div>
                  <p className="mt-3.5 text-sm font-bold text-ink">{step.title}</p>
                  <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">{step.desc}</p>
                </div>
                <span className="mt-4 inline-flex items-center gap-1 text-xs font-semibold text-coral group-hover:translate-x-0.5 transition-transform">
                  {step.actionLabel}
                  <ChevronRightIcon size={14} />
                </span>
              </button>
            ))}
          </div>
        </section>
      </div>
    );
  }

  const latest = data?.latest ?? boot?.latest ?? null;
  const currentLoad = data?.current_load ?? null;
  const volumeBuckets =
    volumeGranularity === "weekly" ? data?.weekly_volume ?? [] : data?.monthly_volume ?? [];
  const totalRangeKm = volumeBuckets.reduce((s, b) => s + b.distance_km, 0);
  const totalRangeClimb = volumeBuckets.reduce((s, b) => s + b.elevation_gain_m, 0);

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Row 1: Editorial Hero Band — Road Ability + Trail Ability + Training Load */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-3.5 sm:gap-4">
        {/* Road Ability Hero */}
        <article className="surface-card lg:col-span-5 p-4 sm:p-5 flex flex-col justify-between relative overflow-hidden">
          <div>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-road-soft text-road">
                  <RouteIcon size={18} />
                </span>
                <div>
                  <p className="text-[11px] font-mono uppercase tracking-wider text-road font-semibold">
                    ROAD ABILITY
                  </p>
                  <h2 className="text-sm font-bold text-ink">路跑综合能力分</h2>
                </div>
              </div>
              <div className="text-right">
                <div className="flex items-baseline justify-end gap-2">
                  <span className="text-4xl font-bold tracking-tight text-ink tabular-nums">
                    {latest ? latest.road_ability_score.toFixed(1) : "—"}
                  </span>
                  {data?.road_30d_delta != null ? (
                    <StatusPill
                      tone={
                        data.road_30d_delta > 0
                          ? "success"
                          : data.road_30d_delta < 0
                            ? "danger"
                            : "neutral"
                      }
                    >
                      30天 {formatDelta(data.road_30d_delta)}
                    </StatusPill>
                  ) : latest?.road_delta != null ? (
                    <StatusPill
                      tone={
                        latest.road_delta > 0
                          ? "success"
                          : latest.road_delta < 0
                            ? "danger"
                            : "neutral"
                      }
                    >
                      单次 {formatDelta(latest.road_delta)}
                    </StatusPill>
                  ) : null}
                </div>
              </div>
            </div>

            {latest?.road_five_dimensions ? (
              <div className="mt-4 grid grid-cols-5 gap-1 sm:gap-1.5">
                {ROAD_DIM_KEYS.map((key) => {
                  const val = latest.road_five_dimensions![key];
                  const shortName =
                    key === "consistency"
                      ? "规律"
                      : ROAD_DIM_LABELS[key]?.slice(0, 2) ?? key;
                  return (
                    <div key={key} className="rounded-xl bg-slate-50 px-1.5 sm:px-2 py-2 border border-slate-100 min-w-0">
                      <span className="block text-[10px] text-ink-subtle truncate">
                        {shortName}
                      </span>
                      <span className="mt-0.5 block font-mono text-xs font-bold text-ink tabular-nums">
                        {val.toFixed(0)}
                      </span>
                      <ProgressBar value={val} tone="road" height={4} className="mt-1.5" />
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="mt-4 text-xs text-ink-subtle">
                当前有 {data?.activity_count ?? 0} 条跑步记录，完成 AI 或本地算法评分后将激活五维能力雷达与成绩预估。
              </p>
            )}
          </div>

          {latest?.estimated_race_times && (
            <div className="mt-4 pt-3 border-t border-slate-100 grid grid-cols-2 sm:grid-cols-4 gap-2 text-center">
              {(
                [
                  ["5K", latest.estimated_race_times["5k"]],
                  ["10K", latest.estimated_race_times["10k"]],
                  ["半马", latest.estimated_race_times.half_marathon],
                  ["全马", latest.estimated_race_times.marathon],
                ] as const
              ).map(([label, val]) => (
                <div key={label} className="rounded-xl bg-slate-50/90 px-2.5 py-2 sm:px-2 sm:py-1.5">
                  <span className="block text-[10px] text-ink-subtle">{label} 完赛预估</span>
                  <span className="mt-0.5 block font-mono text-xs font-bold text-ink tabular-nums whitespace-nowrap">
                    {val}
                  </span>
                </div>
              ))}
            </div>
          )}
        </article>

        {/* Trail Ability Hero */}
        <article className="surface-card lg:col-span-4 p-4 sm:p-5 flex flex-col justify-between">
          <div>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-trail-soft text-trail">
                  <MountainIcon size={18} />
                </span>
                <div>
                  <p className="text-[11px] font-mono uppercase tracking-wider text-trail font-semibold">
                    TRAIL ABILITY
                  </p>
                  <h2 className="text-sm font-bold text-ink">越野跑能力值</h2>
                </div>
              </div>
              <div className="text-right">
                <div className="flex items-baseline justify-end gap-2">
                  <span className="text-4xl font-bold tracking-tight text-ink tabular-nums">
                    {latest ? latest.trail_ability_score.toFixed(1) : "—"}
                  </span>
                  {data?.trail_30d_delta != null && (
                    <StatusPill
                      tone={
                        data.trail_30d_delta > 0
                          ? "success"
                          : data.trail_30d_delta < 0
                            ? "danger"
                            : "neutral"
                      }
                    >
                      30天 {formatDelta(data.trail_30d_delta)}
                    </StatusPill>
                  )}
                </div>
              </div>
            </div>

            {latest?.trail_breakdown ? (
              <div className="mt-4 grid grid-cols-2 gap-2">
                {TRAIL_DIM_KEYS.map((key) => {
                  const val = latest.trail_breakdown![key];
                  return (
                    <div key={key} className="rounded-xl bg-slate-50 px-2.5 py-2 border border-slate-100">
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="text-ink-subtle">{TRAIL_DIM_LABELS[key] ?? key}</span>
                        <span className="font-mono font-bold text-ink tabular-nums">
                          {val.toFixed(1)}
                        </span>
                      </div>
                      <ProgressBar value={val} tone="trail" height={4} className="mt-1.5" />
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="mt-4 text-xs text-ink-subtle">
                以路跑能力分为底座，结合近 90 天爬坡 VAM 与起伏巡航效率动态校准。
              </p>
            )}
          </div>

          <div className="mt-4 pt-3 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs">
            <StatusPill tone={latest?.trail_confidence === "high" ? "trail" : "neutral"}>
              {latest
                ? CONFIDENCE_LABELS[latest.trail_confidence] ?? latest.trail_confidence
                : "待越野校准"}
            </StatusPill>
            <span className="font-mono text-[11px] text-ink-muted tabular-nums">
              近90天越野 {data?.trail_90d_runs ?? 0} 次 · +{Math.round(data?.trail_90d_climb_m ?? 0)} m
            </span>
          </div>
        </article>

        {/* Training Load & Readiness Hero */}
        <article className="surface-card lg:col-span-3 p-4 sm:p-5 flex flex-col justify-between bg-gradient-to-b from-white to-slate-50/60">
          <div>
            <div className="flex items-center justify-between gap-2">
              <div>
                <p className="text-[11px] font-mono uppercase tracking-wider text-coral font-semibold">
                  TRAINING LOAD
                </p>
                <h2 className="text-sm font-bold text-ink">体能与疲劳状态</h2>
              </div>
              <StatusPill tone={loadTone(currentLoad?.status ?? "neutral")} dot>
                {currentLoad?.status_label_zh ?? "积累中"}
              </StatusPill>
            </div>

            {currentLoad ? (
              <div className="mt-3.5 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-2 gap-2 font-mono tabular-nums">
                <div className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5">
                  <span className="block font-sans text-[10px] text-ink-subtle">长期体能 CTL</span>
                  <strong className="mt-0.5 block text-lg sm:text-xl font-bold text-road">
                    {currentLoad.ctl.toFixed(1)}
                  </strong>
                </div>
                <div className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5">
                  <span className="block font-sans text-[10px] text-ink-subtle">短期疲劳 ATL</span>
                  <strong className="mt-0.5 block text-lg sm:text-xl font-bold text-coral">
                    {currentLoad.atl.toFixed(1)}
                  </strong>
                </div>
                <div className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5">
                  <span className="block font-sans text-[10px] text-ink-subtle">竞技状态 TSB</span>
                  <strong
                    className={`mt-0.5 block text-lg sm:text-xl font-bold ${
                      currentLoad.tsb >= 0 ? "text-emerald-600" : "text-amber-600"
                    }`}
                  >
                    {currentLoad.tsb >= 0 ? "+" : ""}
                    {currentLoad.tsb.toFixed(1)}
                  </strong>
                </div>
                <div className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5">
                  <span className="block font-sans text-[10px] text-ink-subtle">急慢负荷比 ACWR</span>
                  <strong className="mt-0.5 block text-lg sm:text-xl font-bold text-ink">
                    {currentLoad.acwr != null ? currentLoad.acwr.toFixed(2) : "—"}
                  </strong>
                </div>
              </div>
            ) : (
              <p className="mt-4 text-xs text-ink-subtle leading-relaxed">
                持续导入跑步记录后，将自动计算 7 天疲劳（ATL）、42 天体能（CTL）与状态指数（TSB）。
              </p>
            )}
          </div>

          <div className="mt-4 pt-3 border-t border-slate-100 flex items-center justify-between text-xs">
            <span className="text-ink-subtle font-mono tabular-nums">
              有效归档 {data?.activity_count ?? 0} 次
            </span>
            <button
              type="button"
              onClick={() => onNavigateHash("#/reports")}
              className="inline-flex items-center gap-1 font-semibold text-coral hover:underline"
            >
              <FileTextIcon size={13} />
              周期复盘
            </button>
          </div>
        </article>
      </section>

      {/* Row 2: Five-Dimension Radar + Evolution Curve */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 sm:gap-5">
        <article className="surface-card lg:col-span-5 p-4 sm:p-5 flex flex-col justify-between">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">五维能力雷达图</h3>
              <p className="text-xs text-ink-subtle">耐力 · 速度 · 有氧效率 · 跑姿 · 规律</p>
            </div>
            {data?.radar_30d_ago ? (
              <button
                type="button"
                onClick={() => setShowRadar30d((v) => !v)}
                className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                  showRadar30d
                    ? "border-road-border bg-road-soft text-road"
                    : "border-slate-200 bg-white text-ink-muted hover:text-ink"
                }`}
              >
                {showRadar30d ? "隐藏 30 天前" : "对比 30 天前"}
              </button>
            ) : (
              <StatusPill tone="neutral">历史不足 30 天 · 暂无对比</StatusPill>
            )}
          </div>

          {latest?.road_five_dimensions ? (
            <AbilityRadarChart
              current={latest.road_five_dimensions}
              previous={data?.radar_30d_ago}
              showPrevious={showRadar30d}
              previousDate={data?.radar_30d_date}
            />
          ) : (
            <EmptyState
              icon={<BarChartIcon size={20} />}
              title="等待首次能力评分"
              description="当前活动处于待评分状态，完成评分后自动绘制五维能力雷达。"
            />
          )}
        </article>

        <article className="surface-card lg:col-span-7 p-4 sm:p-5 flex flex-col justify-between">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">路跑 / 越野能力演进曲线</h3>
              <p className="text-xs text-ink-subtle">
                仅绘制已发布评分版本 · 点击任意节点进入单次秒级详情
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {data && data.published_runs.length > 1 && (
                <select
                  aria-label="叠加历史发布版本曲线"
                  className="max-w-full min-w-0 rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs text-ink focus:border-coral focus:outline-none"
                  value={compareRunId}
                  onChange={(e) => setCompareRunId(e.target.value)}
                >
                  <option value="">不叠加历史版本</option>
                  {data.published_runs.slice(1).map((run) => (
                    <option key={run.scoring_run_id} value={run.scoring_run_id}>
                      对比 {run.ai_provider} · {formatDateTime(run.published_at).slice(5, 16)} ({run.item_count}条)
                    </option>
                  ))}
                </select>
              )}

              <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-xs font-medium">
                {RANGES.map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => setRange(item.key)}
                    className={`rounded-md px-2.5 py-1 transition ${
                      range === item.key
                        ? "bg-white text-ink shadow-card font-semibold"
                        : "text-ink-muted hover:text-ink"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {data && data.evolution.length > 0 ? (
            <AbilityEvolutionChart
              evolution={data.evolution}
              compareEvolution={data.compare_evolution}
              onSelectActivity={(id) => onNavigateHash(`#/activities/${id}`)}
            />
          ) : (
            <EmptyState
              icon={<ActivityIcon size={20} />}
              title="所选时间范围内暂无已评分演进数据"
              description="尝试切换到「全部」时间范围，或在同步中心完成待评分活动评估。"
              action={
                range !== "all" ? (
                  <button
                    type="button"
                    className="btn-secondary text-xs py-1.5"
                    onClick={() => setRange("all")}
                  >
                    切换至「全部」时间范围
                  </button>
                ) : undefined
              }
            />
          )}
        </article>
      </section>

      {/* Row 3: Volume & Climb + Training Load Curve */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 sm:gap-5">
        <article className="surface-card lg:col-span-6 p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">
                {volumeGranularity === "weekly" ? "近 16 周跑量与爬升" : "近 12 月跑量与爬升"}
              </h3>
              <p className="text-xs text-ink-subtle font-mono tabular-nums">
                区间累计 {totalRangeKm.toFixed(1)} km
                {totalRangeClimb > 0 ? ` · 爬升 +${Math.round(totalRangeClimb)} m` : ""}
              </p>
            </div>
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-xs font-medium">
              <button
                type="button"
                onClick={() => setVolumeGranularity("weekly")}
                className={`rounded-md px-2.5 py-1 transition ${
                  volumeGranularity === "weekly"
                    ? "bg-white text-ink shadow-card font-semibold"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                按周
              </button>
              <button
                type="button"
                onClick={() => setVolumeGranularity("monthly")}
                className={`rounded-md px-2.5 py-1 transition ${
                  volumeGranularity === "monthly"
                    ? "bg-white text-ink shadow-card font-semibold"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                按月
              </button>
            </div>
          </div>
          <VolumeClimbChart buckets={volumeBuckets} />
        </article>

        <article className="surface-card lg:col-span-6 p-4 sm:p-5">
          <div className="flex items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">训练负荷走势（CTL / ATL / TSB）</h3>
              <p className="text-xs text-ink-subtle">
                蓝色体能底座 · 珊瑚短期疲劳 · 绿色竞技状态（&gt;0 偏新鲜）
              </p>
            </div>
          </div>
          {data && data.load_curve.length > 0 ? (
            <TrainingLoadChart curve={data.load_curve} />
          ) : (
            <EmptyState
              icon={<BarChartIcon size={20} />}
              title="暂无训练负荷曲线"
              description="导入带有时长/心率或功率数据的跑步记录后自动计算。"
            />
          )}
        </article>
      </section>

      {/* Row 4: Upcoming Race Goals + Recent 8 Runs */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 sm:gap-5 items-start">
        {/* Goals Countdown */}
        <article className="surface-card lg:col-span-4 p-4 sm:p-5 space-y-3.5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <CalendarIcon size={16} className="text-coral" />
              <h3 className="text-sm font-bold text-ink">备赛目标倒计时</h3>
            </div>
            <button
              type="button"
              onClick={() => onNavigateSettings("档案")}
              className="text-xs font-semibold text-coral hover:underline"
            >
              管理目标
            </button>
          </div>

          {!data || data.goals.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/70 px-4 py-6 text-center">
              <p className="text-xs font-medium text-ink">尚未添加备赛赛事</p>
              <p className="mt-1 text-[11px] text-ink-subtle">
                添加下一场半马、全马或越野赛，周期复盘与 AI 私教将结合开赛倒计时给出减量与配速建议。
              </p>
              <button
                type="button"
                className="btn-secondary mt-3 py-1.5 text-xs"
                onClick={() => onNavigateSettings("档案")}
              >
                去个人档案添加
              </button>
            </div>
          ) : (
            <div className="space-y-2.5">
              {data.goals.map((g, idx) => (
                <div
                  key={`${g.name}-${idx}`}
                  className="rounded-xl border border-slate-200/80 bg-slate-50/60 p-3.5 space-y-1.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="text-sm font-bold text-ink">{g.name || "未命名赛事"}</p>
                      <p className="font-mono text-[11px] text-ink-subtle tabular-nums">
                        {g.date} · {g.type === "trail" ? "越野" : "路跑"} · {g.distance_km} km
                        {g.elevation_m > 0 ? ` · +${g.elevation_m} m` : ""}
                      </p>
                    </div>
                    {g.days_to_race != null && (
                      <StatusPill tone={g.days_to_race >= 0 ? "coral" : "neutral"}>
                        {g.days_to_race > 0
                          ? `倒计时 ${g.days_to_race} 天`
                          : g.days_to_race === 0
                            ? "比赛日"
                            : "已完赛"}
                      </StatusPill>
                    )}
                  </div>
                  {g.target && (
                    <p className="text-xs text-ink-muted">
                      目标成绩：<strong className="font-mono text-ink">{g.target}</strong>
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}
        </article>

        {/* Recent 8 Activities Feed */}
        <article className="surface-card lg:col-span-8 overflow-hidden">
          <div className="flex items-center justify-between border-b border-slate-100 px-4 sm:px-5 py-3.5 sm:py-4">
            <div>
              <h3 className="text-sm font-bold text-ink">最近跑步动态</h3>
              <p className="text-xs text-ink-subtle">点击任意记录直达秒级曲线、GPS 轨迹与双轨复盘详情页</p>
            </div>
            <button
              type="button"
              onClick={() => onNavigateHash("#/activities")}
              className="inline-flex items-center gap-1 text-xs font-semibold text-coral hover:underline shrink-0"
            >
              全部记录
              <ChevronRightIcon size={14} />
            </button>
          </div>

          <div className="divide-y divide-slate-100">
            {(data?.recent_activities ?? []).map((item) => {
              const avgPace =
                item.calibrated_distance_m > 0
                  ? (item.moving_duration_s * 1000) / item.calibrated_distance_m
                  : null;
              return (
                <button
                  key={item.activity_id}
                  type="button"
                  onClick={() => onNavigateHash(`#/activities/${item.activity_id}`)}
                  className="group w-full px-4 sm:px-5 py-3.5 text-left transition hover:bg-slate-50/90 active:bg-slate-100/80 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 sm:gap-3"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                      <span className="text-sm font-bold text-ink group-hover:text-coral transition truncate max-w-full">
                        {item.title}
                      </span>
                      <StatusPill tone={subtypeTone(item.run_subtype)}>
                        {SUBTYPE_LABELS[item.run_subtype] ?? item.run_subtype}
                      </StatusPill>
                      {item.run_type_label_zh && (
                        <span className="rounded-md bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium text-ink-muted">
                          {item.run_type_label_zh}
                        </span>
                      )}
                    </div>
                    {item.headline && (
                      <p className="mt-1 text-xs text-ink-muted line-clamp-1">{item.headline}</p>
                    )}
                    <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[11px] text-ink-subtle tabular-nums">
                      <span>{formatDateTime(item.start_time_local)}</span>
                      <span>·</span>
                      <strong className="text-ink">
                        {(item.calibrated_distance_m / 1000).toFixed(2)} km
                      </strong>
                      <span>·</span>
                      <span>{formatDuration(item.moving_duration_s)}</span>
                      <span>·</span>
                      <span>{formatPace(avgPace)}/km</span>
                      {item.elevation_gain_m != null && item.elevation_gain_m > 0 && (
                        <>
                          <span>·</span>
                          <span>+{Math.round(item.elevation_gain_m)} m</span>
                        </>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center justify-between sm:justify-end gap-2 shrink-0">
                    {item.single_ability_score != null ? (
                      <div className="flex items-center gap-1.5 font-mono tabular-nums">
                        <StatusPill tone="road">
                          能力 {item.single_ability_score.toFixed(1)}
                        </StatusPill>
                        <StatusPill tone="success">
                          执行 {item.single_quality_score?.toFixed(1) ?? "—"}
                        </StatusPill>
                      </div>
                    ) : (
                      <StatusPill tone={statusTone(item.status)} dot>
                        {STATES[item.status] ?? item.status}
                      </StatusPill>
                    )}
                    <ChevronRightIcon
                      size={16}
                      className="sm:hidden text-slate-300 group-hover:text-coral transition"
                    />
                    <ExternalLinkIcon
                      size={14}
                      className="hidden sm:block text-slate-300 group-hover:text-coral transition"
                    />
                  </div>
                </button>
              );
            })}
          </div>
        </article>
      </section>
    </div>
  );
}
