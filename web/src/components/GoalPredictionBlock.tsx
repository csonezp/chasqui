import { type GoalPrediction } from "../api";
import { ProgressBar, StatusPill, type Tone } from "./UiPrimitives";

function targetTone(status: GoalPrediction["target_status"]): Tone {
  switch (status) {
    case "achievable":
    case "on_track":
      return "success";
    case "stretch":
      return "info";
    case "challenging":
      return "warning";
    case "ambitious":
      return "danger";
    default:
      return "neutral";
  }
}

function readinessTone(level: GoalPrediction["readiness_level"]): Tone {
  switch (level) {
    case "high":
      return "success";
    case "moderate":
      return "info";
    default:
      return "warning";
  }
}

export function GoalPredictionBlock({
  prediction,
  target,
  hasAbility = true,
  compact = false,
}: {
  prediction?: GoalPrediction | null;
  target?: string;
  hasAbility?: boolean;
  compact?: boolean;
}) {
  const trimmedTarget = (target ?? "").trim();
  const hasTarget = trimmedTarget.length > 0;
  const isTrail = prediction?.type === "trail";
  const hasItra = Boolean(isTrail && prediction?.expected_itra_score != null);

  return (
    <div className={compact ? "space-y-2" : "space-y-2.5"}>
      {/* 1. Primary Hero: Race Target & Feasibility Verdict */}
      {hasTarget && (
        <div
          className={`rounded-xl border border-coral-border bg-coral-soft ${
            compact ? "px-3 py-2" : "px-3.5 py-2.5"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-x-2.5 gap-y-1">
            <div className="min-w-0">
              <span className="block text-[11px] font-semibold text-coral">
                目标成绩
              </span>
              <span
                className={`block font-mono font-extrabold tracking-tight tabular-nums text-ink leading-tight break-all ${
                  compact ? "text-lg" : "text-xl"
                }`}
              >
                {trimmedTarget}
              </span>
            </div>
            {prediction?.target_status_label_zh && (
              <StatusPill
                tone={targetTone(prediction.target_status)}
                className="shrink-0"
              >
                {prediction.target_status_label_zh}
              </StatusPill>
            )}
          </div>
          {prediction?.target_gap_label_zh && (
            <p className="mt-1 text-xs font-semibold text-ink-muted">
              {prediction.target_gap_label_zh}
            </p>
          )}
        </div>
      )}

      {/* 2. Supporting Live Prediction + Readiness (or cold-start fallback) */}
      {!prediction ? (
        <div className="rounded-lg border border-dashed border-slate-200/90 bg-white/70 px-3 py-2 text-[11px] text-ink-subtle">
          {!hasAbility
            ? "完成首次跑步评分后，系统将按当前能力实时测算完赛预估。"
            : "填写有效赛事距离（≥ 1 km）后自动实时测算完赛区间与准备度。"}
        </div>
      ) : (
        <div
          className={`rounded-xl border border-slate-200/80 bg-white/95 ${
            compact ? "p-2.5 space-y-2" : "p-3 space-y-2.5"
          }`}
        >
          {/* Live Predicted Finish Range + Pace (+ ITRA for trail) */}
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1.5">
            <div className="min-w-0">
              <span className="block text-[11px] font-medium text-ink-subtle">
                当前能力实时预估
              </span>
              <span
                className={`font-mono font-bold tabular-nums text-ink ${
                  hasTarget
                    ? compact
                      ? "text-sm"
                      : "text-[15px]"
                    : compact
                      ? "text-base"
                      : "text-lg font-extrabold"
                }`}
              >
                {prediction.estimated_range}
              </span>
            </div>
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <div>
                <span className="block text-[10px] text-ink-subtle">预估均配速</span>
                <span className="font-mono text-xs font-semibold tabular-nums text-ink-muted">
                  {prediction.avg_pace_fmt}
                </span>
              </div>
              {hasItra && (
                <div>
                  <span className="block text-[10px] text-ink-subtle">预计 ITRA</span>
                  <span className="font-mono text-xs font-bold tabular-nums text-trail">
                    {prediction.expected_itra_score} 分
                  </span>
                </div>
              )}
            </div>
          </div>

          {/* 3. Tertiary Footer: Readiness Progress & Diagnosis */}
          <div className="space-y-1 border-t border-slate-100 pt-2">
            <div className="flex items-center justify-between gap-2 text-[11px]">
              <span className="text-ink-subtle">当前备赛准备度</span>
              <span className="font-mono font-semibold tabular-nums text-ink">
                {prediction.readiness_pct}%
              </span>
            </div>
            <ProgressBar
              value={prediction.readiness_pct}
              max={100}
              tone={readinessTone(prediction.readiness_level)}
              height={5}
            />
            <p className="text-[11px] leading-relaxed text-ink-subtle">
              {prediction.readiness_note}
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
