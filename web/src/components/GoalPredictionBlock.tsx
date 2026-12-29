import { formatRangeText, type GoalPrediction } from "../api";
import { ProgressBar, type Tone } from "./UiPrimitives";

const TARGET_BADGE_STYLES: Record<
  NonNullable<GoalPrediction["target_status"]>,
  string
> = {
  achievable: "bg-emerald-50/70 text-emerald-700 border-emerald-200/70",
  on_track: "bg-teal-50/70 text-teal-700 border-teal-200/70",
  stretch: "bg-sky-50/75 text-sky-700 border-sky-200/75",
  challenging: "bg-amber-50/75 text-amber-700 border-amber-200/75",
  ambitious: "bg-rose-50/75 text-rose-700 border-rose-200/75",
};

function readinessTone(level: GoalPrediction["readiness_level"]): Tone {
  switch (level) {
    case "high":
      return "trail";
    case "moderate":
      return "road";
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
  const statusStyle = prediction?.target_status
    ? TARGET_BADGE_STYLES[prediction.target_status]
    : "bg-slate-100/80 text-slate-600 border-slate-200/80";

  if (!prediction && !hasTarget) {
    return (
      <div className="rounded-xl border border-dashed border-slate-200/90 bg-white/80 px-3 py-2 text-[11px] text-ink-subtle">
        {!hasAbility
          ? "完成首次跑步评分后，系统将按当前能力实时测算完赛预估。"
          : "填写有效赛事距离（≥ 1 km）后自动实时测算完赛区间与准备度。"}
      </div>
    );
  }

  return (
    <div
      className={`rounded-xl border border-slate-200/80 bg-white ${
        compact ? "p-2.5 space-y-2" : "p-3.5 space-y-2.5"
      }`}
    >
      {/* 1. Primary Hero: Race Target on clean white surface + soft semantic verdict tag */}
      {hasTarget && (
        <div>
          <div className="flex flex-wrap items-start justify-between gap-x-2.5 gap-y-1">
            <div className="min-w-0">
              <span className="block text-[11px] font-medium text-ink-subtle">
                目标成绩
              </span>
              <span
                className={`mt-0.5 block font-mono font-extrabold tracking-tight tabular-nums text-ink leading-tight break-all ${
                  compact ? "text-lg" : "text-xl"
                }`}
              >
                {trimmedTarget}
              </span>
            </div>
            {prediction?.target_status_label_zh && (
              <span
                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-medium whitespace-nowrap shrink-0 ${statusStyle}`}
              >
                {prediction.target_status_label_zh}
              </span>
            )}
          </div>
          {prediction?.target_gap_label_zh && (
            <p className="mt-1 text-xs text-ink-muted">
              {prediction.target_gap_label_zh}
            </p>
          )}
        </div>
      )}

      {/* 2. Live Prediction + Readiness (or cold-start hint below target) */}
      {!prediction ? (
        <div className="border-t border-slate-100 pt-2 text-[11px] text-ink-subtle">
          {!hasAbility
            ? "完成首次跑步评分后，系统将按当前能力实时测算完赛预估。"
            : "填写有效赛事距离（≥ 1 km）后自动实时测算完赛区间与准备度。"}
        </div>
      ) : (
        <>
          <div
            className={`flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1.5 ${
              hasTarget ? "border-t border-slate-100 pt-2.5" : ""
            }`}
          >
            <div className="min-w-0">
              <span className="block text-[11px] font-medium text-ink-subtle">
                当前能力实时预估
              </span>
              <span
                className={`font-mono tabular-nums text-ink ${
                  hasTarget
                    ? compact
                      ? "text-sm font-bold"
                      : "text-[15px] font-bold"
                    : compact
                      ? "text-base font-extrabold"
                      : "text-lg font-extrabold"
                }`}
              >
                {formatRangeText(prediction.estimated_range)}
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
        </>
      )}
    </div>
  );
}
