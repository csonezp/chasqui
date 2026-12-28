import { useEffect, useState } from "react";
import {
  type ActivityDetail,
  api,
  CALIBRATION_STEP_LABELS,
  type Command,
  CONFIDENCE_LABELS,
  type DisciplineProfile,
  formatDateTime,
  formatDelta,
  formatDuration,
  formatPace,
  METRIC_FIELD_LABELS,
  ITRA_METHOD_SHORT_LABELS,
  normalizeTrailBreakdown,
  QUALITY_BREAKDOWN_KEYS,
  QUALITY_BREAKDOWN_LABELS,
  ROAD_DIM_KEYS,
  ROAD_DIM_LABELS,
  SEGMENT_TYPE_LABELS,
  STATES,
  SUBTYPE_HINT_LABELS,
  SUBTYPE_LABELS,
  TRAIL_DIM_KEYS,
  TRAIL_DIM_LABELS,
  useData,
} from "../api";
import {
  AlertCircleIcon,
  CheckCircleIcon,
  CloseIcon,
  ExternalLinkIcon,
  RefreshIcon,
  SendIcon,
  SparklesIcon,
} from "./Icons";
import {
  ConfirmModal,
  ProgressBar,
  StatusPill,
  statusTone,
  subtypeTone,
  type Tone,
  useBodyScrollLock,
} from "./UiPrimitives";
import { navigator, useOverlayHistory } from "../lib/navigation";

const ZONE_META: { label: string; name: string; fill: string; bg: string }[] = [
  { label: "Z1", name: "恢复", fill: "#94A3B8", bg: "bg-slate-100 text-slate-700" },
  { label: "Z2", name: "有氧", fill: "#3B82F6", bg: "bg-blue-50 text-blue-700" },
  { label: "Z3", name: "节奏", fill: "#10B981", bg: "bg-emerald-50 text-emerald-700" },
  { label: "Z4", name: "阈值", fill: "#F59E0B", bg: "bg-amber-50 text-amber-800" },
  { label: "Z5", name: "无氧", fill: "#E85D3F", bg: "bg-coral-soft text-coral" },
];

function gradeTone(grade: string): Tone {
  if (grade === "A") return "success";
  if (grade === "B") return "warning";
  return "danger";
}

function fmtNum(val: number | null | undefined, digits = 1, unit = ""): string {
  if (val == null || !Number.isFinite(val)) return "—";
  const fixed = val.toFixed(digits);
  const clean = /^-0(?:\.0+)?$/.test(fixed) ? fixed.slice(1) : fixed;
  return `${clean}${unit}`;
}

