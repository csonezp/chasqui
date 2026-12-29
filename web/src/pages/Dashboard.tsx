import { useState } from "react";
import {
  type Boot,
  CONFIDENCE_LABELS,
  type CurrentLoad,
  type DashboardOverview,
  type DisciplineProfile,
  formatDateTime,
  formatDelta,
  formatDuration,
  formatPace,
  formatRangeText,
  ITRA_SOURCE_LABELS,
  normalizeTrailBreakdown,
  type Overall,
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
  ServerIcon,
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
import { GoalPredictionBlock } from "../components/GoalPredictionBlock";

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

const ROAD_SHORT_LABELS: Record<string, string> = {
  endurance: "耐力",
  speed: "速度",
  aerobic_efficiency: "有氧",
  running_economy: "跑姿",
  consistency: "规律",
};

const TRAIL_SHORT_LABELS: Record<string, string> = {
  aerobic_base: "底座",
  climbing: "爬坡",
  trail_gap_efficiency: "起伏",
  mountain_endurance: "耐力",
  downhill_control: "下坡",
};

function deltaTone(val: number): Tone {
  return val > 0 ? "success" : val < 0 ? "danger" : "neutral";
}

function scoreTone(score: number): Tone {
  if (score >= 85) return "success";
  if (score >= 70) return "road";
  return "warning";
}

function tsbValueClass(tsb: number): string {
  if (tsb >= 5) return "text-emerald-600";
  if (tsb >= -15) return "text-ink";
  if (tsb >= -25) return "text-amber-600";
  return "text-rose-600";
}

function acwrValueClass(acwr: number | null): string {
  if (acwr == null) return "text-ink";
  if (acwr > 1.5) return "text-rose-600";
  if (acwr > 1.3) return "text-amber-600";
  if (acwr >= 0.8) return "text-emerald-600";
  return "text-ink";
}

function RoadAbilityHero({
  latest,
  delta30d,
  runs90d,
  km90d,
  totalRoadCount,
  activityCount,
  className = "",
}: {
  latest: Overall | null;
  delta30d: number | null;
  runs90d: number;
  km90d: number;
  totalRoadCount: number;
  activityCount: number;
  className?: string;
}) {
  const conf = latest?.road_confidence ?? (runs90d >= 4 ? "high" : runs90d >= 2 ? "medium" : "low");
  return (
    <article
      className={`surface-card bg-gradient-to-b from-road-soft/40 via-white to-white p-4 sm:p-5 flex flex-col relative overflow-hidden ${className}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5 min-w-0">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-road-soft text-road border border-road-border/50">
            <RouteIcon size={18} />
          </span>
          <div className="min-w-0">
            <h2 className="text-[15px] font-bold text-ink leading-tight">路跑综合能力分</h2>
            <p className="mt-0.5 text-[11px] text-ink-subtle">
              {latest ? CONFIDENCE_LABELS[conf] ?? conf : "待评分建立"}
            </p>
          </div>
        </div>
        <div className="text-right ml-auto">
          <div className="flex flex-wrap items-baseline justify-end gap-x-2 gap-y-1">
            <span className="text-3xl sm:text-4xl font-bold tracking-tight text-ink tabular-nums">
              {latest ? latest.road_ability_score.toFixed(1) : "—"}
            </span>
            {delta30d != null ? (
              <StatusPill tone={deltaTone(delta30d)}>30天 {formatDelta(delta30d)}</StatusPill>
            ) : latest?.road_delta != null ? (
              <StatusPill tone={deltaTone(latest.road_delta)}>
                单次 {formatDelta(latest.road_delta)}
              </StatusPill>
            ) : null}
          </div>
        </div>
      </div>

      {latest?.road_five_dimensions ? (
        <div className="mt-4 grid grid-cols-5 gap-1.5">
          {ROAD_DIM_KEYS.map((key) => {
            const val = latest.road_five_dimensions![key];
            return (
              <div
                key={key}
                title={ROAD_DIM_LABELS[key]}
                className="rounded-xl bg-slate-50/90 px-1.5 sm:px-2 py-2 border border-slate-100 min-w-0"
              >
                <span className="block text-[10px] sm:text-[11px] text-ink-subtle truncate">
                  {ROAD_SHORT_LABELS[key] ?? key}
                </span>
                <span className="mt-0.5 block font-mono text-xs sm:text-[13px] font-bold text-ink tabular-nums">
                  {val.toFixed(0)}
                </span>
                <ProgressBar value={val} tone="road" height={4} className="mt-1.5" />
              </div>
            );
          })}
        </div>
      ) : (
        <p className="mt-4 text-xs text-ink-subtle">
          当前有 {activityCount} 条跑步记录，完成评分后将生成路跑五维能力与完赛预估。
        </p>
      )}

      {latest?.estimated_race_times && (
        <div className="mt-3.5 pt-3 border-t border-slate-100 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-2 xl:grid-cols-4 gap-2 text-center">
          {(
            [
              ["5K", latest.estimated_race_times["5k"]],
              ["10K", latest.estimated_race_times["10k"]],
              ["半马", latest.estimated_race_times.half_marathon],
              ["全马", latest.estimated_race_times.marathon],
            ] as const
          ).map(([label, val]) => (
            <div key={label} className="rounded-xl bg-slate-50/90 px-2 py-2 min-w-0">
              <span className="block text-[10px] text-ink-subtle truncate">{label} 完赛预估</span>
              <span className="mt-0.5 block font-mono text-[11px] font-bold text-ink tabular-nums tracking-tight whitespace-nowrap">
                {formatRangeText(val)}
              </span>
            </div>
          ))}
        </div>
      )}

      <div className="mt-auto pt-3">
        <div className="pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="text-[11px] text-ink-subtle">近 90 天路跑</span>
          <span className="font-mono text-[11px] text-ink-muted tabular-nums">
            {runs90d > 0
              ? `${runs90d} 次 · ${km90d.toFixed(1)} km`
              : totalRoadCount > 0
                ? `0 次（历史 ${totalRoadCount} 次）`
                : "0 次"}
          </span>
        </div>
      </div>
    </article>
  );
}

function TrailAbilityHero({
  latest,
  delta30d,
  runs90d,
  climb90d,
  km90d,
  totalTrailCount,
  activityCount,
  className = "",
}: {
  latest: Overall | null;
  delta30d: number | null;
  runs90d: number;
  climb90d: number;
  km90d: number;
  totalTrailCount: number;
  activityCount: number;
  className?: string;
}) {
  const trailDims = normalizeTrailBreakdown(latest?.trail_breakdown);
  const conf = latest?.trail_confidence ?? (runs90d >= 4 ? "high" : runs90d >= 2 ? "medium" : "low");
  return (
    <article
      className={`surface-card bg-gradient-to-b from-trail-soft/45 via-white to-white p-4 sm:p-5 flex flex-col relative overflow-hidden ${className}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5 min-w-0">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-trail-soft text-trail border border-trail-border/50">
            <MountainIcon size={18} />
          </span>
          <div className="min-w-0">
            <h2 className="text-[15px] font-bold text-ink leading-tight">越野综合能力分</h2>
            <p className="mt-0.5 text-[11px] text-ink-subtle">
              {latest ? CONFIDENCE_LABELS[conf] ?? conf : "待评分建立"}
            </p>
          </div>
        </div>
        <div className="text-right ml-auto">
          <div className="flex flex-wrap items-baseline justify-end gap-x-2 gap-y-1">
            <span className="text-3xl sm:text-4xl font-bold tracking-tight text-ink tabular-nums">
              {latest ? latest.trail_ability_score.toFixed(1) : "—"}
            </span>
            {delta30d != null ? (
              <StatusPill tone={deltaTone(delta30d)}>30天 {formatDelta(delta30d)}</StatusPill>
            ) : latest?.trail_delta != null ? (
              <StatusPill tone={deltaTone(latest.trail_delta)}>
                单次 {formatDelta(latest.trail_delta)}
              </StatusPill>
            ) : null}
          </div>
        </div>
      </div>

      {trailDims ? (
        <div className="mt-4 grid grid-cols-5 gap-1.5">
          {TRAIL_DIM_KEYS.map((key) => {
            const val = trailDims[key];
            return (
              <div
                key={key}
                title={TRAIL_DIM_LABELS[key]}
                className="rounded-xl bg-slate-50/90 px-1.5 sm:px-2 py-2 border border-slate-100 min-w-0"
              >
                <span className="block text-[10px] sm:text-[11px] text-ink-subtle truncate">
                  {TRAIL_SHORT_LABELS[key] ?? key}
                </span>
                <span className="mt-0.5 block font-mono text-xs sm:text-[13px] font-bold text-ink tabular-nums">
                  {val.toFixed(0)}
                </span>
                <ProgressBar value={val} tone="trail" height={4} className="mt-1.5" />
              </div>
            );
          })}
        </div>
      ) : (
        <p className="mt-4 text-xs text-ink-subtle">
          当前有 {activityCount} 条跑步记录，完成评分后将生成越野五维能力与 ITRA 完赛预估。
        </p>
      )}

      {latest?.estimated_trail_times && (
        <div className="mt-3.5 pt-3 border-t border-slate-100 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-2 xl:grid-cols-4 gap-2 text-center">
          {(
            [
              ["20K/+1000m", latest.estimated_trail_times["20k"]],
              ["30K/+1500m", latest.estimated_trail_times["30k"]],
              ["50K/+2500m", latest.estimated_trail_times["50k"]],
              ["100K/+5000m", latest.estimated_trail_times["100k"]],
            ] as const
          ).map(([label, val]) => (
            <div key={label} className="rounded-xl bg-slate-50/90 px-2 py-2 min-w-0">
              <span className="block text-[10px] text-ink-subtle truncate">{label}</span>
              <span className="mt-0.5 block font-mono text-[11px] font-bold text-ink tabular-nums tracking-tight whitespace-nowrap">
                {formatRangeText(val)}
              </span>
            </div>
          ))}
        </div>
      )}

      {latest?.itra_index && (
        <div
          className="mt-2.5 rounded-xl border border-trail-border/60 bg-trail-soft/60 px-3 py-2 flex flex-wrap items-center justify-between gap-2"
          title={`${ITRA_SOURCE_LABELS[latest.itra_index.source] ?? latest.itra_index.source} · 模型 ${latest.itra_index.model_score}${latest.itra_index.history_best5_score != null ? ` · 近36月最佳5场 ${latest.itra_index.history_best5_score}` : ""}`}
        >
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 min-w-0">
            <span className="text-[11px] font-semibold text-trail">ITRA 表现分预估</span>
            <strong className="font-mono text-base font-bold text-ink tabular-nums">
              {latest.itra_index.score}
            </strong>
            <span className="font-mono text-[10px] text-ink-muted tabular-nums">
              ({latest.itra_index.range_low}–{latest.itra_index.range_high})
            </span>
            <StatusPill tone="trail">{latest.itra_index.tier_label_zh}</StatusPill>
          </div>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[10px] text-ink-muted tabular-nums">
            {(["20k", "50k", "100k"] as const)
              .filter((k) => latest.itra_index?.category_scores?.[k] != null)
              .map((k) => (
                <span key={k}>
                  {k.toUpperCase()} {latest.itra_index!.category_scores[k]}
                </span>
              ))}
          </div>
        </div>
      )}

      <div className="mt-auto pt-3">
        <div className="pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="text-[11px] text-ink-subtle">近 90 天越野</span>
          <span className="font-mono text-[11px] text-ink-muted tabular-nums">
            {runs90d > 0
              ? `${runs90d} 次 · ${km90d.toFixed(0)} km · +${Math.round(climb90d)} m`
              : totalTrailCount > 0
                ? `0 次（历史 ${totalTrailCount} 次）`
                : "0 次"}
          </span>
        </div>
      </div>
    </article>
  );
}

function TrainingLoadPanel({
  currentLoad,
  activityCount,
  roadCount,
  trailCount,
  profile,
  onNavigateHash,
  layout,
  className = "",
}: {
  currentLoad: CurrentLoad | null;
  activityCount: number;
  roadCount: number;
  trailCount: number;
  profile: DisciplineProfile;
  onNavigateHash: (hash: string) => void;
  layout: "strip" | "card";
  className?: string;
}) {
  if (layout === "strip") {
    return (
      <article
        className={`surface-card px-4 sm:px-5 py-3.5 bg-gradient-to-r from-white via-white to-slate-50/70 flex flex-col lg:flex-row lg:items-center justify-between gap-3.5 ${className}`}
      >
        <div className="flex items-center justify-between lg:justify-start gap-2.5 shrink-0">
          <h2 className="text-sm font-bold text-ink">体能与疲劳状态</h2>
          <StatusPill tone={loadTone(currentLoad?.status ?? "neutral")} dot>
            {currentLoad?.status_label_zh ?? "积累中"}
          </StatusPill>
        </div>

        {currentLoad ? (
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 flex-1 max-w-2xl font-mono tabular-nums">
            <div
              title="42 天长期体能积累（越高代表有氧基础越厚）"
              className="rounded-xl bg-slate-50/90 border border-slate-200/70 px-3 py-2 flex items-baseline justify-between gap-2"
            >
              <span className="font-sans text-[11px] text-ink-subtle">体能 CTL</span>
              <strong className="text-base font-bold text-road">{currentLoad.ctl.toFixed(1)}</strong>
            </div>
            <div
              title="7 天短期训练疲劳（反映近期训练压力）"
              className="rounded-xl bg-slate-50/90 border border-slate-200/70 px-3 py-2 flex items-baseline justify-between gap-2"
            >
              <span className="font-sans text-[11px] text-ink-subtle">疲劳 ATL</span>
              <strong className="text-base font-bold text-coral">{currentLoad.atl.toFixed(1)}</strong>
            </div>
            <div
              title="竞技状态 = 体能 − 疲劳（正值偏新鲜，低于 -20 需防疲劳累积）"
              className="rounded-xl bg-slate-50/90 border border-slate-200/70 px-3 py-2 flex items-baseline justify-between gap-2"
            >
              <span className="font-sans text-[11px] text-ink-subtle">状态 TSB</span>
              <strong className={`text-base font-bold ${tsbValueClass(currentLoad.tsb)}`}>
                {currentLoad.tsb >= 0 ? "+" : ""}
                {currentLoad.tsb.toFixed(1)}
              </strong>
            </div>
            <div
              title="急慢负荷比（0.8–1.3 较安全，大于 1.5 需警惕加量过快）"
              className="rounded-xl bg-slate-50/90 border border-slate-200/70 px-3 py-2 flex items-baseline justify-between gap-2"
            >
              <span className="font-sans text-[11px] text-ink-subtle">负荷比 ACWR</span>
              <strong className={`text-base font-bold ${acwrValueClass(currentLoad.acwr)}`}>
                {currentLoad.acwr != null ? currentLoad.acwr.toFixed(2) : "—"}
              </strong>
            </div>
          </div>
        ) : (
          <p className="text-xs text-ink-subtle flex-1">
            持续导入记录后自动计算 7 天疲劳（ATL）、42 天体能（CTL）与状态指数（TSB）。
          </p>
        )}

        <div className="flex items-center justify-between lg:justify-end gap-3 text-xs shrink-0 pt-2 lg:pt-0 border-t lg:border-t-0 border-slate-100">
          <span className="text-ink-subtle font-mono tabular-nums">
            共 {activityCount} 次 · 路跑 {roadCount} · 越野 {trailCount}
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
    );
  }

  return (
    <article
      className={`surface-card p-4 sm:p-5 flex flex-col justify-between bg-gradient-to-b from-white to-slate-50/60 ${className}`}
    >
      <div>
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-[15px] font-bold text-ink">体能与疲劳状态</h2>
          <StatusPill tone={loadTone(currentLoad?.status ?? "neutral")} dot>
            {currentLoad?.status_label_zh ?? "积累中"}
          </StatusPill>
        </div>

        {currentLoad ? (
          <div className="mt-3.5 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-2 gap-2 font-mono tabular-nums">
            <div
              title="42 天长期体能积累"
              className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5"
            >
              <span className="block font-sans text-[10px] text-ink-subtle">长期体能 CTL</span>
              <strong className="mt-0.5 block text-lg sm:text-xl font-bold text-road">
                {currentLoad.ctl.toFixed(1)}
              </strong>
            </div>
            <div
              title="7 天短期训练疲劳"
              className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5"
            >
              <span className="block font-sans text-[10px] text-ink-subtle">短期疲劳 ATL</span>
              <strong className="mt-0.5 block text-lg sm:text-xl font-bold text-coral">
                {currentLoad.atl.toFixed(1)}
              </strong>
            </div>
            <div
              title="竞技状态 = 体能 − 疲劳"
              className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5"
            >
              <span className="block font-sans text-[10px] text-ink-subtle">竞技状态 TSB</span>
              <strong className={`mt-0.5 block text-lg sm:text-xl font-bold ${tsbValueClass(currentLoad.tsb)}`}>
                {currentLoad.tsb >= 0 ? "+" : ""}
                {currentLoad.tsb.toFixed(1)}
              </strong>
            </div>
            <div
              title="急慢负荷比（0.8–1.3 较安全，大于 1.5 需警惕加量过快）"
              className="rounded-xl bg-white border border-slate-200/80 px-3 py-2.5"
            >
              <span className="block font-sans text-[10px] text-ink-subtle">负荷比 ACWR</span>
              <strong className={`mt-0.5 block text-lg sm:text-xl font-bold ${acwrValueClass(currentLoad.acwr)}`}>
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
          {profile === "trail_only"
            ? `越野归档 ${trailCount} 次`
            : `有效归档 ${activityCount} 次`}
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
  );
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
  const [radarChoice, setRadarChoice] = useState<"auto" | "road" | "trail">("auto");
  const [volumeGranularity, setVolumeGranularity] = useState<"weekly" | "monthly">("weekly");

  const queryPath = compareRunId
    ? `/dashboard?range=${range}&compare_run_id=${encodeURIComponent(compareRunId)}`
    : `/dashboard?range=${range}`;
  const dashboard = useData<DashboardOverview>(queryPath, 5000);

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
    const isPureLocal =
      boot?.collaboration_mode === "local_only" || boot?.provider === "local_algo";
    const steps = [
      {
        num: "01",
        title: "确认评分算法与 AI 私教",
        desc: isPureLocal
          ? "已启用本地运动生理算法，无需额外配置即可开始评估"
          : activeProbe?.tested
            ? `本地算法已就绪，辅助 AI（${PROVIDER_META[boot!.provider].label}）已验证可用`
            : "本地算法开箱即用，可按需接入 AI 补充私教评语与训练建议",
        done: Boolean(isPureLocal || activeProbe?.tested),
        actionLabel: "配置算法与 AI",
        icon: <CpuIcon size={18} />,
        onClick: () => onNavigateSettings("算法"),
      },
      {
        num: "02",
        title: "绑定飞书通知（可选）",
        desc: feishuConfigured
          ? "已绑定飞书推送，跑完自动发送战报卡片与周期复盘"
          : "配置群机器人或私聊应用，跑后直接在飞书看战报与周报",
        done: feishuConfigured,
        actionLabel: "配置飞书",
        icon: <BellIcon size={18} />,
        onClick: () => onNavigateSettings("飞书"),
      },
      {
        num: "03",
        title: "导入你的首份跑步记录",
        desc: "上传佳明官方导出的 .zip 压缩包，或授权佳明账号同步",
        done: false,
        actionLabel: "前往同步中心导入",
        icon: <UploadIcon size={18} />,
        onClick: () => onNavigateHash("#/sync"),
      },
    ];

    return (
      <div className="space-y-5">
        <section className="surface-card overflow-hidden">
          <div className="relative border-b border-slate-100 bg-gradient-to-br from-[#16202A] via-[#1F2D3A] to-[#283948] px-5 sm:px-6 py-6 sm:py-7 text-white">
            <div className="max-w-2xl space-y-2.5">
              <span className="inline-flex items-center gap-1.5 rounded-full bg-white/10 px-3 py-1 text-[11px] font-semibold tracking-wide text-coral-border">
                <SparklesIcon size={13} />
                欢迎使用 Chasqui
              </span>
              <h1 className="text-xl sm:text-3xl font-bold tracking-tight">
                你的私人路跑与越野训练私教
              </h1>
              <p className="text-sm leading-relaxed text-slate-300">
                所有跑步记录、GPS 轨迹与心率数据均保存在你的本机。完成下面 3 步，即可自动生成路跑与越野双轨能力雷达、配速曲线、轨迹回放与周月训练复盘。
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
                  onClick={() => onNavigateSettings("算法")}
                >
                  <CpuIcon size={15} />
                  查看算法与 AI 设置
                </button>
                <button
                  type="button"
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/20 bg-white/10 px-4 py-2 text-sm font-medium text-white transition hover:bg-white/15"
                  onClick={() => onNavigateSettings("系统")}
                >
                  <ServerIcon size={15} />
                  从旧服务器迁移导入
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
                      {step.num}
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
  const profile: DisciplineProfile =
    data?.discipline_profile ?? boot?.discipline_profile ?? "dual";
  const roadCount = data?.road_activity_count ?? boot?.road_activity_count ?? 0;
  const trailCount = data?.trail_activity_count ?? boot?.trail_activity_count ?? 0;
  const totalCount = data?.activity_count ?? boot?.activity_count ?? 0;

  const activeRadar: "road" | "trail" =
    profile === "road_only"
      ? "road"
      : profile === "trail_only"
        ? "trail"
        : radarChoice !== "auto"
          ? radarChoice
          : data?.latest_subtype === "trail_run"
            ? "trail"
            : "road";

  const trailDims = normalizeTrailBreakdown(latest?.trail_breakdown);
  const trailDims30d = normalizeTrailBreakdown(data?.trail_radar_30d_ago);
  const activeRadarCurrent: Record<string, number> | null =
    activeRadar === "trail"
      ? (trailDims as Record<string, number> | null)
      : ((latest?.road_five_dimensions as Record<string, number> | undefined) ?? null);
  const activeRadarPrev: Record<string, number> | null =
    activeRadar === "trail"
      ? (trailDims30d as Record<string, number> | null)
      : ((data?.radar_30d_ago as Record<string, number> | null) ?? null);

  const volumeBuckets =
    volumeGranularity === "weekly" ? data?.weekly_volume ?? [] : data?.monthly_volume ?? [];
  const totalRangeKm = volumeBuckets.reduce((s, b) => s + b.distance_km, 0);
  const totalRangeRoadKm = volumeBuckets.reduce((s, b) => s + (b.road_distance_km ?? 0), 0);
  const totalRangeTrailKm = volumeBuckets.reduce((s, b) => s + (b.trail_distance_km ?? 0), 0);
  const totalRangeClimb = volumeBuckets.reduce((s, b) => s + b.elevation_gain_m, 0);

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Row 1: Adaptive Hero Band — Equal 50/50 Dual, Road-Only, or Trail-Only */}
      {profile === "dual" ? (
        <div className="space-y-3.5 sm:space-y-4">
          <section className="grid grid-cols-1 lg:grid-cols-2 gap-3.5 sm:gap-4">
            <RoadAbilityHero
              latest={latest}
              delta30d={data?.road_30d_delta ?? null}
              runs90d={data?.road_90d_runs ?? 0}
              km90d={data?.road_90d_km ?? 0}
              totalRoadCount={roadCount}
              activityCount={totalCount}
            />
            <TrailAbilityHero
              latest={latest}
              delta30d={data?.trail_30d_delta ?? null}
              runs90d={data?.trail_90d_runs ?? 0}
              climb90d={data?.trail_90d_climb_m ?? 0}
              km90d={data?.trail_90d_km ?? 0}
              totalTrailCount={trailCount}
              activityCount={totalCount}
            />
          </section>
          <TrainingLoadPanel
            currentLoad={currentLoad}
            activityCount={totalCount}
            roadCount={roadCount}
            trailCount={trailCount}
            profile={profile}
            onNavigateHash={onNavigateHash}
            layout="strip"
          />
        </div>
      ) : (
        <div className="space-y-3">
          <section className="grid grid-cols-1 lg:grid-cols-12 gap-3.5 sm:gap-4">
            {profile === "trail_only" ? (
              <TrailAbilityHero
                latest={latest}
                delta30d={data?.trail_30d_delta ?? null}
                runs90d={data?.trail_90d_runs ?? 0}
                climb90d={data?.trail_90d_climb_m ?? 0}
                km90d={data?.trail_90d_km ?? 0}
                totalTrailCount={trailCount}
                activityCount={totalCount}
                className="lg:col-span-8"
              />
            ) : (
              <RoadAbilityHero
                latest={latest}
                delta30d={data?.road_30d_delta ?? null}
                runs90d={data?.road_90d_runs ?? 0}
                km90d={data?.road_90d_km ?? 0}
                totalRoadCount={roadCount}
                activityCount={totalCount}
                className="lg:col-span-8"
              />
            )}
            <TrainingLoadPanel
              currentLoad={currentLoad}
              activityCount={totalCount}
              roadCount={roadCount}
              trailCount={trailCount}
              profile={profile}
              onNavigateHash={onNavigateHash}
              layout="card"
              className="lg:col-span-4"
            />
          </section>

          <div className="rounded-xl border border-dashed border-slate-200/90 bg-white/70 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
            <span className="inline-flex items-start gap-2 min-w-0">
              {profile === "road_only" ? (
                <>
                  <MountainIcon size={14} className="text-trail shrink-0 mt-0.5" />
                  <span>尚未归档越野跑记录 · 导入首条越野记录后自动解锁越野五维能力与 20K–100K 完赛参考</span>
                </>
              ) : (
                <>
                  <RouteIcon size={14} className="text-road shrink-0 mt-0.5" />
                  <span>尚未归档路跑记录 · 导入首条路跑记录后自动解锁路跑五维能力与 5K–全马完赛参考</span>
                </>
              )}
            </span>
            <button
              type="button"
              onClick={() => onNavigateHash("#/sync")}
              className="font-semibold text-coral hover:underline shrink-0"
            >
              前往同步中心
            </button>
          </div>
        </div>
      )}

      {/* Row 2: Five-Dimension Radar + Evolution Curve */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 sm:gap-5">
        <article className="surface-card lg:col-span-5 p-4 sm:p-5 flex flex-col justify-between overflow-hidden min-w-0">
          <div className="flex flex-wrap items-start justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">
                {profile === "road_only"
                  ? "路跑五维能力雷达图"
                  : profile === "trail_only"
                    ? "越野五维能力雷达图"
                    : "五维能力雷达图"}
              </h3>
              <p className="text-xs text-ink-subtle">
                {activeRadar === "trail"
                  ? "有氧底座 · 爬坡 · 起伏巡航 · 山地耐力 · 下坡控速"
                  : "耐力 · 速度 · 有氧效率 · 跑姿 · 规律"}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {profile === "dual" && (
                <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-[11px] font-medium">
                  <button
                    type="button"
                    onClick={() => setRadarChoice("road")}
                    className={`rounded-md px-2 py-1 transition ${
                      activeRadar === "road"
                        ? "bg-white text-road shadow-card font-semibold"
                        : "text-ink-muted hover:text-ink"
                    }`}
                  >
                    路跑五维
                  </button>
                  <button
                    type="button"
                    onClick={() => setRadarChoice("trail")}
                    className={`rounded-md px-2 py-1 transition ${
                      activeRadar === "trail"
                        ? "bg-white text-trail shadow-card font-semibold"
                        : "text-ink-muted hover:text-ink"
                    }`}
                  >
                    越野五维
                  </button>
                </div>
              )}
              {activeRadarPrev ? (
                <button
                  type="button"
                  onClick={() => setShowRadar30d((v) => !v)}
                  className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                    showRadar30d
                      ? activeRadar === "trail"
                        ? "border-trail-border bg-trail-soft text-trail"
                        : "border-road-border bg-road-soft text-road"
                      : "border-slate-200 bg-white text-ink-muted hover:text-ink"
                  }`}
                >
                  {showRadar30d ? "隐藏 30 天前" : "对比 30 天前"}
                </button>
              ) : (
                <StatusPill tone="neutral">不足 30 天</StatusPill>
              )}
            </div>
          </div>

          {activeRadarCurrent ? (
            <AbilityRadarChart
              variant={activeRadar}
              current={activeRadarCurrent}
              previous={activeRadarPrev}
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

        <article className="surface-card lg:col-span-7 p-4 sm:p-5 flex flex-col justify-between overflow-hidden min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">
                {profile === "road_only"
                  ? "路跑能力演进曲线"
                  : profile === "trail_only"
                    ? "越野能力演进曲线"
                    : "路跑 / 越野能力演进曲线"}
              </h3>
              <p className="text-xs text-ink-subtle">
                点击任意节点查看该次跑步详情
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
              disciplineProfile={profile}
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
        <article className="surface-card lg:col-span-6 p-4 sm:p-5 overflow-hidden min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">
                {volumeGranularity === "weekly" ? "近 16 周跑量与爬升" : "近 12 月跑量与爬升"}
              </h3>
              <p className="text-xs text-ink-subtle font-mono tabular-nums">
                区间累计 {totalRangeKm.toFixed(1)} km
                {profile === "dual" && (totalRangeRoadKm > 0 || totalRangeTrailKm > 0)
                  ? `（路跑 ${totalRangeRoadKm.toFixed(0)} · 越野 ${totalRangeTrailKm.toFixed(0)}）`
                  : ""}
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
          <VolumeClimbChart buckets={volumeBuckets} disciplineProfile={profile} />
        </article>

        <article className="surface-card lg:col-span-6 p-4 sm:p-5 overflow-hidden min-w-0">
          <div className="flex items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-sm font-bold text-ink">训练负荷走势（CTL / ATL / TSB）</h3>
              <p className="text-xs text-ink-subtle">
                TSB &gt; 0 表示恢复良好，持续低于 -20 建议适当减量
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
        {/* Goals Countdown + Live Local Prediction */}
        <article className="surface-card lg:col-span-4 p-4 sm:p-5 space-y-3.5">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <CalendarIcon size={16} className="text-coral shrink-0" />
                <h3 className="text-sm font-bold text-ink">备赛目标与实时预估</h3>
              </div>
              <p className="mt-0.5 text-[11px] text-ink-subtle">
                按当前能力与近 6 周跑量/爬升实时测算
              </p>
            </div>
            <button
              type="button"
              onClick={() => onNavigateSettings("档案")}
              className="text-xs font-semibold text-coral hover:underline shrink-0"
            >
              管理目标
            </button>
          </div>

          {!data || data.goals.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/70 px-4 py-6 text-center">
              <p className="text-xs font-medium text-ink">尚未添加备赛赛事</p>
              <p className="mt-1 text-[11px] text-ink-subtle">
                添加下一场半马、全马或越野赛，系统将基于当前能力实时测算完赛预估区间、目标差距与备赛准备度。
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
            <div className="space-y-3">
              {data.goals.map((g, idx) => (
                <div
                  key={`${g.name}-${idx}`}
                  className="rounded-xl border border-slate-200/80 bg-slate-50/60 p-3.5 space-y-2.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <p className="text-[15px] font-bold text-ink break-words">
                          {g.name || "未命名赛事"}
                        </p>
                        <StatusPill tone={g.type === "trail" ? "trail" : "road"} className="text-[11px] px-2 py-0">
                          {g.type === "trail" ? "越野" : "路跑"}
                        </StatusPill>
                        {g.type === "trail" && g.prediction?.itra_category && (
                          <StatusPill tone="neutral" className="text-[11px] px-2 py-0">
                            {g.prediction.itra_category} 组 · {g.prediction.itra_points} 分
                          </StatusPill>
                        )}
                      </div>
                      <p className="mt-0.5 font-mono text-[11px] text-ink-subtle tabular-nums">
                        {g.date} · {g.distance_km} km
                        {g.elevation_m > 0 ? ` · +${g.elevation_m} m` : ""}
                        {g.type === "trail" && g.elevation_m > 0
                          ? `（≈ ${(g.distance_km + g.elevation_m / 100).toFixed(0)} km-eq）`
                          : ""}
                      </p>
                    </div>
                    {g.days_to_race != null && (
                      <StatusPill tone={g.days_to_race >= 0 ? "coral" : "neutral"} className="shrink-0">
                        {g.days_to_race > 0
                          ? `倒计时 ${g.days_to_race} 天`
                          : g.days_to_race === 0
                            ? "比赛日"
                            : "已完赛"}
                      </StatusPill>
                    )}
                  </div>
                  <GoalPredictionBlock
                    prediction={g.prediction}
                    target={g.target}
                    hasAbility={Boolean(data.latest)}
                  />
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
              <p className="text-xs text-ink-subtle">点击记录查看配速曲线、轨迹与复盘</p>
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
                    <div className="flex flex-wrap items-center gap-1.5 font-mono tabular-nums">
                      {(item.status === "ai_evaluating" || item.status === "review_missing") && (
                        <StatusPill
                          tone={statusTone(item.status)}
                          dot
                          pulse={item.status === "ai_evaluating"}
                        >
                          {STATES[item.status] ?? item.status}
                        </StatusPill>
                      )}
                      {item.single_ability_score != null ? (
                        <>
                          <StatusPill tone={item.run_subtype === "trail_run" ? "trail" : "road"}>
                            能力 {item.single_ability_score.toFixed(1)}
                          </StatusPill>
                          <StatusPill
                            tone={
                              item.single_quality_score != null
                                ? scoreTone(item.single_quality_score)
                                : "neutral"
                            }
                          >
                            执行 {item.single_quality_score?.toFixed(1) ?? "—"}
                          </StatusPill>
                        </>
                      ) : item.status !== "ai_evaluating" && item.status !== "review_missing" ? (
                        <StatusPill tone={statusTone(item.status)} dot>
                          {STATES[item.status] ?? item.status}
                        </StatusPill>
                      ) : null}
                    </div>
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
