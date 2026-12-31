import { useEffect, useMemo, useState } from "react";
import {
  type ActivityDetail as ActivityDetailModel,
  type ActivitySeries,
  type ActivityTrack,
  api,
  CALIBRATION_STEP_LABELS,
  type CascadePreview,
  type Command,
  CONFIDENCE_LABELS,
  type DisciplineProfile,
  formatDateTime,
  formatDelta,
  formatDuration,
  formatLocalModelLabel,
  formatNum,
  formatPace,
  formatProviderLabel,
  formatRangeText,
  ITRA_METHOD_SHORT_LABELS,
  ITRA_SOURCE_LABELS,
  METRIC_FIELD_LABELS,
  normalizeTrailBreakdown,
  QUALITY_BREAKDOWN_KEYS,
  QUALITY_BREAKDOWN_LABELS,
  ROAD_DIM_KEYS,
  ROAD_DIM_LABELS,
  SCORING_VERSION_LABELS,
  type ScoringVersion,
  SEGMENT_TYPE_LABELS,
  STATES,
  SUBTYPE_HINT_LABELS,
  SUBTYPE_LABELS,
  TRAIL_DIM_KEYS,
  TRAIL_DIM_LABELS,
  useData,
} from "../api";
import { FitTelemetryChart } from "../components/Charts";
import { TreadmillCalibrationPanel } from "../components/TreadmillCalibrationPanel";
import {
  ActivityIcon,
  AlertCircleIcon,
  ArrowLeftIcon,
  CheckCircleIcon,
  GitCompareIcon,
  RefreshIcon,
  SendIcon,
  SlidersIcon,
  SparklesIcon,
} from "../components/Icons";
import { TrackMap } from "../components/TrackMap";
import {
  ConfirmModal,
  ProgressBar,
  StatusPill,
  statusTone,
  subtypeTone,
  type Tone,
} from "../components/UiPrimitives";