export default function ActivityDetailDrawer({
  id,
  close,
  command,
  onOpenFullPage,
}: {
  id: string;
  close: () => void;
  command: Command;
  onOpenFullPage?: (activityId: string) => void;
}) {
  const { data, isLoading } = useData<ActivityDetail>(`/activities/${id}`, 2500);
  const [drawerTab, setDrawerTab] = useState<"review" | "metrics" | "calibration">("review");
  const [dimView, setDimView] = useState<"auto" | "road" | "trail">("auto");
  const [revision, setRevision] = useState("");
  const [cascade, setCascade] = useState(false);
  const [pendingSubtype, setPendingSubtype] = useState("");
  const [confirmState, setConfirmState] = useState<{
    title: string;
    description: string;
    confirmLabel: string;
    danger?: boolean;
    onConfirm: () => void;
  } | null>(null);

  const overlayId = useOverlayHistory(true, close, "activity-drawer");
  useBodyScrollLock(true);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !confirmState) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [close, confirmState]);

  useEffect(() => {
    if (data?.run_subtype) {
      setPendingSubtype(data.run_subtype);
      setDimView("auto");
    }
  }, [data?.activity_id, data?.run_subtype]);

  const isTrail = data?.run_subtype === "trail_run";
  const discProfile: DisciplineProfile = data?.discipline_profile ?? "dual";

  const version =
    data?.versions.find((v) => v.scoring_run_id === revision) ||
    data?.versions.find((v) => v.is_current) ||
    data?.versions[0];
  const evaluation = version?.evaluation;

  const avgPaceSec =
    data && data.calibrated_distance_m > 0
      ? (data.moving_duration_s * 1000) / data.calibrated_distance_m
      : null;

  const subtypeHint = data?.calibration_log.find(
    (step) => step.step === "subtype" && step.applied
  )?.detail;

  const metrics = data?.metrics;
  const itraEqKm =
    metrics?.itra_eq_km ??
    (data && data.elevation_gain_m != null && data.elevation_gain_m > 0
      ? Number(((data.calibrated_distance_m / 1000) + data.elevation_gain_m / 100).toFixed(1))
      : null);
  const zones = metrics?.hr_zones_s ?? null;
  const totalZoneSec = zones ? zones.reduce((acc, v) => acc + v, 0) : 0;
  const splits = metrics?.splits ?? [];
  const completeSplits = splits.filter((s) => !s.is_partial && s.distance_m >= 980);
  const validPaces = completeSplits
    .map((s) => s.pace_s_km)
    .filter((v) => Number.isFinite(v) && v > 0);
  const fastestPace = validPaces.length > 1 ? Math.min(...validPaces) : null;
  const slowestPace = validPaces.length > 1 ? Math.max(...validPaces) : null;

  return (
    <div
      className="fixed inset-0 z-40 flex items-end md:items-stretch justify-end bg-ink/45 backdrop-blur-[2px]"
      onClick={close}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="跑步详情"
        className="sheet-enter md:drawer-enter relative flex h-[92dvh] md:h-full w-full max-w-2xl flex-col rounded-t-3xl md:rounded-none bg-white shadow-drawer overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Sticky Drawer Header */}
        <div className="shrink-0 border-b border-slate-200 bg-white px-4 sm:px-6 py-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] font-mono uppercase tracking-wider text-ink-subtle">
                  SESSION / 单次复盘
                </span>
                {data && (
                  <>
                    <StatusPill tone={subtypeTone(data.run_subtype)}>
                      {SUBTYPE_LABELS[data.run_subtype] ?? data.run_subtype}
                    </StatusPill>
                    <StatusPill tone={gradeTone(data.data_quality_grade)}>
                      数据质量 {data.data_quality_grade}
                    </StatusPill>
                    {(data.status === "ai_evaluating" || data.status === "ai_failed") && (
                      <StatusPill
                        tone={statusTone(data.status)}
                        dot
                        pulse={data.status === "ai_evaluating"}
                      >
                        {STATES[data.status] ?? data.status}
                      </StatusPill>
                    )}
                  </>
                )}
              </div>
              <h2 className="mt-1.5 text-lg font-bold text-ink truncate">
                {data?.title || (isLoading ? "正在载入跑步详情…" : "未找到记录")}
              </h2>
              {data && (
                <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-muted font-mono tabular-nums">
                  <span>{formatDateTime(data.start_time_local)}</span>
                  <span>·</span>
                  <strong className="text-ink">
                    {(data.calibrated_distance_m / 1000).toFixed(2)} km
                  </strong>
                  <span>·</span>
                  <span>{formatDuration(data.moving_duration_s)}</span>
                  <span>·</span>
                  <span>{formatPace(avgPaceSec)}/km</span>
                  {data.elevation_gain_m != null && data.elevation_gain_m > 0 && (
                    <>
                      <span>·</span>
                      <span>+{Math.round(data.elevation_gain_m)} m</span>
                    </>
                  )}
                </div>
              )}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {onOpenFullPage && (
                <button
                  type="button"
                  onClick={() => {
                    navigator.replaceOverlayWithRoute(
                      overlayId,
                      `#/activities/${encodeURIComponent(id)}`
                    );
                    close();
                  }}
                  className="btn-coral py-1.5 px-3 text-xs"
                >
                  完整秒级详情
                  <ExternalLinkIcon size={13} />
                </button>
              )}
              <button
                type="button"
                aria-label="关闭详情"
                onClick={close}
                className="rounded-xl border border-slate-200 p-2 text-slate-500 transition hover:bg-slate-100 hover:text-ink shrink-0"
              >
                <CloseIcon size={16} />
              </button>
            </div>
          </div>

          {/* Version selector & internal tabs */}
          {data && (
            <div className="mt-3.5 flex flex-wrap items-center justify-between gap-3">
              <div className="inline-flex rounded-xl bg-slate-100 p-1 text-xs font-medium">
                {(
                  [
                    ["review", "评分与复盘"],
                    ["metrics", "客观生理与分段"],
                    ["calibration", `FIT 校准 (${data.calibration_log.filter((s) => s.applied).length}/6)`],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setDrawerTab(key)}
                    className={`rounded-lg px-3 py-1.5 transition ${
                      drawerTab === key
                        ? "bg-white text-ink shadow-card font-semibold"
                        : "text-ink-muted hover:text-ink"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {data.versions.length > 0 && (
                <label className="flex items-center gap-1.5 text-xs text-ink-subtle">
                  <span className="shrink-0">版本</span>
                  <select
                    aria-label="查阅评分版本"
                    className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs text-ink focus:border-coral focus:outline-none"
                    value={version?.scoring_run_id || ""}
                    onChange={(e) => setRevision(e.target.value)}
                  >
                    {data.versions.map((ver) => (
                      <option key={ver.scoring_run_id} value={ver.scoring_run_id}>
                        {ver.is_current ? "当前" : "历史"} · {ver.ai_provider}
                        {ver.ai_model ? ` (${ver.ai_model})` : ""} · {formatDateTime(ver.created_at)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
          )}
        </div>

        {/* Scrollable Drawer Body */}
        <div className="flex-1 overflow-y-auto thin-scroll px-6 py-5 space-y-5 bg-canvas/50">
          {!data ? (
            <div className="py-12 text-center text-sm text-ink-subtle">正在加载活动数据…</div>
          ) : drawerTab === "review" ? (
            evaluation ? (
              <>
                {data.status === "ai_evaluating" && (
                  <div className="rounded-xl border border-blue-200 bg-blue-50/85 px-3.5 py-2.5 flex items-center justify-between gap-2 text-xs text-blue-950">
                    <span className="flex items-center gap-2">
                      <span className="h-2 w-2 rounded-full bg-blue-500 animate-pulse-dot shrink-0" />
                      <span>
                        <strong>AI 评价中</strong> · 当前展示本地算法初版，完成后自动更新分数与评语
                      </span>
                    </span>
                  </div>
                )}
                {data.status === "ai_failed" && (
                  <div className="rounded-xl border border-amber-200 bg-amber-50/85 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-950">
                    <span>AI 异步评价失败，当前保留本地算法完整评分</span>
                    <button
                      type="button"
                      className="btn-coral py-1 px-2.5 text-xs"
                      onClick={() =>
                        command("已提交 AI 异步评价重试任务", () =>
                          api(`/activities/${id}/retry-ai`, "POST")
                        )
                      }
                    >
                      重试 AI 评价
                    </button>
                  </div>
                )}

                {/* Dual Score Hero Cards */}
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <SparklesIcon size={16} className="text-coral" />
                      <span className="text-xs font-bold text-ink">
                        {evaluation.run_type_label_zh || "单次双轨评分"}
                      </span>
                    </div>
                    <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-semibold text-ink tabular-nums">
                      能力 {evaluation.single_scores.ability_score} / 执行{" "}
                      {evaluation.single_scores.quality_score}
                    </span>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div
                      className={`rounded-xl border p-3.5 ${
                        isTrail
                          ? "bg-trail-soft/70 border-trail-border/60"
                          : "bg-road-soft/70 border-road-border/60"
                      }`}
                    >
                      <p
                        className={`text-[11px] font-semibold ${
                          isTrail ? "text-trail" : "text-road"
                        }`}
                      >
                        单次能力表现分
                      </p>
                      <p className="mt-1 text-3xl font-bold text-ink tabular-nums">
                        {evaluation.single_scores.ability_score.toFixed(1)}
                      </p>
                      <p className="mt-1 text-[11px] text-ink-muted">
                        {isTrail ? "沿用越野长期能力总分标尺" : "沿用路跑长期能力总分标尺"}
                      </p>
                    </div>
                    <div className="rounded-xl bg-emerald-50/75 border border-emerald-200/70 p-3.5">
                      <p className="text-[11px] font-semibold text-emerald-700">单次执行质量分</p>
                      <p className="mt-1 text-3xl font-bold text-ink tabular-nums">
                        {evaluation.single_scores.quality_score.toFixed(1)}
                      </p>
                      <p className="mt-1 text-[11px] text-ink-muted">
                        按训练意图独立评定执行科学度
                      </p>
                    </div>
                  </div>

                  {isTrail && evaluation.single_scores.itra_score && (
                    <div className="rounded-xl border border-trail-border/60 bg-trail-soft/50 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                      <div className="flex flex-wrap items-baseline gap-2">
                        <span className="font-semibold text-trail">
                          本场 ITRA 估算
                          {evaluation.single_scores.itra_score.estimate_method &&
                            evaluation.single_scores.itra_score.estimate_method !== "wr_v2" &&
                            `（${ITRA_METHOD_SHORT_LABELS[evaluation.single_scores.itra_score.estimate_method] ?? evaluation.single_scores.itra_score.estimate_method}）`}
                        </span>
                        <strong className="font-mono text-base font-bold text-ink tabular-nums">
                          {evaluation.single_scores.itra_score.realized_score}
                        </strong>
                        {evaluation.single_scores.itra_score.range_low != null &&
                          evaluation.single_scores.itra_score.range_high != null && (
                            <span className="font-mono text-[11px] text-ink-muted tabular-nums">
                              ({evaluation.single_scores.itra_score.range_low}–
                              {evaluation.single_scores.itra_score.range_high})
                            </span>
                          )}
                        {evaluation.single_scores.itra_score.potential_score != null && (
                          <span className="font-mono text-[11px] text-ink-muted tabular-nums">
                            同等全力 ~{evaluation.single_scores.itra_score.potential_score}
                          </span>
                        )}
                      </div>
                      <StatusPill tone="trail">
                        {evaluation.single_scores.itra_score.category} 组 ·{" "}
                        {evaluation.single_scores.itra_score.itra_points} 积分 ·{" "}
                        {evaluation.single_scores.itra_score.km_effort.toFixed(1)} km-eq
                      </StatusPill>
                    </div>
                  )}

                  {/* Quality 5-item breakdown */}
                  <div className="space-y-2 pt-1">
                    <p className="text-xs font-semibold text-ink-muted">执行质量五项拆解</p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-5 gap-y-2">
                      {QUALITY_BREAKDOWN_KEYS.filter(
                        (key) => evaluation.single_scores.quality_breakdown[key] != null
                      ).map((key) => {
                        const val = evaluation.single_scores.quality_breakdown[key];
                        return (
                          <div key={key} className="space-y-1">
                            <div className="flex items-center justify-between text-xs">
                              <span className="text-ink-muted">
                                {QUALITY_BREAKDOWN_LABELS[key] ?? key}
                              </span>
                              <span className="font-mono font-semibold text-ink tabular-nums">
                                {val}
                              </span>
                            </div>
                            <ProgressBar
                              value={val}
                              tone={val >= 85 ? "success" : val >= 70 ? "road" : "warning"}
                              height={6}
                            />
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </div>

                {/* Overall Ability Impact */}
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3">
                  <p className="text-xs font-bold text-ink">本次对长期能力总分的影响</p>
                  <div
                    className={`grid gap-3 ${
                      discProfile === "dual" ? "grid-cols-2" : "grid-cols-1"
                    }`}
                  >
                    {discProfile !== "trail_only" && (
                      <div className="rounded-xl bg-slate-50 p-3">
                        <span className="text-[11px] font-semibold text-road">
                          路跑综合分更新至
                        </span>
                        <div className="mt-0.5 flex items-baseline gap-2">
                          <strong className="text-xl font-bold text-ink tabular-nums">
                            {evaluation.overall_scores_update.road_ability_score.toFixed(1)}
                          </strong>
                          {evaluation.overall_scores_update.road_delta != null && (
                            <StatusPill
                              tone={
                                evaluation.overall_scores_update.road_delta > 0
                                  ? "success"
                                  : evaluation.overall_scores_update.road_delta < 0
                                    ? "danger"
                                    : "neutral"
                              }
                            >
                              {formatDelta(evaluation.overall_scores_update.road_delta)}
                            </StatusPill>
                          )}
                        </div>
                      </div>
                    )}
                    {discProfile !== "road_only" && (
                      <div className="rounded-xl bg-slate-50 p-3">
                        <span className="text-[11px] font-semibold text-trail">
                          越野综合分更新至
                        </span>
                        <div className="mt-0.5 flex items-baseline gap-2">
                          <strong className="text-xl font-bold text-ink tabular-nums">
                            {evaluation.overall_scores_update.trail_ability_score.toFixed(1)}
                          </strong>
                          {evaluation.overall_scores_update.trail_delta != null && (
                            <StatusPill
                              tone={
                                evaluation.overall_scores_update.trail_delta > 0
                                  ? "success"
                                  : evaluation.overall_scores_update.trail_delta < 0
                                    ? "danger"
                                    : "neutral"
                              }
                            >
                              {formatDelta(evaluation.overall_scores_update.trail_delta)}
                            </StatusPill>
                          )}
                        </div>
                      </div>
                    )}
                  </div>

                  {evaluation.overall_scores_update.update_reasoning && (
                    <p className="rounded-xl bg-slate-50 px-3.5 py-2.5 text-xs leading-relaxed text-ink-soft border-l-2 border-coral">
                      {evaluation.overall_scores_update.update_reasoning}
                    </p>
                  )}

                  {(() => {
                    const activeDimMode: "road" | "trail" =
                      discProfile === "road_only"
                        ? "road"
                        : discProfile === "trail_only"
                          ? "trail"
                          : dimView !== "auto"
                            ? dimView
                            : isTrail
                              ? "trail"
                              : "road";
                    const trailDims = normalizeTrailBreakdown(
                      evaluation.overall_scores_update.trail_breakdown
                    );
                    const roadDims = evaluation.overall_scores_update.road_five_dimensions;
                    const activeDims =
                      activeDimMode === "trail"
                        ? (trailDims as Record<string, number> | null)
                        : (roadDims as Record<string, number> | undefined);
                    const keys = activeDimMode === "trail" ? TRAIL_DIM_KEYS : ROAD_DIM_KEYS;
                    const labels = activeDimMode === "trail" ? TRAIL_DIM_LABELS : ROAD_DIM_LABELS;
                    const conf =
                      activeDimMode === "trail"
                        ? evaluation.overall_scores_update.trail_confidence
                        : evaluation.overall_scores_update.road_confidence;
                    const estimates =
                      activeDimMode === "trail"
                        ? evaluation.overall_scores_update.estimated_trail_times
                          ? ([
                              ["20K/+1k", evaluation.overall_scores_update.estimated_trail_times["20k"]],
                              ["30K/+1.5k", evaluation.overall_scores_update.estimated_trail_times["30k"]],
                              ["50K/+2.5k", evaluation.overall_scores_update.estimated_trail_times["50k"]],
                              ["100K/+5k", evaluation.overall_scores_update.estimated_trail_times["100k"]],
                            ] as const)
                          : null
                        : evaluation.overall_scores_update.estimated_race_times
                          ? ([
                              ["5K", evaluation.overall_scores_update.estimated_race_times["5k"]],
                              ["10K", evaluation.overall_scores_update.estimated_race_times["10k"]],
                              ["半马", evaluation.overall_scores_update.estimated_race_times.half_marathon],
                              ["全马", evaluation.overall_scores_update.estimated_race_times.marathon],
                            ] as const)
                          : null;

                    return (
                      <>
                        {discProfile === "dual" && (
                          <div className="flex items-center justify-between gap-2 pt-1">
                            <span className="text-[11px] font-semibold text-ink-muted">
                              {activeDimMode === "trail" ? "越野五维与完赛参考" : "路跑五维与完赛参考"}
                              {conf ? ` · ${CONFIDENCE_LABELS[conf] ?? conf}` : ""}
                            </span>
                            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-[11px] font-medium">
                              <button
                                type="button"
                                onClick={() => setDimView("road")}
                                className={`rounded-md px-2 py-0.5 transition ${
                                  activeDimMode === "road"
                                    ? "bg-white text-road shadow-card font-semibold"
                                    : "text-ink-muted"
                                }`}
                              >
                                路跑五维
                              </button>
                              <button
                                type="button"
                                onClick={() => setDimView("trail")}
                                className={`rounded-md px-2 py-0.5 transition ${
                                  activeDimMode === "trail"
                                    ? "bg-white text-trail shadow-card font-semibold"
                                    : "text-ink-muted"
                                }`}
                              >
                                越野五维
                              </button>
                            </div>
                          </div>
                        )}
                        {activeDims && (
                          <div className="grid grid-cols-5 gap-1.5 pt-1">
                            {keys.map((key) => {
                              const val = activeDims[key] ?? 0;
                              return (
                                <div
                                  key={key}
                                  className="rounded-lg border border-slate-100 bg-slate-50/70 px-2 py-1.5 text-center"
                                >
                                  <p className="text-[10px] text-ink-subtle truncate">
                                    {labels[key] ?? key}
                                  </p>
                                  <p className="text-xs font-bold text-ink tabular-nums mt-0.5">
                                    {val.toFixed(1)}
                                  </p>
                                </div>
                              );
                            })}
                          </div>
                        )}
                        {estimates && (
                          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-1 text-center">
                            {estimates.map(([label, val]) => (
                              <div key={label} className="rounded-lg bg-slate-50 px-2 py-1.5 min-w-0">
                                <span className="block text-[10px] text-ink-subtle truncate">
                                  {label} 预估
                                </span>
                                <span className="font-mono text-[11px] font-semibold text-ink tabular-nums whitespace-nowrap">
                                  {val}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}
                      </>
                    );
                  })()}
                </div>

                {/* Structured Coach Review */}
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3.5">
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-wider text-coral">
                      {version?.ai_provider === "local_algo"
                        ? "LOCAL ALGORITHM REVIEW · 本地算法复盘"
                        : "AI COACH REVIEW · AI 辅助私教复盘"}
                    </p>
                    <h3 className="mt-1 text-base font-bold text-ink">
                      {evaluation.ai_review.headline}
                    </h3>
                    <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">
                      {evaluation.ai_review.summary}
                    </p>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {evaluation.ai_review.highlights.length > 0 && (
                      <div className="rounded-xl border border-emerald-200/70 bg-emerald-50/50 p-3">
                        <p className="flex items-center gap-1.5 text-xs font-bold text-emerald-800">
                          <CheckCircleIcon size={14} />
                          本次亮点
                        </p>
                        <ul className="mt-2 space-y-1.5 text-xs text-emerald-950 leading-relaxed list-disc list-inside">
                          {evaluation.ai_review.highlights.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {evaluation.ai_review.issues.length > 0 && (
                      <div className="rounded-xl border border-amber-200/80 bg-amber-50/55 p-3">
                        <p className="flex items-center gap-1.5 text-xs font-bold text-amber-900">
                          <AlertCircleIcon size={14} />
                          待改进点
                        </p>
                        <ul className="mt-2 space-y-1.5 text-xs text-amber-950 leading-relaxed list-disc list-inside">
                          {evaluation.ai_review.issues.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div className="rounded-xl bg-slate-50 p-3">
                      <p className="text-[11px] font-bold text-ink">下次训练建议</p>
                      <p className="mt-1 text-xs leading-relaxed text-ink-soft">
                        {evaluation.ai_review.next_workout_suggestion}
                      </p>
                    </div>
                    <div className="rounded-xl bg-slate-50 p-3">
                      <p className="text-[11px] font-bold text-ink">恢复提示</p>
                      <p className="mt-1 text-xs leading-relaxed text-ink-soft">
                        {evaluation.ai_review.recovery_tip}
                      </p>
                    </div>
                  </div>
                </div>
              </>
            ) : (
              <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-8 text-center">
                <p className="text-sm font-semibold text-ink">尚未生成已发布的 AI 评分</p>
                <p className="mt-1 text-xs text-ink-muted">
                  原始 FIT 与客观校准特征已完整保留。你可以切到「客观生理与分段」查看指标，或在下方点击「重新校准与评分」。
                </p>
              </div>
            )
          ) : drawerTab === "metrics" && metrics ? (
            <>
              {/* Aerobic & Efficiency Grid */}
              <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3">
                <h3 className="text-xs font-bold text-ink">核心有氧与效率特征</h3>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                  {[
                    ["均配速", formatPace(metrics.avg_pace_s_per_km) + "/km"],
                    ["等强配速 GAP", formatPace(metrics.avg_gap_s_per_km) + "/km"],
                    ["平均心率", fmtNum(metrics.avg_hr, 0, " bpm")],
                    ["最大心率", fmtNum(metrics.max_hr, 0, " bpm")],
                    ["心率储备 %HRR", fmtNum(metrics.hr_reserve_pct, 1, "%")],
                    ["效率因子 EF", fmtNum(metrics.efficiency_factor, 2)],
                    ["有氧解耦 Pw:Hr", fmtNum(metrics.aerobic_decoupling_pct, 1, "%")],
                    [
                      "有效跑力 VDOT / 锚点",
                      `${fmtNum(metrics.effective_vdot ?? metrics.estimated_vdot, 1)} / ${fmtNum(metrics.reference_anchor, 1)}`,
                    ],
                  ].map(([label, value]) => (
                    <div key={label} className="rounded-xl bg-slate-50 px-3 py-2.5">
                      <span className="block text-[11px] text-ink-subtle">{label}</span>
                      <strong className="mt-0.5 block font-mono text-sm text-ink tabular-nums">
                        {value}
                      </strong>
                    </div>
                  ))}
                </div>
              </div>

              {/* HR Zones Z1-Z5 */}
              <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-bold text-ink">心率区间分布（Z1 – Z5）</h3>
                  <span className="text-[11px] text-ink-subtle font-mono">
                    {totalZoneSec > 0 ? `有效心率时长 ${formatDuration(totalZoneSec)}` : "无有效心率样本"}
                  </span>
                </div>
                {zones && totalZoneSec > 0 ? (
                  <div className="space-y-2">
                    {zones.map((sec, idx) => {
                      const pct = (sec / totalZoneSec) * 100;
                      const meta = ZONE_META[idx];
                      return (
                        <div key={meta.label} className="flex items-center gap-3 text-xs">
                          <span
                            className={`w-16 shrink-0 rounded-md px-2 py-0.5 text-center font-mono text-[11px] font-semibold ${meta.bg}`}
                          >
                            {meta.label} {meta.name}
                          </span>
                          <div className="flex-1 overflow-hidden rounded-full bg-slate-100">
                            <svg
                              viewBox="0 0 100 10"
                              preserveAspectRatio="none"
                              className="block w-full"
                              height={10}
                              aria-hidden="true"
                            >
                              <rect
                                x={0}
                                y={0}
                                width={Math.max(pct > 0 ? 1.5 : 0, pct)}
                                height={10}
                                rx={5}
                                fill={meta.fill}
                              />
                            </svg>
                          </div>
                          <span className="w-24 shrink-0 text-right font-mono text-[11px] text-ink-muted tabular-nums">
                            {formatDuration(sec)} ({pct.toFixed(0)}%)
                          </span>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="text-xs text-ink-subtle">
                    本次记录缺少有效心率数据（已严格保留为 null，不以 0 值污染统计）。
                  </p>
                )}
              </div>

              {/* Running Power, Respiration & Garmin Telemetry (when present in FIT) */}
              {(metrics.avg_power_w != null ||
                metrics.aerobic_training_effect != null ||
                metrics.avg_respiration_rate != null ||
                metrics.banister_trimp != null) && (
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-xs font-bold text-ink">跑步功率、呼吸与佳明设备指标</h3>
                    {(metrics.device_product || metrics.hr_source) && (
                      <span className="font-mono text-[11px] text-ink-subtle">
                        {[
                          metrics.device_product?.toUpperCase(),
                          metrics.hr_source === "external_strap"
                            ? "外置心率带/臂带"
                            : metrics.hr_source === "wrist_optical"
                              ? "手表光电心率"
                              : null,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </span>
                    )}
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                    {[
                      [
                        "均功率 / 标准化 NP",
                        metrics.avg_power_w != null
                          ? `${fmtNum(metrics.avg_power_w, 0, "W")} / ${fmtNum(metrics.normalized_power_w, 0, "W")}`
                          : "—",
                      ],
                      [
                        "强度 IF / 波动 VI",
                        metrics.intensity_factor != null || metrics.variability_index != null
                          ? `${fmtNum(metrics.intensity_factor, 2)} / ${fmtNum(metrics.variability_index, 2)}`
                          : "—",
                      ],
                      [
                        "功率效率 / 能耗 ECOR",
                        metrics.power_ef != null
                          ? `${fmtNum(metrics.power_ef, 2)} / ${fmtNum(metrics.running_ecor_j_kg_m, 2)}`
                          : "—",
                      ],
                      [
                        "功率 rTSS / 指数 TRIMP",
                        `${fmtNum(metrics.rtss, 1)} / ${fmtNum(metrics.banister_trimp, 1)}`,
                      ],
                      [
                        "有氧 / 无氧训练效果",
                        metrics.aerobic_training_effect != null
                          ? `${fmtNum(metrics.aerobic_training_effect, 1)} / ${fmtNum(metrics.anaerobic_training_effect, 1)}`
                          : "—",
                      ],
                      [
                        "呼吸率（均 / 最大）",
                        metrics.avg_respiration_rate != null
                          ? `${fmtNum(metrics.avg_respiration_rate, 1)} / ${fmtNum(metrics.max_respiration_rate, 1)}`
                          : "—",
                      ],
                      [
                        "配速变异 CV / 负劈比",
                        `${metrics.pace_cv != null ? `${(metrics.pace_cv * 100).toFixed(1)}%` : "—"} / ${fmtNum(metrics.split_ratio, 2)}`,
                      ],
                      [
                        "佳明负荷 / 热量",
                        metrics.garmin_training_load != null || metrics.total_calories != null
                          ? `${fmtNum(metrics.garmin_training_load, 0)} / ${fmtNum(metrics.total_calories, 0, " kcal")}`
                          : "—",
                      ],
                    ].map(([label, value]) => (
                      <div key={label} className="rounded-xl bg-slate-50 px-3 py-2">
                        <span className="block text-[11px] text-ink-subtle">{label}</span>
                        <strong className="mt-0.5 block font-mono text-xs text-ink tabular-nums">
                          {value}
                        </strong>
                      </div>
                    ))}
                  </div>
                  {metrics.device_profile && (
                    <p className="text-[11px] text-ink-subtle font-mono tabular-nums">
                      FIT 内嵌设备生理参考：
                      {metrics.device_profile.max_hr ? ` MaxHR ${metrics.device_profile.max_hr}` : ""}
                      {metrics.device_profile.rest_hr ? ` · RestHR ${metrics.device_profile.rest_hr}` : ""}
                      {metrics.device_profile.threshold_hr
                        ? ` · LTHR ${metrics.device_profile.threshold_hr}`
                        : ""}
                      {metrics.device_profile.ftp_w ? ` · FTP ${metrics.device_profile.ftp_w}W` : ""}
                    </p>
                  )}
                </div>
              )}

              {/* Running Form, Trail & Load */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-2.5">
                  <h3 className="text-xs font-bold text-ink">跑姿与动力学</h3>
                  <dl className="grid grid-cols-2 gap-2 text-xs">
                    {[
                      ["平均步频", fmtNum(metrics.avg_cadence, 0, " spm")],
                      ["步频变异", metrics.cadence_cv != null ? `${(metrics.cadence_cv * 100).toFixed(1)}%` : "—"],
                      ["平均步幅", fmtNum(metrics.avg_stride_length_m, 2, " m")],
                      ["触地时间 GCT", fmtNum(metrics.gct_ms, 0, " ms")],
                      ["垂直振幅", fmtNum(metrics.vertical_oscillation_cm, 1, " cm")],
                      ["垂直步幅比", fmtNum(metrics.vertical_ratio_pct, 1, "%")],
                    ].map(([k, v]) => (
                      <div key={k} className="rounded-lg bg-slate-50 px-2.5 py-2">
                        <dt className="text-[11px] text-ink-subtle">{k}</dt>
                        <dd className="font-mono font-semibold text-ink tabular-nums">{v}</dd>
                      </div>
                    ))}
                  </dl>
                </div>

                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-2.5">
                  <h3 className="text-xs font-bold text-ink">地形爬升与训练负荷</h3>
                  <dl className="grid grid-cols-2 gap-2 text-xs">
                    {[
                      ["累计爬升 / 下降", `${fmtNum(metrics.elevation_gain_m, 0, "m")} / ${fmtNum(metrics.elevation_loss_m, 0, "m")}`],
                      ["爬坡 / 下坡 VAM", `${fmtNum(metrics.climbing_vam_m_per_h, 0)} / ${fmtNum(metrics.descending_vam_m_per_h, 0)} m/h`],
                      ["爬升密度 / 等强", `${fmtNum(metrics.climb_density_m_km, 1, " m/km")} / ${fmtNum(itraEqKm, 1, "km")}`],
                      ["后半程衰减", fmtNum(metrics.late_fade_pct, 1, "%")],
                      ["ATL / CTL", `${fmtNum(metrics.atl_snapshot, 1)} / ${fmtNum(metrics.ctl_snapshot, 1)}`],
                      ["TSB 状态 / 负荷", `${fmtNum(metrics.tsb_snapshot, 1)} / ${fmtNum(metrics.training_load, 0)}`],
                    ].map(([k, v]) => (
                      <div key={k} className="rounded-lg bg-slate-50 px-2.5 py-2">
                        <dt className="text-[11px] text-ink-subtle">{k}</dt>
                        <dd className="font-mono font-semibold text-ink tabular-nums">{v}</dd>
                      </div>
                    ))}
                  </dl>
                  {metrics.terrain_pace_s_km &&
                    (metrics.terrain_pace_s_km.uphill != null ||
                      metrics.terrain_pace_s_km.flat != null ||
                      metrics.terrain_pace_s_km.downhill != null) && (
                      <div className="pt-2 border-t border-slate-100 grid grid-cols-3 gap-1.5 font-mono text-[11px] tabular-nums">
                        <div className="rounded-lg bg-amber-50/70 px-2 py-1.5 text-center">
                          <span className="block font-sans text-[10px] text-amber-800">上坡</span>
                          <strong className="text-ink">
                            {formatPace(metrics.terrain_pace_s_km.uphill)}
                          </strong>
                        </div>
                        <div className="rounded-lg bg-road-soft/70 px-2 py-1.5 text-center">
                          <span className="block font-sans text-[10px] text-road">平路</span>
                          <strong className="text-ink">
                            {formatPace(metrics.terrain_pace_s_km.flat)}
                          </strong>
                        </div>
                        <div className="rounded-lg bg-trail-soft/70 px-2 py-1.5 text-center">
                          <span className="block font-sans text-[10px] text-trail">下坡</span>
                          <strong className="text-ink">
                            {formatPace(metrics.terrain_pace_s_km.downhill)}
                          </strong>
                        </div>
                      </div>
                    )}
                </div>
              </div>

              {/* Per-km Splits Table */}
              {splits.length > 0 && (
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3">
                  <h3 className="text-xs font-bold text-ink">每公里分段（Splits）</h3>
                  {(metrics?.splits_version ?? 0) < 2 && (
                    <p className="text-xs text-ink-muted">这条旧记录缺少可恢复的完整分段，实际配速可能偏快。</p>
                  )}
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs font-mono tabular-nums">
                      <thead>
                        <tr className="border-b border-slate-100 text-ink-subtle font-sans">
                          <th className="py-1.5 pr-3">分段</th>
                          <th className="py-1.5 pr-3">距离</th>
                          <th className="py-1.5 pr-3">实际配速</th>
                          <th className="py-1.5 pr-3 w-36">配速对比</th>
                          {splits.some((s) => s.avg_power_w != null) && (
                            <th className="py-1.5 pr-3 text-right">均功率</th>
                          )}
                          <th className="py-1.5 text-right">均心率</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {splits.map((s) => {
                          const isPartial = Boolean(s.is_partial || s.distance_m < 980);
                          const isFastest = !isPartial && fastestPace != null && s.pace_s_km === fastestPace;
                          const isSlowest = !isPartial && slowestPace != null && s.pace_s_km === slowestPace;
                          const ratio =
                            fastestPace && slowestPace && slowestPace > fastestPace
                              ? Math.max(20, Math.min(100, 100 - ((s.pace_s_km - fastestPace) / (slowestPace - fastestPace)) * 55))
                              : 75;
                          return (
                            <tr key={s.km}>
                              <td className="py-1.5 pr-3 font-semibold text-ink">
                                KM {s.km}
                                {isPartial && (
                                  <span className="ml-1.5 rounded bg-slate-200/80 px-1 py-0.5 font-sans text-[10px] text-ink-muted">
                                    尾段
                                  </span>
                                )}
                                {isFastest && (
                                  <span className="ml-1.5 rounded bg-emerald-50 px-1 py-0.5 font-sans text-[10px] text-emerald-700">
                                    最快
                                  </span>
                                )}
                                {isSlowest && (
                                  <span className="ml-1.5 rounded bg-amber-50 px-1 py-0.5 font-sans text-[10px] text-amber-800">
                                    最慢
                                  </span>
                                )}
                              </td>
                              <td className="py-1.5 pr-3 text-ink-muted">
                                {(s.distance_m / 1000).toFixed(2)} km
                              </td>
                              <td className="py-1.5 pr-3 font-semibold text-ink">
                                {formatPace(s.pace_s_km)}/km
                              </td>
                              <td className="py-1.5 pr-3">
                                <ProgressBar
                                  value={ratio}
                                  tone={isFastest ? "success" : isSlowest ? "warning" : "road"}
                                  height={6}
                                />
                              </td>
                              {splits.some((sp) => sp.avg_power_w != null) && (
                                <td className="py-1.5 pr-3 text-right text-ink-muted">
                                  {s.avg_power_w != null ? `${Math.round(s.avg_power_w)} W` : "—"}
                                </td>
                              )}
                              <td className="py-1.5 text-right text-ink-muted">
                                {s.avg_hr != null ? `${Math.round(s.avg_hr)} bpm` : "—"}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Segments & Missing fields */}
              {(metrics.segments?.length || Object.keys(metrics.missing_fields || {}).length > 0) && (
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3">
                  {metrics.segments && metrics.segments.length > 0 && (
                    <div>
                      <h3 className="text-xs font-bold text-ink mb-2">自动识别训练分段</h3>
                      <div className="flex flex-wrap gap-1.5">
                        {metrics.segments.map((seg, idx) => (
                          <span
                            key={idx}
                            className="inline-flex items-center gap-1 rounded-lg bg-slate-100 px-2.5 py-1 text-xs text-ink"
                          >
                            <span className="font-semibold">
                              {SEGMENT_TYPE_LABELS[seg.type] ?? seg.type}
                            </span>
                            <span className="font-mono text-ink-muted">
                              {formatDuration(seg.duration_s)}
                            </span>
                          </span>
                        ))}
                      </div>
                    </div>
                  )}

                  {metrics.missing_fields && Object.keys(metrics.missing_fields).length > 0 && (
                    <div className="pt-2 border-t border-slate-100">
                      <h3 className="text-xs font-bold text-ink-muted mb-2">
                        缺失传感器字段（严格保留 NULL，不扣分）
                      </h3>
                      <div className="flex flex-wrap gap-1.5">
                        {Object.keys(metrics.missing_fields).map((field) => (
                          <span
                            key={field}
                            className="rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] text-ink-subtle"
                          >
                            {METRIC_FIELD_LABELS[field] ?? field}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}

              <details className="rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs">
                <summary className="cursor-pointer font-semibold text-ink-muted">
                  展开原始客观特征 JSON（调试参考）
                </summary>
                <pre className="mt-3 max-h-72 overflow-auto rounded-xl bg-[#111821] p-3 font-mono text-[11px] text-slate-200">
                  {JSON.stringify(metrics, null, 2)}
                </pre>
              </details>
            </>
          ) : (
            /* Calibration Log Tab */
            <div className="space-y-4">
              {subtypeHint && (
                <div className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 p-3.5 text-xs text-amber-900">
                  <AlertCircleIcon size={16} className="mt-0.5 text-amber-600" />
                  <div>
                    <p className="font-bold">
                      检测到疑似运动子类型误标：{SUBTYPE_HINT_LABELS[subtypeHint] ?? subtypeHint}
                    </p>
                    <p className="mt-0.5 text-amber-800">
                      系统仅作客观提示、不擅自篡改原始记录。如需更正归类并重算，可在底部操作栏切换子类型。
                    </p>
                  </div>
                </div>
              )}

              <div className="rounded-2xl border border-slate-200/90 bg-white p-4 shadow-card space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-bold text-ink">FIT 6 步自动校准审计日志</h3>
                  <StatusPill tone={gradeTone(data.data_quality_grade)}>
                    数据质量等级 {data.data_quality_grade}
                  </StatusPill>
                </div>
                <ol className="space-y-2.5">
                  {data.calibration_log.map((step, idx) => (
                    <li
                      key={step.step}
                      className="rounded-xl border border-slate-100 bg-slate-50/70 p-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="flex h-5 w-5 items-center justify-center rounded-full bg-white border border-slate-200 font-mono text-[11px] font-bold text-ink">
                            {idx + 1}
                          </span>
                          <span className="text-xs font-bold text-ink">
                            {CALIBRATION_STEP_LABELS[step.step] ?? step.step}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          {step.affected_ratio != null && step.applied && (
                            <span className="font-mono text-[11px] text-ink-subtle tabular-nums">
                              影响 {(step.affected_ratio * 100).toFixed(1)}%
                            </span>
                          )}
                          <StatusPill tone={step.applied ? "warning" : "success"}>
                            {step.applied ? "已应用修正" : "已通过检查"}
                          </StatusPill>
                        </div>
                      </div>
                      <p className="mt-1.5 text-xs text-ink-muted">
                        {SUBTYPE_HINT_LABELS[step.detail] ?? step.detail}
                      </p>
                      {(step.before != null || step.after != null) && (
                        <p className="mt-1 font-mono text-[11px] text-ink-subtle tabular-nums">
                          {step.before != null ? `校准前 ${String(step.before)}` : ""}
                          {step.before != null && step.after != null ? " → " : ""}
                          {step.after != null ? `校准后 ${String(step.after)}` : ""}
                        </p>
                      )}
                    </li>
                  ))}
                </ol>
              </div>
            </div>
          )}
        </div>

        {/* Sticky Drawer Footer: Single-Activity Controls */}
        {data && (
          <div className="shrink-0 border-t border-slate-200 bg-white px-4 sm:px-6 pt-3.5 pb-[max(1rem,env(safe-area-inset-bottom))] space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <label htmlFor="drawer-subtype" className="text-xs font-semibold text-ink-muted">
                  修正子类型
                </label>
                <select
                  id="drawer-subtype"
                  className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-ink focus:border-coral focus:outline-none"
                  value={pendingSubtype}
                  onChange={(e) => setPendingSubtype(e.target.value)}
                >
                  {Object.entries(SUBTYPE_LABELS).map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </select>
                {pendingSubtype && pendingSubtype !== data.run_subtype && (
                  <button
                    type="button"
                    className="btn-secondary py-1.5 px-3 text-xs"
                    onClick={() =>
                      setConfirmState({
                        title: "更正运动子类型并重新评分？",
                        description: `将此活动由「${SUBTYPE_LABELS[data.run_subtype]}」更正为「${SUBTYPE_LABELS[pendingSubtype]}」，并自动触发单条重新校准与评分。`,
                        confirmLabel: "确认更正",
                        onConfirm: () => {
                          setConfirmState(null);
                          void command("子类型修正与重评任务已提交", () =>
                            api(`/activities/${id}/subtype`, "PATCH", {
                              subtype: pendingSubtype,
                            })
                          );
                        },
                      })
                    }
                  >
                    应用更正
                  </button>
                )}
              </div>

              <label className="inline-flex items-center gap-2 text-xs text-ink-muted cursor-pointer select-none">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 rounded border-slate-300 accent-coral"
                  checked={cascade}
                  onChange={(e) => setCascade(e.target.checked)}
                />
                同时向后串行重评后续活动（增加模型调用）
              </label>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2.5">
              <button
                type="button"
                className="btn-secondary"
                disabled={!evaluation}
                onClick={() =>
                  command("单次跑步战报已加入飞书发件箱", () =>
                    api(`/activities/${id}/resend`, "POST")
                  )
                }
              >
                <SendIcon size={14} />
                手动补发飞书
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={["conflict", "ignored_short"].includes(data.status)}
                onClick={() => {
                  const run = () =>
                    void command(
                      cascade
                        ? "已提交当前及后续记录的级联重评任务"
                        : "单条重新校准与评分任务已提交",
                      () =>
                        api(`/activities/${id}/recalc`, "POST", {
                          cascade,
                          recalibrate_fit: true,
                        })
                    );
                  if (cascade) {
                    setConfirmState({
                      title: "确认级联重评后续所有活动？",
                      description:
                        "已勾选向后级联刷新：系统将从当前活动起按时间顺序重评此后全部有效跑步记录以更新总分演进曲线。",
                      confirmLabel: "确认级联重评",
                      danger: true,
                      onConfirm: () => {
                        setConfirmState(null);
                        run();
                      },
                    });
                  } else {
                    run();
                  }
                }}
              >
                <RefreshIcon size={14} />
                {cascade ? "级联重校准与评分" : "重新校准与评分"}
              </button>
            </div>
          </div>
        )}
      </aside>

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