const ZONE_META = [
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

function formatVersionOptionLabel(ver: ScoringVersion): string {
  const provider = formatProviderLabel(ver.ai_provider);
  const model = formatLocalModelLabel(ver.ai_model);
  const modeTag = ver.scoring_version ? SCORING_VERSION_LABELS[ver.scoring_version] : null;
  return `${ver.is_current ? "当前" : "历史"} · ${provider}${model ? ` (${model})` : ""}${modeTag ? ` [${modeTag}]` : ""} · ${formatDateTime(ver.created_at)}`;
}

export default function ActivityDetail({
  id,
  command,
  backLabel = "跑步记录",
  onBack,
}: {
  id: string;
  command: Command;
  backLabel?: string;
  onBack: () => void;
}) {
  const detail = useData<ActivityDetailModel>(`/activities/${id}`, 2500);
  const track = useData<ActivityTrack>(`/activities/${id}/track`, 0);

  // Dual-precision series state (overview -> zoom range 1Hz)
  const [zoomRange, setZoomRange] = useState<{ start: number; end: number } | null>(null);
  const seriesPath = zoomRange
    ? `/activities/${id}/series?mode=range&start_s=${zoomRange.start.toFixed(1)}&end_s=${zoomRange.end.toFixed(1)}`
    : `/activities/${id}/series?mode=overview`;
  const series = useData<ActivitySeries>(seriesPath, 0);

  // Interactive chart & map controls
  const [xMode, setXMode] = useState<"time" | "dist">("time");
  const [paceMode, setPaceMode] = useState<"pace" | "gap">("pace");
  const [splitsPaceMode, setSplitsPaceMode] = useState<"pace" | "gap">("pace");
  const [dimView, setDimView] = useState<"auto" | "road" | "trail">("auto");
  const [overlayMetric, setOverlayMetric] = useState<"none" | "power" | "cadence">("none");
  const [hoverTime, setHoverTime] = useState<number | null>(null);

  // Version & comparison state
  const [selectedRunId, setSelectedRunId] = useState("");
  const [compareMode, setCompareMode] = useState(false);
  const [compareRightId, setCompareRightId] = useState("");

  // Action controls
  const [pendingSubtype, setPendingSubtype] = useState("");
  const [cascade, setCascade] = useState(false);
  const [showMobileActions, setShowMobileActions] = useState(false);
  const [showTreadmillCal, setShowTreadmillCal] = useState(false);
  const [splitsExpanded, setSplitsExpanded] = useState(false);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [confirmState, setConfirmState] = useState<{
    title: string;
    description: string;
    confirmLabel: string;
    danger?: boolean;
    onConfirm: () => void;
  } | null>(null);

  const data = detail.data;
  const isTrail = data?.run_subtype === "trail_run";
  const discProfile: DisciplineProfile = data?.discipline_profile ?? "dual";

  useEffect(() => {
    if (data?.run_subtype) {
      setPendingSubtype(data.run_subtype);
      const trailDefault = data.run_subtype === "trail_run";
      setPaceMode(trailDefault ? "gap" : "pace");
      setSplitsPaceMode("pace");
      setDimView("auto");
      setShowTreadmillCal(false);
    }
  }, [data?.activity_id, data?.run_subtype]);

  const versions = data?.versions ?? [];
  const leftVersion: ScoringVersion | undefined =
    versions.find((v) => v.scoring_run_id === selectedRunId) ||
    versions.find((v) => v.is_current) ||
    versions[0];
  const rightVersion: ScoringVersion | undefined =
    versions.find((v) => v.scoring_run_id === compareRightId) ||
    versions.find((v) => v.scoring_run_id !== leftVersion?.scoring_run_id);
  const evaluation = leftVersion?.evaluation;

  const avgPaceSec =
    data && data.calibrated_distance_m > 0
      ? (data.moving_duration_s * 1000) / data.calibrated_distance_m
      : null;

  const metrics = data?.metrics;
  const itraEqKm =
    metrics?.itra_eq_km ??
    (data && data.elevation_gain_m != null && data.elevation_gain_m > 0
      ? Number(((data.calibrated_distance_m / 1000) + data.elevation_gain_m / 100).toFixed(1))
      : null);
  const zones = metrics?.hr_zones_s ?? null;
  const totalZoneSec = zones ? zones.reduce((s, v) => s + v, 0) : 0;
  const splits = metrics?.splits ?? [];

  // Strictly isolate <980m tail splits from fastest / slowest highlights
  const { fastestPace, slowestPace, hasGapCol, hasCadenceCol, hasElevCol, hasPowerCol } =
    useMemo(() => {
      const hasGap = splits.some((s) => s.avg_gap_s_km != null);
      const useGap = splitsPaceMode === "gap" && hasGap;
      const complete = splits.filter((s) => !s.is_partial && s.distance_m >= 980);
      const valid = complete
        .map((s) => (useGap ? s.avg_gap_s_km : s.pace_s_km))
        .filter((v): v is number => v != null && Number.isFinite(v) && v > 0);
      return {
        fastestPace: valid.length > 1 ? Math.min(...valid) : null,
        slowestPace: valid.length > 1 ? Math.max(...valid) : null,
        hasGapCol: hasGap,
        hasCadenceCol: splits.some((s) => s.avg_cadence != null),
        hasElevCol: splits.some(
          (s) => (s.elevation_gain_m ?? 0) > 0 || (s.elevation_loss_m ?? 0) > 0
        ),
        hasPowerCol: splits.some((s) => s.avg_power_w != null),
      };
    }, [splits, splitsPaceMode]);

  const subtypeHint = data?.calibration_log.find(
    (step) => step.step === "subtype" && step.applied
  )?.detail;

  async function triggerRecalc() {
    if (!data) return;
    if (!cascade) {
      await command("已排队重新校准本次训练并更新后续评分", () =>
        api(`/activities/${id}/recalc`, "POST", { cascade: false, recalibrate_fit: true })
      );
      return;
    }
    setLoadingPreview(true);
    try {
      const preview = await api<CascadePreview>(`/activities/${id}/cascade-preview`);
      setConfirmState({
        title: `确认级联重评后续 ${preview.affected_count} 条跑步记录？`,
        description: `已开启向后级联重评：系统将从当前活动（${preview.from_date ?? "—"}）按时间顺序重评至 ${preview.to_date ?? "—"} 共 ${preview.affected_count} 条有效记录，以重新演化长期能力曲线。确认后将提交后台串行队列。`,
        confirmLabel: `确认级联重评 (${preview.affected_count} 条)`,
        danger: true,
        onConfirm: () => {
          setConfirmState(null);
          void command("已提交级联重评任务", () =>
            api(`/activities/${id}/recalc`, "POST", { cascade: true, recalibrate_fit: true })
          );
        },
      });
    } finally {
      setLoadingPreview(false);
    }
  }

  if (detail.isLoading && !data) {
    return (
      <section className="surface-card p-10 text-center text-sm text-ink-subtle">
        正在加载跑步详情…
      </section>
    );
  }

  if (!data) {
    return (
      <section className="surface-card p-10 text-center space-y-3">
        <p className="text-sm font-semibold text-ink">未找到该跑步记录</p>
        <button type="button" className="btn-secondary" onClick={onBack}>
          <ArrowLeftIcon size={15} />
          返回跑步记录列表
        </button>
      </section>
    );
  }

  const hasGps = Boolean(track.data?.has_gps && track.data.track.length > 0);
  const hasPowerSeries = Boolean(series.data?.power.some((v) => v != null));
  const hasCadenceSeries = Boolean(series.data?.spm.some((v) => v != null));

  const aerobicCards = metrics
    ? (
        [
          metrics.avg_gap_s_per_km != null
            ? ["等强配速 GAP", `${formatPace(metrics.avg_gap_s_per_km)}/km`]
            : null,
          metrics.efficiency_factor != null
            ? ["效率因子 EF", formatNum(metrics.efficiency_factor, 2)]
            : null,
          metrics.aerobic_decoupling_pct != null
            ? ["有氧解耦 Pw:Hr", formatNum(metrics.aerobic_decoupling_pct, 1, "%")]
            : null,
          (metrics.effective_vdot ?? metrics.estimated_vdot) != null
            ? ["有效跑力 VDOT", formatNum(metrics.effective_vdot ?? metrics.estimated_vdot, 1)]
            : null,
          metrics.max_hr != null ? ["最大心率", formatNum(metrics.max_hr, 0, " bpm")] : null,
          metrics.hr_reserve_pct != null
            ? ["心率储备 %HRR", formatNum(metrics.hr_reserve_pct, 1, "%")]
            : null,
          (metrics.banister_trimp ?? metrics.training_load) != null
            ? ["训练负荷 TRIMP", formatNum(metrics.banister_trimp ?? metrics.training_load, 1)]
            : null,
          metrics.late_fade_pct != null
            ? ["后半程衰减", formatNum(metrics.late_fade_pct, 1, "%")]
            : null,
        ].filter(Boolean) as [string, string][]
      )
    : [];

  const formCards = metrics
    ? (
        [
          metrics.avg_cadence != null
            ? ["平均步频", formatNum(metrics.avg_cadence, 0, " spm")]
            : null,
          metrics.avg_stride_length_m != null
            ? ["平均步幅", formatNum(metrics.avg_stride_length_m, 2, " m")]
            : null,
          metrics.gct_ms != null ? ["触地时间 GCT", formatNum(metrics.gct_ms, 0, " ms")] : null,
          metrics.vertical_oscillation_cm != null || metrics.vertical_ratio_pct != null
            ? [
                "垂直振幅 / 比",
                `${formatNum(metrics.vertical_oscillation_cm, 1, "cm")} / ${formatNum(metrics.vertical_ratio_pct, 1, "%")}`,
              ]
            : null,
          metrics.avg_power_w != null
            ? [
                "均功率 / NP",
                `${formatNum(metrics.avg_power_w, 0, "W")} / ${formatNum(metrics.normalized_power_w, 0, "W")}`,
              ]
            : null,
          metrics.intensity_factor != null || metrics.variability_index != null
            ? [
                "强度 IF / 波动 VI",
                `${formatNum(metrics.intensity_factor, 2)} / ${formatNum(metrics.variability_index, 2)}`,
              ]
            : null,
          metrics.climbing_vam_m_per_h != null || metrics.descending_vam_m_per_h != null
            ? [
                "爬坡 / 下坡 VAM",
                `${formatNum(metrics.climbing_vam_m_per_h, 0)} / ${formatNum(metrics.descending_vam_m_per_h, 0)} m/h`,
              ]
            : null,
          metrics.climb_density_m_km != null || itraEqKm != null
            ? [
                "爬升密度 / 等强",
                `${formatNum(metrics.climb_density_m_km, 1, " m/km")} / ${formatNum(itraEqKm, 1, "km")}`,
              ]
            : null,
          metrics.pace_cv != null || metrics.split_ratio != null
            ? [
                "配速波动 / 负劈比",
                `${metrics.pace_cv != null ? `${(metrics.pace_cv * 100).toFixed(1)}%` : "—"} / ${formatNum(metrics.split_ratio, 2)}`,
              ]
            : null,
          metrics.aerobic_training_effect != null
            ? [
                "有氧 / 无氧 TE",
                `${formatNum(metrics.aerobic_training_effect, 1)} / ${formatNum(metrics.anaerobic_training_effect, 1)}`,
              ]
            : null,
          metrics.avg_respiration_rate != null
            ? [
                "呼吸率（均/大）",
                `${formatNum(metrics.avg_respiration_rate, 1)} / ${formatNum(metrics.max_respiration_rate, 1)}`,
              ]
            : null,
          metrics.atl_snapshot != null || metrics.ctl_snapshot != null
            ? [
                "ATL / CTL / TSB",
                `${formatNum(metrics.atl_snapshot, 0)} / ${formatNum(metrics.ctl_snapshot, 0)} / ${formatNum(metrics.tsb_snapshot, 0)}`,
              ]
            : null,
        ].filter(Boolean) as [string, string][]
      )
    : [];

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Top Breadcrumb + Clean Run Header */}
      <section className="surface-card p-4 sm:p-5 space-y-3.5 sm:space-y-4">
        <div className="hidden md:flex flex-wrap items-center justify-between gap-2.5">
          <button
            type="button"
            onClick={onBack}
            className="inline-flex items-center gap-1.5 text-xs font-semibold text-ink-muted hover:text-coral transition"
          >
            <ArrowLeftIcon size={14} />
            返回{backLabel}
          </button>

          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
            {data.data_quality_grade !== "A" && (
              <StatusPill tone={gradeTone(data.data_quality_grade)}>
                数据质量 {data.data_quality_grade}
              </StatusPill>
            )}
            {data.status !== "ready" && (
              <StatusPill
                tone={statusTone(data.status)}
                dot
                pulse={data.status === "ai_evaluating"}
              >
                {STATES[data.status] ?? data.status}
              </StatusPill>
            )}
          </div>
        </div>

        <div className="flex flex-col lg:flex-row lg:items-end justify-between gap-3.5 lg:gap-4">
          <div className="min-w-0">
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5 sm:gap-2 min-w-0">
                <StatusPill tone={subtypeTone(data.run_subtype)}>
                  {SUBTYPE_LABELS[data.run_subtype] ?? data.run_subtype}
                </StatusPill>
                {evaluation?.run_type_label_zh && (
                  <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-semibold text-ink">
                    {evaluation.run_type_label_zh}
                  </span>
                )}
                {data.status !== "ready" && (
                  <StatusPill
                    tone={statusTone(data.status)}
                    dot
                    pulse={data.status === "ai_evaluating"}
                    className="md:hidden"
                  >
                    {STATES[data.status] ?? data.status}
                  </StatusPill>
                )}
                <span className="font-mono text-xs text-ink-subtle tabular-nums">
                  {formatDateTime(data.start_time_local)}
                </span>
              </div>

              <button
                type="button"
                onClick={() => setShowMobileActions((v) => !v)}
                aria-expanded={showMobileActions}
                className={`md:hidden inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium shrink-0 transition ${
                  showMobileActions
                    ? "border-coral bg-coral-soft text-coral"
                    : "border-slate-200 bg-white text-ink-muted"
                }`}
              >
                <SlidersIcon size={12} />
                操作
              </button>
            </div>
            <h1 className="mt-1.5 text-xl sm:text-2xl font-bold tracking-tight text-ink">
              {data.title}
            </h1>
          </div>

          {/* Core Headline KPI Strip (Balanced 6-col Bento on mobile -> 5-col on sm+) */}
          <div className="grid grid-cols-6 sm:grid-cols-5 gap-2 sm:gap-2.5 font-mono tabular-nums w-full lg:w-auto">
            {[
              {
                label: "距离",
                val: `${(data.calibrated_distance_m / 1000).toFixed(2)} km`,
                sub:
                  isTrail && itraEqKm != null
                    ? `ITRA等强 ${itraEqKm.toFixed(1)}km`
                    : null,
                span: "col-span-2 sm:col-span-1",
              },
              {
                label: isTrail && metrics?.avg_gap_s_per_km ? "均 GAP" : "均配速",
                val:
                  isTrail && metrics?.avg_gap_s_per_km
                    ? `${formatPace(metrics.avg_gap_s_per_km)}/km`
                    : `${formatPace(avgPaceSec)}/km`,
                sub:
                  isTrail && metrics?.avg_gap_s_per_km
                    ? `实测 ${formatPace(avgPaceSec)}/km`
                    : null,
                span: "col-span-2 sm:col-span-1",
              },
              {
                label: "移动时长",
                val: formatDuration(data.moving_duration_s),
                sub: null,
                span: "col-span-2 sm:col-span-1",
              },
              {
                label: "均心率",
                val: metrics?.avg_hr != null ? `${Math.round(metrics.avg_hr)} bpm` : "—",
                sub: null,
                span: "col-span-3 sm:col-span-1",
              },
              {
                label: "累计爬升",
                val: data.elevation_gain_m ? `+${Math.round(data.elevation_gain_m)} m` : "0 m",
                sub:
                  metrics?.climbing_vam_m_per_h != null
                    ? `VAM ${Math.round(metrics.climbing_vam_m_per_h)}m/h`
                    : null,
                span: "col-span-3 sm:col-span-1",
              },
            ].map((item) => (
              <div
                key={item.label}
                className={`${item.span} rounded-xl border border-slate-200/80 bg-slate-50/70 px-3 py-2`}
              >
                <span className="block font-sans text-[10px] text-ink-subtle">{item.label}</span>
                <strong className="mt-0.5 block text-sm font-bold text-ink">{item.val}</strong>
                {item.sub && (
                  <span className="block text-[10px] text-ink-muted">{item.sub}</span>
                )}
              </div>
            ))}
          </div>
        </div>

        {/* Action Strip (Always visible on desktop; cleanly collapsible on mobile to keep above-the-fold focused) */}
        <div
          className={`pt-3 border-t border-slate-100 flex-col sm:flex-row sm:flex-wrap sm:items-center justify-between gap-3 ${
            showMobileActions ? "flex" : "hidden md:flex"
          }`}
        >
          <div className="flex flex-wrap items-center gap-2.5">
            <label className="inline-flex items-center gap-1.5 text-xs text-ink-muted">
              <span>子类型</span>
              <select
                aria-label="修正子类型"
                className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-base sm:text-xs text-ink focus:border-coral focus:outline-none"
                value={pendingSubtype}
                onChange={(e) => setPendingSubtype(e.target.value)}
              >
                {Object.entries(SUBTYPE_LABELS).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            {pendingSubtype && pendingSubtype !== data.run_subtype && (
              <button
                type="button"
                className="btn-secondary min-h-[36px] sm:min-h-0 py-1 px-3 text-xs"
                onClick={() =>
                  setConfirmState({
                    title: "更正运动子类型并重新评分？",
                    description: `将此活动由「${SUBTYPE_LABELS[data.run_subtype]}」更正为「${SUBTYPE_LABELS[pendingSubtype]}」，并更新本次及后续已评分训练的能力曲线。`,
                    confirmLabel: "确认更正",
                    onConfirm: () => {
                      setConfirmState(null);
                      void command("子类型修正与重评任务已提交", () =>
                        api(`/activities/${id}/subtype`, "PATCH", { subtype: pendingSubtype })
                      );
                    },
                  })
                }
              >
                应用更正
              </button>
            )}

            <label className="inline-flex items-center gap-1.5 text-xs text-ink-muted cursor-pointer select-none">
              <input
                type="checkbox"
                className="h-4 w-4 sm:h-3.5 sm:w-3.5 rounded border-slate-300 accent-coral"
                checked={cascade}
                onChange={(e) => setCascade(e.target.checked)}
              />
              同时重新校准后续记录
            </label>
          </div>

          <div className="grid grid-cols-2 sm:flex sm:flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn-secondary py-2 sm:py-1.5 px-3 text-xs"
              disabled={!evaluation}
              onClick={() =>
                command("单次跑步战报已加入飞书发件箱", () =>
                  api(`/activities/${id}/resend`, "POST")
                )
              }
            >
              <SendIcon size={13} />
              补发飞书战报
            </button>
            <button
              type="button"
              className="btn-primary py-2 sm:py-1.5 px-3.5 text-xs"
              disabled={loadingPreview || ["conflict", "ignored_short"].includes(data.status)}
              onClick={() => void triggerRecalc()}
            >
              <RefreshIcon size={13} className={loadingPreview ? "animate-spin" : ""} />
              {cascade ? "级联重校准与评分" : "重新校准与评分"}
            </button>
          </div>
        </div>
      </section>

      {/* Band 2: FIT Telemetry Chart + Privacy-First GPS TrackMap (Synchronized Hover) */}
      <section className={`grid grid-cols-1 ${hasGps ? "xl:grid-cols-12" : ""} gap-4 sm:gap-5`}>
        <article className={`surface-card p-4 sm:p-5 ${hasGps ? "xl:col-span-7" : ""}`}>
          <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
            <div className="flex items-center gap-2">
              <span
                className={`flex h-7 w-7 items-center justify-center rounded-lg ${
                  isTrail ? "bg-trail-soft text-trail" : "bg-road-soft text-road"
                }`}
              >
                <ActivityIcon size={15} />
              </span>
              <div>
                <h2 className="text-xs font-bold text-ink">FIT 多维时序剖析曲线</h2>
                <p className="text-[11px] text-ink-subtle">
                  {zoomRange
                    ? `已放大区间 ${formatDuration(zoomRange.start)}–${formatDuration(zoomRange.end)}`
                    : "拖动底部滑块可放大查看局部配速与心率细节"}
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              {zoomRange && (
                <button
                  type="button"
                  onClick={() => setZoomRange(null)}
                  className="rounded-lg border border-coral-border bg-coral-soft px-2 py-1 font-semibold text-coral hover:bg-coral hover:text-white transition"
                >
                  恢复全览
                </button>
              )}

              <div className="inline-flex rounded-lg bg-slate-100 p-0.5 font-medium">
                <button
                  type="button"
                  onClick={() => setXMode("time")}
                  className={`rounded-md px-2 py-1 transition ${
                    xMode === "time" ? "bg-white text-ink shadow-card font-semibold" : "text-ink-muted"
                  }`}
                >
                  时间轴
                </button>
                <button
                  type="button"
                  onClick={() => setXMode("dist")}
                  className={`rounded-md px-2 py-1 transition ${
                    xMode === "dist" ? "bg-white text-ink shadow-card font-semibold" : "text-ink-muted"
                  }`}
                >
                  距离轴
                </button>
              </div>

              <div className="inline-flex rounded-lg bg-slate-100 p-0.5 font-medium">
                <button
                  type="button"
                  onClick={() => setPaceMode("pace")}
                  className={`rounded-md px-2 py-1 transition ${
                    paceMode === "pace" ? "bg-white text-ink shadow-card font-semibold" : "text-ink-muted"
                  }`}
                >
                  配速
                </button>
                <button
                  type="button"
                  onClick={() => setPaceMode("gap")}
                  className={`rounded-md px-2 py-1 transition ${
                    paceMode === "gap" ? "bg-white text-ink shadow-card font-semibold" : "text-ink-muted"
                  }`}
                >
                  GAP
                </button>
              </div>

              {(hasPowerSeries || hasCadenceSeries) && (
                <select
                  aria-label="叠加功率或步频曲线"
                  className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-ink focus:border-coral focus:outline-none"
                  value={overlayMetric}
                  onChange={(e) =>
                    setOverlayMetric(e.target.value as "none" | "power" | "cadence")
                  }
                >
                  <option value="none">不叠加辅助线</option>
                  {hasPowerSeries && <option value="power">叠加跑步功率 (W)</option>}
                  {hasCadenceSeries && <option value="cadence">叠加步频 (spm)</option>}
                </select>
              )}
            </div>
          </div>

          {series.data && series.data.point_count > 0 ? (
            <>
              <FitTelemetryChart
                series={series.data}
                xMode={xMode}
                paceMode={paceMode}
                overlayMetric={overlayMetric}
                onHoverTime={setHoverTime}
                onZoomRange={(s, e) => setZoomRange({ start: s, end: e })}
              />
              {series.data.hr_masked.some((v) => v === 1) && (
                <p className="mt-2 text-[11px] text-ink-subtle">
                  灰色阴影区间为自动过滤的异常心率段，暂停处保持断开不插值。
                </p>
              )}
            </>
          ) : (
            <p className="py-12 text-center text-xs text-ink-subtle">
              {series.isLoading ? "正在加载配速与心率曲线…" : "当前跑步暂无可绘制的曲线数据"}
            </p>
          )}
        </article>

        {hasGps && track.data && (
          <div className="order-first xl:order-none xl:col-span-5 flex flex-col min-w-0">
            <TrackMap
              trackData={track.data}
              hoverTime={hoverTime}
              onHoverTime={setHoverTime}
            />
          </div>
        )}
      </section>

      {/* Band 3: Scoring & Review + Optional Side-by-Side Version Comparison */}
      <section className="surface-card p-4 sm:p-5 space-y-4 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3.5">
          <div className="flex items-center gap-2 min-w-0">
            <SparklesIcon size={17} className="text-coral shrink-0" />
            <div className="min-w-0">
              <h2 className="text-sm font-bold text-ink">双轨评分与复盘</h2>
              <p className="text-xs text-ink-subtle">
                {versions.length > 1
                  ? `共 ${versions.length} 个评分版本，可切换查看或并排对比`
                  : "综合评估单次表现、执行质量与长期能力变化"}
              </p>
            </div>
          </div>

          {versions.length === 1 && leftVersion && (
            <StatusPill tone="neutral" className="shrink-0">
              {formatProviderLabel(leftVersion.ai_provider)}
              {leftVersion.ai_model ? ` · ${formatLocalModelLabel(leftVersion.ai_model)}` : ""}
            </StatusPill>
          )}

          {versions.length > 1 && (
            <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto min-w-0">
              <select
                aria-label="选择查阅版本"
                className="w-full sm:w-auto max-w-full min-w-0 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-base sm:text-xs text-ink focus:border-coral focus:outline-none"
                value={leftVersion?.scoring_run_id || ""}
                onChange={(e) => setSelectedRunId(e.target.value)}
              >
                {versions.map((ver) => (
                  <option key={ver.scoring_run_id} value={ver.scoring_run_id}>
                    {formatVersionOptionLabel(ver)}
                  </option>
                ))}
              </select>

              <button
                type="button"
                onClick={() => setCompareMode((v) => !v)}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-semibold transition ${
                  compareMode
                    ? "border-coral bg-coral-soft text-coral"
                    : "border-slate-200 bg-white text-ink-muted hover:text-ink"
                }`}
              >
                <GitCompareIcon size={13} />
                {compareMode ? "退出并排对比" : "并排对比版本"}
              </button>
            </div>
          )}
        </div>

        {data.status === "ai_evaluating" && (
          <div className="rounded-xl border border-blue-200 bg-blue-50/80 px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs text-blue-950">
            <div className="flex items-center gap-2.5 min-w-0">
              <span className="h-2.5 w-2.5 rounded-full bg-blue-500 animate-pulse-dot shrink-0" />
              <div className="min-w-0">
                <p className="font-bold">AI 评价已排队或正在进行，当前展示已发布的评分</p>
                <p className="mt-0.5 text-[11px] text-blue-800">
                  评分任务按顺序执行，完成后本页会自动更新。
                </p>
              </div>
            </div>
            <StatusPill tone="info" dot pulse>
              AI 评价中
            </StatusPill>
          </div>
        )}

        {data.status === "review_missing" && (
          <div className="rounded-xl border border-amber-200 bg-amber-50/85 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs text-amber-950">
            <div className="flex items-start gap-2.5 min-w-0">
              <AlertCircleIcon size={16} className="text-amber-600 mt-0.5 shrink-0" />
              <div className="min-w-0">
                <p className="font-bold">本地评分已定稿，缺少 AI 评语</p>
                <p className="mt-0.5 text-[11px] text-amber-900">
                  可以稍后手动补评语，已定稿的分数会保留。
                </p>
              </div>
            </div>
            <button
              type="button"
              className="btn-coral py-1.5 px-3 text-xs shrink-0"
              onClick={() =>
                command("已排队补写 AI 评语", () =>
                  api(`/activities/${id}/retry-ai`, "POST")
                )
              }
            >
              <RefreshIcon size={13} />
              补 AI 评语
            </button>
          </div>
        )}

        {!evaluation ? (
          <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/70 py-8 text-center">
            <p className="text-sm font-semibold text-ink">尚未生成已发布的评分复盘</p>
            <p className="mt-1 text-xs text-ink-subtle">
              上方点击「重新校准与评分」即可使用当前生效引擎对该活动打分。
            </p>
          </div>
        ) : compareMode && leftVersion && rightVersion ? (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-slate-50 px-3.5 py-2.5 text-xs">
              <span className="font-semibold text-ink">右侧对照版本：</span>
              <select
                aria-label="选择右侧对比版本"
                className="w-full sm:w-auto max-w-full min-w-0 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 sm:py-1 text-base sm:text-xs text-ink focus:border-coral focus:outline-none"
                value={rightVersion.scoring_run_id}
                onChange={(e) => setCompareRightId(e.target.value)}
              >
                {versions
                  .filter((v) => v.scoring_run_id !== leftVersion.scoring_run_id)
                  .map((ver) => (
                    <option key={ver.scoring_run_id} value={ver.scoring_run_id}>
                      {formatVersionOptionLabel(ver)}
                    </option>
                  ))}
              </select>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {[
                { label: "版本 A", ver: leftVersion, other: rightVersion },
                { label: "版本 B", ver: rightVersion, other: leftVersion },
              ].map(({ label, ver, other }) => {
                const ev = ver.evaluation;
                const abilDiff =
                  ev.single_scores.ability_score - other.evaluation.single_scores.ability_score;
                const qualDiff =
                  ev.single_scores.quality_score - other.evaluation.single_scores.quality_score;
                return (
                  <div
                    key={ver.scoring_run_id}
                    className="rounded-2xl border border-slate-200 bg-slate-50/50 p-4 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <span className="text-[11px] font-mono text-ink-subtle">
                          {label} · {formatProviderLabel(ver.ai_provider)}
                          {ver.ai_model ? ` / ${formatLocalModelLabel(ver.ai_model)}` : ""}
                        </span>
                        <p className="text-xs font-mono text-ink-muted">
                          {formatDateTime(ver.created_at)}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {ver.scoring_version && SCORING_VERSION_LABELS[ver.scoring_version] && (
                          <StatusPill tone="info">
                            {SCORING_VERSION_LABELS[ver.scoring_version]}
                          </StatusPill>
                        )}
                        <StatusPill tone={ver.is_current ? "coral" : "neutral"}>
                          {ver.is_current ? "当前生效" : "历史版本"}
                        </StatusPill>
                      </div>
                    </div>

                    {ver.has_own_metrics === false && (
                      <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-900">
                        提示：该历史版本未独立保留旧版特征快照，请勿直接将其分数对应到当前重校准后的曲线。
                      </div>
                    )}

                    <div className="grid grid-cols-2 gap-2.5 font-mono tabular-nums">
                      <div className="rounded-xl bg-white border border-slate-200/80 p-3">
                        <span
                          className={`font-sans text-[11px] font-semibold ${
                            isTrail ? "text-trail" : "text-road"
                          }`}
                        >
                          单次能力分
                        </span>
                        <div className="mt-0.5 flex items-baseline gap-1.5">
                          <strong className="text-2xl text-ink">
                            {ev.single_scores.ability_score.toFixed(1)}
                          </strong>
                          {label === "版本 A" && (
                            <span className="text-[11px] text-ink-subtle">
                              ({formatDelta(abilDiff)})
                            </span>
                          )}
                        </div>
                      </div>
                      <div className="rounded-xl bg-white border border-slate-200/80 p-3">
                        <span className="font-sans text-[11px] text-emerald-700 font-semibold">
                          执行质量分
                        </span>
                        <div className="mt-0.5 flex items-baseline gap-1.5">
                          <strong className="text-2xl text-ink">
                            {ev.single_scores.quality_score.toFixed(1)}
                          </strong>
                          {label === "版本 A" && (
                            <span className="text-[11px] text-ink-subtle">
                              ({formatDelta(qualDiff)})
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    {isTrail && ev.single_scores.itra_score && (
                      <div className="rounded-xl bg-trail-soft/60 border border-trail-border/60 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs font-mono tabular-nums">
                        <span className="font-sans font-semibold text-trail">
                          本场 ITRA 估算
                          {ev.single_scores.itra_score.estimate_method &&
                            `（${ITRA_METHOD_SHORT_LABELS[ev.single_scores.itra_score.estimate_method] ?? ev.single_scores.itra_score.estimate_method}）`}
                        </span>
                        <div className="flex items-center gap-1.5">
                          <strong className="text-ink">
                            {ev.single_scores.itra_score.realized_score}
                          </strong>
                          {ev.single_scores.itra_score.range_low != null &&
                            ev.single_scores.itra_score.range_high != null && (
                              <span className="text-[10px] text-ink-muted">
                                ({ev.single_scores.itra_score.range_low}–
                                {ev.single_scores.itra_score.range_high})
                              </span>
                            )}
                          {label === "版本 A" && other.evaluation.single_scores.itra_score && (
                            <span className="text-[11px] text-ink-subtle">
                              (
                              {ev.single_scores.itra_score.realized_score -
                                other.evaluation.single_scores.itra_score.realized_score >=
                              0
                                ? "+"
                                : ""}
                              {ev.single_scores.itra_score.realized_score -
                                other.evaluation.single_scores.itra_score.realized_score}
                              )
                            </span>
                          )}
                        </div>
                      </div>
                    )}

                    <div className="rounded-xl bg-white border border-slate-200/80 p-3 space-y-1.5">
                      <p className="text-xs font-bold text-ink">{ev.ai_review.headline}</p>
                      <p className="text-xs leading-relaxed text-ink-soft">
                        {ev.ai_review.summary}
                      </p>
                      {ev.overall_scores_update.update_reasoning && (
                        <p className="pt-1.5 border-t border-slate-100 text-[11px] text-ink-muted">
                          演化说明：{ev.overall_scores_update.update_reasoning}
                        </p>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            {/* Left Score & Breakdown */}
            <div className="lg:col-span-5 space-y-4">
              {leftVersion?.has_own_metrics === false && (
                <div className="rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2 text-xs text-amber-900">
                  正在查阅历史评分版本（未独立保存旧校准时序），上方 FIT 曲线仍为最新校准版本。
                </div>
              )}

              <div className="grid grid-cols-2 gap-3">
                <div
                  className={`rounded-xl border p-3.5 ${
                    isTrail
                      ? "bg-trail-soft/75 border-trail-border/60"
                      : "bg-road-soft/75 border-road-border/60"
                  }`}
                >
                  <p
                    className={`text-[11px] font-semibold ${
                      isTrail ? "text-trail" : "text-road"
                    }`}
                  >
                    单次能力表现分
                  </p>
                  <p className="mt-1 text-3xl font-bold text-ink font-mono tabular-nums">
                    {evaluation.single_scores.ability_score.toFixed(1)}
                  </p>
                  <p className="mt-1 text-[11px] text-ink-muted">
                    {isTrail ? "本次越野专项表现（长期同标尺）" : "本次路跑能力表现（长期同标尺）"}
                  </p>
                </div>
                <div className="rounded-xl bg-emerald-50/75 border border-emerald-200/70 p-3.5">
                  <p className="text-[11px] font-semibold text-emerald-700">单次执行质量分</p>
                  <p className="mt-1 text-3xl font-bold text-ink font-mono tabular-nums">
                    {evaluation.single_scores.quality_score.toFixed(1)}
                  </p>
                  <p className="mt-1 text-[11px] text-ink-muted">
                    按训练意图独立评定执行科学度
                  </p>
                </div>
              </div>

              {isTrail && evaluation.single_scores.itra_score && (
                <div className="rounded-xl border border-trail-border/70 bg-trail-soft/55 px-3.5 py-2.5 space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                      <span className="text-[11px] font-semibold text-trail">
                        本场 ITRA 估算
                        {evaluation.single_scores.itra_score.estimate_method &&
                          evaluation.single_scores.itra_score.estimate_method !== "wr_v2" &&
                          `（${ITRA_METHOD_SHORT_LABELS[evaluation.single_scores.itra_score.estimate_method] ?? evaluation.single_scores.itra_score.estimate_method}）`}
                      </span>
                      <strong className="font-mono text-xl font-bold text-ink tabular-nums">
                        {evaluation.single_scores.itra_score.realized_score}
                      </strong>
                      {evaluation.single_scores.itra_score.range_low != null &&
                        evaluation.single_scores.itra_score.range_high != null && (
                          <span
                            className="font-mono text-[11px] text-ink-muted tabular-nums"
                            title="单场盲估参考区间（±8%，反映 ITRA 赛后地形/天气/人群修正系数与手表 GPS 偏差）"
                          >
                            ({evaluation.single_scores.itra_score.range_low}–
                            {evaluation.single_scores.itra_score.range_high})
                          </span>
                        )}
                      {evaluation.single_scores.itra_score.potential_score != null && (
                        <span
                          className="rounded-md bg-white/80 border border-trail-border/60 px-1.5 py-0.5 text-[11px] font-mono text-ink-muted tabular-nums"
                          title="基于本场中低心率强度余量推算的同等全力完赛等效表现分"
                        >
                          同等全力推算 ~{evaluation.single_scores.itra_score.potential_score}
                        </span>
                      )}
                    </div>
                    <StatusPill tone="trail">
                      {evaluation.single_scores.itra_score.category} 组 ·{" "}
                      {evaluation.single_scores.itra_score.itra_points} 积分 ·{" "}
                      {evaluation.single_scores.itra_score.km_effort.toFixed(1)} km-eq
                    </StatusPill>
                  </div>
                  <p className="text-[10px] text-ink-muted">
                    基于距离、爬升与耗时估算（非官方认证成绩）· 口径：
                    {evaluation.single_scores.itra_score.duration_basis === "moving"
                      ? "移动耗时（已排除较长停表休息）"
                      : "总经过时间（贴合越野赛规则）"}
                  </p>
                </div>
              )}

              {/* Symmetric Long-Term Ability Score Impact */}
              <div className="space-y-1.5">
                <p className="text-xs font-semibold text-ink-muted">本次对长期能力总分的影响</p>
                <div
                  className={`grid gap-2.5 ${
                    discProfile === "dual" ? "grid-cols-2" : "grid-cols-1"
                  }`}
                >
                  {discProfile !== "trail_only" && (
                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/75 px-3 py-2.5">
                      <span className="block text-[11px] font-semibold text-road">路跑综合分</span>
                      <div className="mt-0.5 flex items-baseline gap-1.5 font-mono tabular-nums">
                        <strong className="text-lg font-bold text-ink">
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
                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/75 px-3 py-2.5">
                      <span className="block text-[11px] font-semibold text-trail">越野综合分</span>
                      <div className="mt-0.5 flex items-baseline gap-1.5 font-mono tabular-nums">
                        <strong className="text-lg font-bold text-ink">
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
              </div>

              <div className="space-y-2">
                <p className="text-xs font-semibold text-ink-muted">执行质量五项拆解</p>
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
                        <span className="font-mono font-semibold text-ink tabular-nums">{val}</span>
                      </div>
                      <ProgressBar
                        value={val}
                        tone={val >= 85 ? "success" : val >= 70 ? (isTrail ? "trail" : "road") : "warning"}
                        height={6}
                      />
                    </div>
                  );
                })}
              </div>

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
                const shortMap: Record<string, string> = {
                  endurance: "耐力",
                  speed: "速度",
                  aerobic_efficiency: "有氧",
                  running_economy: "跑姿",
                  consistency: "规律",
                  aerobic_base: "底座",
                  climbing: "爬坡",
                  trail_gap_efficiency: "起伏",
                  mountain_endurance: "耐力",
                  downhill_control: "下坡",
                };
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
                const conf =
                  activeDimMode === "trail"
                    ? evaluation.overall_scores_update.trail_confidence
                    : evaluation.overall_scores_update.road_confidence;

                return activeDims ? (
                  <div className="space-y-2 pt-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-ink-muted">
                        {activeDimMode === "trail" ? "越野五维快照" : "路跑五维快照"}
                      </span>
                      <div className="flex items-center gap-1.5">
                        {conf && (
                          <span className="text-[10px] text-ink-subtle">
                            {CONFIDENCE_LABELS[conf] ?? conf}
                          </span>
                        )}
                        {discProfile === "dual" && (
                          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-[10px] font-medium">
                            <button
                              type="button"
                              onClick={() => setDimView("road")}
                              className={`rounded-md px-1.5 py-0.5 transition ${
                                activeDimMode === "road"
                                  ? "bg-white text-road shadow-card font-semibold"
                                  : "text-ink-muted"
                              }`}
                            >
                              路跑
                            </button>
                            <button
                              type="button"
                              onClick={() => setDimView("trail")}
                              className={`rounded-md px-1.5 py-0.5 transition ${
                                activeDimMode === "trail"
                                  ? "bg-white text-trail shadow-card font-semibold"
                                  : "text-ink-muted"
                              }`}
                            >
                              越野
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                    <div className="grid grid-cols-5 gap-1.5">
                      {keys.map((key) => (
                        <div
                          key={key}
                          title={labels[key]}
                          className="rounded-lg border border-slate-100 bg-slate-50 px-1.5 py-1.5 text-center"
                        >
                          <span className="block text-[10px] text-ink-subtle truncate">
                            {shortMap[key] ?? labels[key] ?? key}
                          </span>
                          <span className="font-mono text-xs font-bold text-ink tabular-nums">
                            {(activeDims[key] ?? 0).toFixed(0)}
                          </span>
                        </div>
                      ))}
                    </div>
                    {estimates && (
                      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-2 gap-1.5 text-center">
                        {estimates.map(([label, val]) => (
                          <div key={label} className="rounded-lg bg-slate-50/90 px-2 py-1.5 min-w-0">
                            <span className="block text-[10px] text-ink-subtle truncate">
                              {label}
                            </span>
                            <span className="font-mono text-[11px] font-semibold text-ink tabular-nums tracking-tight whitespace-nowrap">
                              {formatRangeText(val)}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                    {activeDimMode === "trail" && evaluation.overall_scores_update.itra_index && (
                      <div
                        className="rounded-lg border border-trail-border/60 bg-trail-soft/50 px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px]"
                        title={
                          ITRA_SOURCE_LABELS[evaluation.overall_scores_update.itra_index.source] ??
                          evaluation.overall_scores_update.itra_index.source
                        }
                      >
                        <span className="font-semibold text-trail">综合 ITRA 预估</span>
                        <span className="font-mono font-bold text-ink tabular-nums">
                          {evaluation.overall_scores_update.itra_index.score}{" "}
                          <span className="font-normal text-ink-muted">
                            ({evaluation.overall_scores_update.itra_index.range_low}–
                            {evaluation.overall_scores_update.itra_index.range_high})
                          </span>
                        </span>
                      </div>
                    )}
                  </div>
                ) : null;
              })()}
            </div>

            {/* Right Structured Coach Review */}
            <div className="lg:col-span-7 space-y-3.5">
              <div>
                <h3 className="text-lg font-bold text-ink">{evaluation.ai_review.headline}</h3>
                <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">
                  {evaluation.ai_review.summary}
                </p>
              </div>

              {evaluation.overall_scores_update.update_reasoning && (
                <p className="rounded-xl bg-slate-50 px-3.5 py-2.5 text-xs leading-relaxed text-ink-soft border-l-2 border-coral">
                  {evaluation.overall_scores_update.update_reasoning}
                </p>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {evaluation.ai_review.highlights.length > 0 && (
                  <div className="rounded-xl border border-emerald-200/70 bg-emerald-50/50 p-3.5">
                    <p className="flex items-center gap-1.5 text-xs font-bold text-emerald-800">
                      <CheckCircleIcon size={14} />
                      本次亮点
                    </p>
                    <ul className="mt-2 space-y-1.5 text-xs text-emerald-950 leading-relaxed list-disc list-inside">
                      {evaluation.ai_review.highlights.map((item, idx) => (
                        <li key={idx}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {evaluation.ai_review.issues.length > 0 && (
                  <div className="rounded-xl border border-amber-200/80 bg-amber-50/55 p-3.5">
                    <p className="flex items-center gap-1.5 text-xs font-bold text-amber-900">
                      <AlertCircleIcon size={14} />
                      待改进点
                    </p>
                    <ul className="mt-2 space-y-1.5 text-xs text-amber-950 leading-relaxed list-disc list-inside">
                      {evaluation.ai_review.issues.map((item, idx) => (
                        <li key={idx}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="rounded-xl bg-slate-50 p-3.5">
                  <p className="text-[11px] font-bold text-ink">下次训练建议</p>
                  <p className="mt-1 text-xs leading-relaxed text-ink-soft">
                    {evaluation.ai_review.next_workout_suggestion}
                  </p>
                </div>
                <div className="rounded-xl bg-slate-50 p-3.5">
                  <p className="text-[11px] font-bold text-ink">恢复提示</p>
                  <p className="mt-1 text-xs leading-relaxed text-ink-soft">
                    {evaluation.ai_review.recovery_tip}
                  </p>
                </div>
              </div>
            </div>
          </div>
        )}
      </section>

      {/* Band 4: Enriched Per-km Splits (Mobile Cards + Desktop Table, Tail Isolated) */}
      {splits.length > 0 && (
        <section className="surface-card p-4 sm:p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-sm font-bold text-ink">每公里分段明细（Splits）</h2>
                {data.run_subtype === "treadmill_run" && data.treadmill_calibration && (
                  <StatusPill
                    tone={
                      data.treadmill_calibration.mode !== "auto"
                        ? "coral"
                        : data.treadmill_calibration.method === "auto_physio"
                          ? "info"
                          : "neutral"
                    }
                  >
                    {data.treadmill_calibration.mode !== "auto"
                      ? "手动分段校准"
                      : data.treadmill_calibration.method === "auto_physio"
                        ? "生理先验自动纠偏"
                        : "总距等比校准"}
                  </StatusPill>
                )}
              </div>
              <p className="text-xs text-ink-subtle">
                实际配速按本段计时和距离计算。GAP 是按坡度估算的平地等效配速，上坡时通常比实际配速快。
                {(metrics?.splits_version ?? 0) < 2 && " 这条旧记录缺少可恢复的完整分段，实际配速可能偏快。"}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {data.run_subtype === "treadmill_run" &&
                !["conflict", "ignored_short"].includes(data.status) && (
                  <button
                    type="button"
                    onClick={() => setShowTreadmillCal((v) => !v)}
                    className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                      showTreadmillCal
                        ? "border-road bg-road-soft text-road"
                        : "border-slate-200 bg-white text-ink-muted hover:text-ink"
                    }`}
                  >
                    <SlidersIcon size={12} />
                    {showTreadmillCal ? "收起分段校准" : "分段时速校准"}
                  </button>
                )}
              {hasGapCol && (
                <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-[11px] font-medium">
                  <button
                    type="button"
                    onClick={() => setSplitsPaceMode("pace")}
                    className={`rounded-md px-2 py-0.5 transition ${
                      splitsPaceMode === "pace"
                        ? "bg-white text-ink shadow-card font-semibold"
                        : "text-ink-muted"
                    }`}
                  >
                    按实际配速
                  </button>
                  <button
                    type="button"
                    onClick={() => setSplitsPaceMode("gap")}
                    className={`rounded-md px-2 py-0.5 transition ${
                      splitsPaceMode === "gap"
                        ? "bg-white text-trail shadow-card font-semibold"
                        : "text-ink-muted"
                    }`}
                  >
                    按平地等效 GAP
                  </button>
                </div>
              )}
              <span className="font-mono text-xs text-ink-subtle tabular-nums">
                共 {splits.length} 段
              </span>
            </div>
          </div>

          {data.run_subtype === "treadmill_run" && showTreadmillCal && (
            <TreadmillCalibrationPanel
              activityId={id}
              command={command}
              onClose={() => setShowTreadmillCal(false)}
            />
          )}

          {/* Mobile Splits Visual List (< sm, compact with expand toggle for long runs) */}
          <div className="sm:hidden divide-y divide-slate-100">
            {(splitsExpanded ? splits : splits.slice(0, 10)).map((s) => {
              const isPartial = Boolean(s.is_partial || s.distance_m < 980);
              const cmpPace =
                splitsPaceMode === "gap" && hasGapCol ? s.avg_gap_s_km : s.pace_s_km;
              const isFastest = !isPartial && fastestPace != null && cmpPace === fastestPace;
              const isSlowest = !isPartial && slowestPace != null && cmpPace === slowestPace;
              const ratio =
                cmpPace != null && fastestPace && slowestPace && slowestPace > fastestPace
                  ? Math.max(
                      22,
                      Math.min(
                        100,
                        100 - ((cmpPace - fastestPace) / (slowestPace - fastestPace)) * 60
                      )
                    )
                  : 74;
              return (
                <div
                  key={s.km}
                  className={`py-2 space-y-1.5 font-mono tabular-nums ${
                    isPartial ? "opacity-80" : ""
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="text-xs font-bold text-ink">{s.km}K</span>
                      {isPartial && (
                        <span className="rounded bg-slate-200/80 px-1.5 py-0.5 font-sans text-[10px] text-ink-muted">
                          {(s.distance_m / 1000).toFixed(2)}km
                        </span>
                      )}
                      {isFastest && (
                        <span className="rounded bg-emerald-50 px-1.5 py-0.5 font-sans text-[10px] font-semibold text-emerald-700">
                          最快
                        </span>
                      )}
                      {isSlowest && (
                        <span className="rounded bg-amber-50 px-1.5 py-0.5 font-sans text-[10px] font-semibold text-amber-800">
                          最慢
                        </span>
                      )}
                    </div>
                    <div className="flex items-baseline gap-2.5">
                      <strong className="text-sm font-bold text-ink">
                        {cmpPace != null ? `${formatPace(cmpPace)}/km` : "—"}
                      </strong>
                      {s.avg_hr != null && (
                        <span className="text-xs text-coral font-semibold">
                          {Math.round(s.avg_hr)} bpm
                        </span>
                      )}
                    </div>
                  </div>
                  <ProgressBar
                    value={cmpPace == null ? 0 : ratio}
                    tone={
                      isPartial
                        ? "neutral"
                        : isFastest
                          ? "success"
                          : isSlowest
                            ? "warning"
                            : isTrail
                              ? "trail"
                              : "road"
                    }
                    height={5}
                  />
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-ink-subtle">
                    {splitsPaceMode === "gap" && hasGapCol ? (
                      <span>实际 {formatPace(s.pace_s_km)}</span>
                    ) : (
                      s.avg_gap_s_km != null && <span>GAP {formatPace(s.avg_gap_s_km)}</span>
                    )}
                    {s.avg_cadence != null && <span>步频 {Math.round(s.avg_cadence)}</span>}
                    {((s.elevation_gain_m ?? 0) > 0 || (s.elevation_loss_m ?? 0) > 0) && (
                      <span>
                        +{Math.round(s.elevation_gain_m ?? 0)}/-{Math.round(s.elevation_loss_m ?? 0)}m
                      </span>
                    )}
                    {s.avg_power_w != null && <span>{Math.round(s.avg_power_w)}W</span>}
                  </div>
                </div>
              );
            })}
            {splits.length > 10 && (
              <div className="pt-2.5">
                <button
                  type="button"
                  onClick={() => setSplitsExpanded((v) => !v)}
                  className="btn-secondary w-full py-2 text-xs"
                >
                  {splitsExpanded ? "收起分段" : `展开全部 ${splits.length} 段`}
                </button>
              </div>
            )}
          </div>

          <div className="hidden sm:block overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-slate-100 text-ink-subtle font-sans">
                  <th className="py-2 pr-3">分段</th>
                  <th className="py-2 pr-3">距离</th>
                  <th className="py-2 pr-3">实际配速</th>
                  <th className="py-2 pr-3 w-36">
                    {splitsPaceMode === "gap" && hasGapCol ? "GAP 节奏" : "配速节奏"}
                  </th>
                  {hasGapCol && <th className="py-2 pr-3">平地等效 GAP</th>}
                  <th className="py-2 pr-3 text-right">均心率</th>
                  {hasCadenceCol && <th className="py-2 pr-3 text-right">均步频</th>}
                  {hasElevCol && <th className="py-2 pr-3 text-right">爬升 / 下降</th>}
                  {hasPowerCol && <th className="py-2 text-right">均功率</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {splits.map((s) => {
                  const isPartial = Boolean(s.is_partial || s.distance_m < 980);
                  const cmpPace =
                    splitsPaceMode === "gap" && hasGapCol
                      ? s.avg_gap_s_km
                      : s.pace_s_km;
                  const isFastest = !isPartial && fastestPace != null && cmpPace === fastestPace;
                  const isSlowest = !isPartial && slowestPace != null && cmpPace === slowestPace;
                  const ratio =
                    cmpPace != null && fastestPace && slowestPace && slowestPace > fastestPace
                      ? Math.max(
                          22,
                          Math.min(
                            100,
                            100 - ((cmpPace - fastestPace) / (slowestPace - fastestPace)) * 60
                          )
                        )
                      : 74;
                  return (
                    <tr key={s.km} className={isPartial ? "bg-slate-50/70 text-ink-muted" : ""}>
                      <td className="py-2 pr-3 font-semibold text-ink whitespace-nowrap">
                        KM {s.km}
                        {isPartial && (
                          <span className="ml-1.5 rounded bg-slate-200/80 px-1.5 py-0.5 font-sans text-[10px] text-ink-muted">
                            尾段
                          </span>
                        )}
                        {isFastest && (
                          <span className="ml-1.5 rounded bg-emerald-50 px-1.5 py-0.5 font-sans text-[10px] text-emerald-700">
                            最快
                          </span>
                        )}
                        {isSlowest && (
                          <span className="ml-1.5 rounded bg-amber-50 px-1.5 py-0.5 font-sans text-[10px] text-amber-800">
                            最慢
                          </span>
                        )}
                      </td>
                      <td className="py-2 pr-3 text-ink-muted">
                        {(s.distance_m / 1000).toFixed(2)} km
                      </td>
                      <td className="py-2 pr-3 font-semibold text-ink">
                        {formatPace(s.pace_s_km)}/km
                      </td>
                      <td className="py-2 pr-3">
                        <ProgressBar
                          value={cmpPace == null ? 0 : ratio}
                          tone={
                            isPartial
                              ? "neutral"
                              : isFastest
                                ? "success"
                                : isSlowest
                                  ? "warning"
                                  : isTrail
                                    ? "trail"
                                    : "road"
                          }
                          height={6}
                        />
                      </td>
                      {hasGapCol && (
                        <td className="py-2 pr-3 text-ink-muted">
                          {s.avg_gap_s_km != null ? `${formatPace(s.avg_gap_s_km)}/km` : "—"}
                        </td>
                      )}
                      <td className="py-2 pr-3 text-right text-ink-muted">
                        {s.avg_hr != null ? `${Math.round(s.avg_hr)} bpm` : "—"}
                      </td>
                      {hasCadenceCol && (
                        <td className="py-2 pr-3 text-right text-ink-muted">
                          {s.avg_cadence != null ? `${Math.round(s.avg_cadence)} spm` : "—"}
                        </td>
                      )}
                      {hasElevCol && (
                        <td className="py-2 pr-3 text-right text-ink-muted whitespace-nowrap">
                          +{Math.round(s.elevation_gain_m ?? 0)} / -{Math.round(s.elevation_loss_m ?? 0)} m
                        </td>
                      )}
                      {hasPowerCol && (
                        <td className="py-2 text-right text-ink-muted">
                          {s.avg_power_w != null ? `${Math.round(s.avg_power_w)} W` : "—"}
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Band 5: Complete Objective Physiology & Sensor Breakdown */}
      {metrics && (
        <section className="grid grid-cols-1 lg:grid-cols-12 gap-5">
          {/* Aerobic + HR Zones */}
          <article className="surface-card lg:col-span-6 p-4 sm:p-5 space-y-4 min-w-0">
            <h2 className="text-sm font-bold text-ink">有氧效率与心率区间</h2>
            {aerobicCards.length > 0 && (
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                {aerobicCards.map(([k, v]) => (
                  <div key={k} className="rounded-xl bg-slate-50 px-3 py-2">
                    <span className="block text-[10px] text-ink-subtle">{k}</span>
                    <strong className="mt-0.5 block font-mono text-xs text-ink tabular-nums">
                      {v}
                    </strong>
                  </div>
                ))}
              </div>
            )}

            {zones && totalZoneSec > 0 ? (
              <div className="space-y-2 pt-2 border-t border-slate-100">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-ink-muted">心率区间 Z1 – Z5</span>
                  <span className="font-mono text-[11px] text-ink-subtle">
                    有效时长 {formatDuration(totalZoneSec)}
                  </span>
                </div>
                {zones.map((sec, idx) => {
                  const pct = (sec / totalZoneSec) * 100;
                  const meta = ZONE_META[idx];
                  return (
                    <div key={meta.label} className="flex items-center gap-2 sm:gap-3 text-xs">
                      <span
                        className={`w-14 sm:w-16 shrink-0 rounded-md px-1.5 sm:px-2 py-0.5 text-center font-mono text-[11px] font-semibold ${meta.bg}`}
                      >
                        {meta.label} {meta.name}
                      </span>
                      <div className="flex-1 overflow-hidden rounded-full bg-slate-100">
                        <svg
                          viewBox="0 0 100 9"
                          preserveAspectRatio="none"
                          className="block w-full"
                          height={9}
                          aria-hidden="true"
                        >
                          <rect
                            x={0}
                            y={0}
                            width={Math.max(pct > 0 ? 1.5 : 0, pct)}
                            height={9}
                            rx={4.5}
                            fill={meta.fill}
                          />
                        </svg>
                      </div>
                      <span className="w-[96px] sm:w-28 shrink-0 text-right font-mono text-[11px] text-ink-muted tabular-nums whitespace-nowrap">
                        {formatDuration(sec)} ({pct.toFixed(0)}%)
                      </span>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="text-xs text-ink-subtle pt-2 border-t border-slate-100">
                本次跑步未记录有效心率数据。
              </p>
            )}
          </article>

          {/* Power, Running Form & Trail Terrain */}
          <article className="surface-card lg:col-span-6 p-4 sm:p-5 space-y-4 min-w-0">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-bold text-ink">功率、跑姿动力学与地形</h2>
              {metrics.device_product && (
                <span className="font-mono text-[11px] text-ink-subtle">
                  {metrics.device_product.toUpperCase()}
                </span>
              )}
            </div>

            {formCards.length > 0 ? (
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                {formCards.map(([k, v]) => (
                  <div key={k} className="rounded-xl bg-slate-50 px-3 py-2">
                    <span className="block text-[10px] text-ink-subtle">{k}</span>
                    <strong className="mt-0.5 block font-mono text-xs text-ink tabular-nums">
                      {v}
                    </strong>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-ink-subtle">本次跑步未采集到步频、功率或地形动力学指标。</p>
            )}

            {metrics.terrain_pace_s_km &&
              (metrics.terrain_pace_s_km.uphill != null ||
                metrics.terrain_pace_s_km.flat != null ||
                metrics.terrain_pace_s_km.downhill != null) && (
                <div className="pt-2 border-t border-slate-100 space-y-2">
                  <p className="text-xs font-semibold text-ink-muted">三地形均配速（坡度分段）</p>
                  <div className="grid grid-cols-3 gap-2 font-mono tabular-nums">
                    <div className="rounded-xl border border-amber-200/70 bg-amber-50/55 px-3 py-2">
                      <span className="block font-sans text-[10px] font-semibold text-amber-800">
                        上坡（&gt;+3%）
                      </span>
                      <strong className="mt-0.5 block text-xs text-ink">
                        {metrics.terrain_pace_s_km.uphill != null
                          ? `${formatPace(metrics.terrain_pace_s_km.uphill)}/km`
                          : "—"}
                      </strong>
                    </div>
                    <div className="rounded-xl border border-road-border/60 bg-road-soft/50 px-3 py-2">
                      <span className="block font-sans text-[10px] font-semibold text-road">
                        平路（±3%）
                      </span>
                      <strong className="mt-0.5 block text-xs text-ink">
                        {metrics.terrain_pace_s_km.flat != null
                          ? `${formatPace(metrics.terrain_pace_s_km.flat)}/km`
                          : "—"}
                      </strong>
                    </div>
                    <div className="rounded-xl border border-trail-border/60 bg-trail-soft/50 px-3 py-2">
                      <span className="block font-sans text-[10px] font-semibold text-trail">
                        下坡（&lt;-3%）
                      </span>
                      <strong className="mt-0.5 block text-xs text-ink">
                        {metrics.terrain_pace_s_km.downhill != null
                          ? `${formatPace(metrics.terrain_pace_s_km.downhill)}/km`
                          : "—"}
                      </strong>
                    </div>
                  </div>
                </div>
              )}

            {metrics.segments && metrics.segments.length > 0 && (
              <div className="pt-2 border-t border-slate-100">
                <p className="text-xs font-semibold text-ink-muted mb-2">自动切分训练阶段</p>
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
                <p className="text-[11px] font-semibold text-ink-subtle mb-1.5">
                  本次未采集的传感器指标（不影响评分）
                </p>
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
          </article>
        </section>
      )}

      {/* Band 6: Collapsible Calibration Record */}
      <details className="surface-card px-4 sm:px-5 py-3.5 sm:py-4">
        <summary className="cursor-pointer flex flex-wrap items-center justify-between gap-2 text-sm font-bold text-ink">
          <span>
            数据校准记录（
            {data.calibration_log.filter((s) => s.applied).length > 0
              ? `已修正 ${data.calibration_log.filter((s) => s.applied).length} 项`
              : "全部校验通过"}
            ）
          </span>
          <StatusPill tone={gradeTone(data.data_quality_grade)}>
            数据质量 {data.data_quality_grade}
          </StatusPill>
        </summary>

        <div className="mt-4 space-y-3">
          {subtypeHint && (
            <div className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
              <AlertCircleIcon size={15} className="mt-0.5 text-amber-600" />
              <span>
                检测到疑似子类型误标：{SUBTYPE_HINT_LABELS[subtypeHint] ?? subtypeHint}
              </span>
            </div>
          )}

          <ol className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {data.calibration_log.map((step, idx) => (
              <li
                key={step.step}
                className="rounded-xl border border-slate-100 bg-slate-50/70 p-3.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-bold text-ink">
                    {idx + 1}. {CALIBRATION_STEP_LABELS[step.step] ?? step.step}
                  </span>
                  <StatusPill tone={step.applied ? "warning" : "success"}>
                    {step.applied ? "已修正" : "通过"}
                  </StatusPill>
                </div>
                <p className="mt-1.5 text-xs text-ink-muted">
                  {SUBTYPE_HINT_LABELS[step.detail] ?? step.detail}
                </p>
                {step.affected_ratio != null && step.applied && (
                  <p className="mt-1 font-mono text-[11px] text-ink-subtle">
                    影响比例 {(step.affected_ratio * 100).toFixed(1)}%
                  </p>
                )}
              </li>
            ))}
          </ol>
        </div>
      </details>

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
