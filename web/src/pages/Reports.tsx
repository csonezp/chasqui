import { useEffect, useState } from "react";
import {
  api,
  type Command,
  formatDateTime,
  formatDelta,
  formatDuration,
  formatNum,
  type PeriodicReportDetail,
  type PeriodicReportSummary,
  PROVIDER_META,
  type ProviderName,
  REPORT_TYPE_LABELS,
  STATES,
  SUBTYPE_LABELS,
  useData,
} from "../api";
import {
  AlertCircleIcon,
  ArrowLeftIcon,
  CalendarIcon,
  CheckCircleIcon,
  ChevronRightIcon,
  ExternalLinkIcon,
  FileTextIcon,
  PlusIcon,
  RefreshIcon,
  SendIcon,
  SparklesIcon,
} from "../components/Icons";
import { MarkdownView } from "../components/MarkdownView";
import {
  BottomSheet,
  EmptyState,
  StatusPill,
  statusTone,
  subtypeTone,
  ToggleSwitch,
} from "../components/UiPrimitives";

export default function Reports({
  selectedReportId,
  command,
  onSelectReport,
  onBackToList,
  onOpenActivity,
}: {
  selectedReportId: string;
  command: Command;
  onSelectReport: (reportId: string, replace?: boolean) => void;
  onBackToList: () => void;
  onOpenActivity: (activityId: string) => void;
}) {
  const [filterType, setFilterType] = useState<"" | "weekly" | "monthly" | "baseline">("");
  const [showGenModal, setShowGenModal] = useState(false);
  const [genType, setGenType] = useState<"weekly" | "monthly">("weekly");
  const [genDate, setGenDate] = useState("");
  const [genNotify, setGenNotify] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [awaitingNewFromId, setAwaitingNewFromId] = useState<string | null>(null);

  const listQuery = useData<PeriodicReportSummary[]>(
    filterType ? `/reports?report_type=${filterType}` : "/reports",
    4000
  );
  const items = listQuery.data ?? [];
  // Desktop split view previews items[0] without mutating URL history; mobile master-detail uses explicit selection.
  const activeId = selectedReportId || items[0]?.report_id || "";
  const hasExplicitSelection = Boolean(selectedReportId);
  const detailQuery = useData<PeriodicReportDetail>(
    activeId ? `/reports/${encodeURIComponent(activeId)}` : "/reports",
    4000,
    Boolean(activeId)
  );
  const report = activeId ? detailQuery.data : undefined;

  useEffect(() => {
    if (
      awaitingNewFromId !== null &&
      items[0]?.report_id &&
      items[0].report_id !== awaitingNewFromId
    ) {
      setAwaitingNewFromId(null);
      onSelectReport(items[0].report_id, hasExplicitSelection);
    }
  }, [items, onSelectReport, awaitingNewFromId, hasExplicitSelection]);

  async function submitGenerate() {
    setSubmitting(true);
    const prevTop = items[0]?.report_id ?? "";
    try {
      const ok = await command(
        `已提交${genType === "weekly" ? "周报" : "月报"}生成任务（独立报告队列，不阻塞同步）`,
        () =>
          api("/reports/generate", "POST", {
            report_type: genType,
            target_date: genDate || null,
            notify: genNotify,
          })
      );
      if (ok) {
        setAwaitingNewFromId(prevTop);
        setShowGenModal(false);
      }
    } finally {
      setSubmitting(false);
    }
  }

  const stats = report?.summary_metrics;
  const seiler = stats?.seiler_80_20;

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Header Bar (Hidden on mobile when reading a single report for immersive reading) */}
      <section
        className={`surface-card p-4 sm:p-5 flex-wrap items-center justify-between gap-3.5 ${
          hasExplicitSelection ? "hidden lg:flex" : "flex"
        }`}
      >
        <div className="flex items-center gap-3 min-w-0">
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-coral-soft text-coral">
            <FileTextIcon size={19} />
          </span>
          <div className="min-w-0">
            <h1 className="text-base font-bold text-ink">周期训练复盘归档</h1>
            <p className="text-xs text-ink-subtle mt-0.5 leading-relaxed">
              客观统计快照与 AI / 本地算法解读解耦落盘；同一周期重新生成保留修订版本，绝不静默覆盖历史报告
            </p>
          </div>
        </div>

        <button
          type="button"
          className="btn-coral w-full sm:w-auto"
          onClick={() => setShowGenModal(true)}
        >
          <PlusIcon size={15} />
          手动生成周期报告
        </button>
      </section>

      {/* Main Master-Detail (Mobile: 2-screen push; Desktop >= lg: side-by-side split) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 sm:gap-5 items-start">
        {/* Archive List Pane */}
        <aside
          className={`surface-card lg:col-span-4 overflow-hidden ${
            hasExplicitSelection ? "hidden lg:block" : "block"
          }`}
        >
          <div className="border-b border-slate-100 px-3.5 sm:px-4 py-3 flex items-center justify-between gap-2">
            <div className="inline-flex rounded-xl bg-slate-100 p-0.5 text-xs font-medium">
              {(
                [
                  ["", "全部"],
                  ["weekly", "周报"],
                  ["monthly", "月报"],
                  ["baseline", "基线"],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setFilterType(key)}
                  className={`rounded-lg px-2.5 py-1.5 sm:py-1 transition ${
                    filterType === key
                      ? "bg-white text-ink shadow-card font-semibold"
                      : "text-ink-muted hover:text-ink"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            <span className="font-mono text-[11px] text-ink-subtle tabular-nums shrink-0">
              {items.length} 份
            </span>
          </div>

          <div className="lg:max-h-[680px] lg:overflow-y-auto thin-scroll p-3 space-y-2">
            {items.length === 0 ? (
              <EmptyState
                icon={<FileTextIcon size={20} />}
                title="暂无周期复盘报告"
                description="点击「手动生成周期报告」即刻汇总任意自然周或自然月训练情况。"
              />
            ) : (
              items.map((item) => {
                const selected = item.report_id === activeId;
                return (
                  <button
                    key={item.report_id}
                    type="button"
                    onClick={() => onSelectReport(item.report_id, hasExplicitSelection)}
                    className={`group w-full rounded-xl border p-3.5 text-left transition active:scale-[0.99] ${
                      selected
                        ? "border-slate-200 bg-white lg:border-coral/50 lg:bg-coral-soft/45 shadow-card"
                        : "border-slate-100 lg:border-transparent bg-white hover:border-slate-200 hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <StatusPill
                          tone={
                            item.report_type === "weekly"
                              ? "road"
                              : item.report_type === "monthly"
                                ? "trail"
                                : "coral"
                          }
                        >
                          {REPORT_TYPE_LABELS[item.report_type] ?? item.report_type}
                        </StatusPill>
                        {item.period_key !== (REPORT_TYPE_LABELS[item.report_type] ?? item.report_type) && (
                          <span className="font-mono text-xs font-bold text-ink truncate">
                            {item.period_key}
                          </span>
                        )}
                        {item.revision > 1 && (
                          <span className="rounded bg-slate-200/80 px-1.5 py-0.2 font-mono text-[10px] font-semibold text-ink-muted">
                            v{item.revision}
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <StatusPill tone={statusTone(item.status)} dot>
                          {STATES[item.status] ?? item.status}
                        </StatusPill>
                        <ChevronRightIcon
                          size={15}
                          className="lg:hidden text-slate-300 group-hover:text-coral"
                        />
                      </div>
                    </div>

                    <p className="mt-2 text-sm lg:text-xs font-semibold text-ink line-clamp-2 leading-snug">
                      {item.headline}
                    </p>

                    <div className="mt-2 flex flex-wrap items-center justify-between gap-1 font-mono text-[11px] text-ink-subtle tabular-nums">
                      <span>
                        {item.total_distance_km != null
                          ? `${item.total_distance_km.toFixed(1)} km · ${item.run_count ?? 0} 次`
                          : formatDateTime(item.created_at).slice(0, 10)}
                      </span>
                      <span>
                        {item.ai_provider && item.ai_provider !== "none"
                          ? item.ai_provider
                          : "休整期"}
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </aside>

        {/* Report Reader Pane */}
        <article
          className={`surface-card lg:col-span-8 p-4 sm:p-6 space-y-5 ${
            hasExplicitSelection ? "block" : "hidden lg:block"
          }`}
        >
          {/* Tablet back button (md..lg where mobile header is hidden but list is still single-col) */}
          {hasExplicitSelection && (
            <button
              type="button"
              onClick={onBackToList}
              className="hidden md:inline-flex lg:hidden items-center gap-1.5 text-xs font-semibold text-ink-muted hover:text-coral transition"
            >
              <ArrowLeftIcon size={14} />
              返回周期复盘列表
            </button>
          )}

          {!report ? (
            <EmptyState
              icon={<SparklesIcon size={20} />}
              title={
                detailQuery.isLoading && activeId
                  ? "正在加载周期复盘详情…"
                  : "选择或生成一份周期训练复盘"
              }
              description="支持本地专业算法零成本生成，或在系统设置中为周报/月报单独指定深度 AI 推理模型。"
              action={
                !activeId ? (
                  <button
                    type="button"
                    className="btn-coral"
                    onClick={() => setShowGenModal(true)}
                  >
                    <PlusIcon size={15} />
                    立即生成周报 / 月报
                  </button>
                ) : undefined
              }
            />
          ) : (
            <>
              {/* Report Meta Header */}
              <div className="border-b border-slate-100 pb-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                    <StatusPill
                      tone={
                        report.report_type === "weekly"
                          ? "road"
                          : report.report_type === "monthly"
                            ? "trail"
                            : "coral"
                      }
                    >
                      {REPORT_TYPE_LABELS[report.report_type] ?? report.report_type}
                    </StatusPill>
                    {report.period_key !== (REPORT_TYPE_LABELS[report.report_type] ?? report.report_type) && (
                      <span className="font-mono text-xs font-bold text-ink">
                        {report.period_key}
                      </span>
                    )}
                    <span className="font-mono text-xs text-ink-subtle">
                      {report.period_start} ～ {report.period_end}
                    </span>
                    {report.is_partial && <StatusPill tone="warning">进行中周期</StatusPill>}
                    <StatusPill tone={statusTone(report.status)} dot>
                      {STATES[report.status] ?? report.status}
                    </StatusPill>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {report.revisions && report.revisions.length > 1 && (
                      <select
                        aria-label="切换周期修订版本"
                        className="max-w-full min-w-0 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 sm:py-1 text-base sm:text-xs text-ink focus:border-coral focus:outline-none"
                        value={report.report_id}
                        onChange={(e) => onSelectReport(e.target.value, true)}
                      >
                        {report.revisions.map((rev) => (
                          <option key={rev.report_id} value={rev.report_id}>
                            第 {rev.revision} 版 · {rev.ai_provider || "none"} ·{" "}
                            {formatDateTime(rev.created_at).slice(5, 16)}
                          </option>
                        ))}
                      </select>
                    )}

                    <button
                      type="button"
                      className="btn-secondary min-h-[36px] sm:min-h-0 py-1.5 px-3 text-xs"
                      disabled={report.status !== "ready"}
                      onClick={() =>
                        command("周期报告卡片已加入飞书发件箱", () =>
                          api(`/reports/${encodeURIComponent(report.report_id)}/resend`, "POST")
                        )
                      }
                    >
                      <SendIcon size={13} />
                      推送至飞书
                    </button>
                  </div>
                </div>

                <h2 className="text-lg sm:text-xl font-bold tracking-tight text-ink">
                  {report.headline}
                </h2>
                <p className="font-mono text-[11px] text-ink-subtle">
                  生成引擎：
                  {report.ai_provider in PROVIDER_META
                    ? PROVIDER_META[report.ai_provider as ProviderName].label
                    : report.ai_provider || "无（空周期跳过）"}
                  {report.ai_model ? ` · ${report.ai_model}` : ""} · 更新于{" "}
                  {formatDateTime(report.updated_at)}
                </p>
              </div>

              {/* Decoupled Interpretation Failure Alert with Standalone Retry */}
              {report.status === "interpretation_failed" && (
                <div className="rounded-2xl border border-amber-200 bg-amber-50/90 p-4 flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-start gap-2.5">
                    <AlertCircleIcon size={18} className="mt-0.5 text-amber-600 shrink-0" />
                    <div className="text-xs text-amber-950 space-y-1">
                      <p className="font-bold">
                        AI 解读生成未成功，但本周期的客观统计快照已完整保留可读
                      </p>
                      <p className="text-amber-900">
                        失败原因：{report.last_error || "模型调用超时或校验失败"}。点击右侧按钮将沿用原锁定引擎单独重试解读，不重复重算单次活动。
                      </p>
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn-coral py-1.5 px-3.5 text-xs shrink-0 w-full sm:w-auto"
                    onClick={() =>
                      command("已提交报告解读单独重试任务", () =>
                        api(
                          `/reports/${encodeURIComponent(report.report_id)}/retry-interpretation`,
                          "POST",
                          { notify: false }
                        )
                      )
                    }
                  >
                    <RefreshIcon size={13} />
                    单独重试解读
                  </button>
                </div>
              )}

              {/* Objective Period KPI Cards + Seiler 80/20 Intensity Bar */}
              {stats && (
                <div className="space-y-4">
                  <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5 font-mono tabular-nums">
                    <div className="col-span-2 sm:col-span-1 rounded-xl border border-slate-200/80 bg-slate-50/70 p-3">
                      <span className="font-sans text-[10px] text-ink-subtle">周期跑量</span>
                      <div className="mt-0.5 flex items-baseline justify-between sm:block">
                        <strong className="block text-lg sm:text-base text-ink">
                          {stats.total_distance_km.toFixed(1)} km
                        </strong>
                        {stats.volume_change_pct != null && (
                          <span
                            className={`text-[11px] font-semibold ${
                              stats.volume_change_pct >= 0 ? "text-emerald-700" : "text-amber-700"
                            }`}
                          >
                            环比 {stats.volume_change_pct >= 0 ? "+" : ""}
                            {stats.volume_change_pct.toFixed(1)}%
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3">
                      <span className="font-sans text-[10px] text-ink-subtle">累计爬升</span>
                      <strong className="mt-0.5 block text-base text-ink">
                        +{Math.round(stats.total_elevation_gain_m)} m
                      </strong>
                      <span className="text-[11px] text-ink-subtle">
                        时长 {formatDuration(stats.total_duration_s)}
                      </span>
                    </div>

                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3">
                      <span className="font-sans text-[10px] text-ink-subtle">有效训练</span>
                      <strong className="mt-0.5 block text-base text-ink">
                        {stats.run_count} 次
                      </strong>
                      <span className="text-[11px] text-ink-subtle">
                        已评分 {stats.scored_count} 次
                      </span>
                    </div>

                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3">
                      <span className="font-sans text-[10px] text-ink-subtle">均 EF / 解耦</span>
                      <strong className="mt-0.5 block text-base text-ink">
                        {formatNum(stats.avg_ef, 2)}
                      </strong>
                      <span className="text-[11px] text-ink-subtle">
                        解耦 {formatNum(stats.avg_decoupling_pct, 1, "%")}
                      </span>
                    </div>

                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3">
                      <span className="font-sans text-[10px] text-ink-subtle">能力变化</span>
                      {stats.discipline_profile === "road_only" ? (
                        <strong className="mt-0.5 block text-base text-road">
                          路跑 {stats.road_delta != null ? formatDelta(stats.road_delta) : "—"}
                        </strong>
                      ) : stats.discipline_profile === "trail_only" ? (
                        <strong className="mt-0.5 block text-base text-trail">
                          越野 {stats.trail_delta != null ? formatDelta(stats.trail_delta) : "—"}
                        </strong>
                      ) : (
                        <div className="mt-1 space-y-0.5 text-xs font-bold">
                          <div className="flex items-center justify-between gap-1">
                            <span className="font-sans text-road">路跑</span>
                            <span className="text-ink">
                              {stats.road_delta != null ? formatDelta(stats.road_delta) : "—"}
                            </span>
                          </div>
                          <div className="flex items-center justify-between gap-1">
                            <span className="font-sans text-trail">越野</span>
                            <span className="text-ink">
                              {stats.trail_delta != null ? formatDelta(stats.trail_delta) : "—"}
                            </span>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Period Subtype Composition Strip */}
                  {(() => {
                    const entries = Object.entries(stats.subtype_breakdown || {}).filter(
                      ([, v]) => v.count > 0
                    );
                    if (entries.length === 0) return null;
                    const totalDist = entries.reduce((sum, [, v]) => sum + v.distance_km, 0);
                    const totalRuns = entries.reduce((sum, [, v]) => sum + v.count, 0);
                    const SUBTYPE_COLORS: Record<string, { fill: string; dot: string }> = {
                      road_run: { fill: "#2563EB", dot: "bg-road" },
                      trail_run: { fill: "#0D9488", dot: "bg-trail" },
                      track_run: { fill: "#6366F1", dot: "bg-indigo-500" },
                      treadmill_run: { fill: "#94A3B8", dot: "bg-slate-400" },
                      other_run: { fill: "#64748B", dot: "bg-slate-500" },
                    };
                    let cursor = 0;
                    const bars = entries.map(([key, val]) => {
                      const pct =
                        totalDist > 0
                          ? (val.distance_km / totalDist) * 100
                          : totalRuns > 0
                            ? (val.count / totalRuns) * 100
                            : 0;
                      const x = cursor;
                      cursor += pct;
                      return {
                        key,
                        val,
                        x,
                        pct,
                        color: SUBTYPE_COLORS[key] ?? { fill: "#64748B", dot: "bg-slate-500" },
                      };
                    });
                    return (
                      <div className="rounded-2xl border border-slate-200/80 bg-slate-50/50 p-4 space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-bold text-ink">本周期运动类型构成</span>
                          <span className="font-mono text-xs text-ink-muted tabular-nums">
                            {entries.length} 类 · {stats.total_distance_km.toFixed(1)} km
                          </span>
                        </div>
                        <div className="w-full overflow-hidden rounded-full bg-slate-200/80">
                          <svg
                            viewBox="0 0 100 10"
                            preserveAspectRatio="none"
                            className="block w-full"
                            height={10}
                            aria-hidden="true"
                          >
                            {bars.map((b) => (
                              <rect
                                key={b.key}
                                x={b.x}
                                y={0}
                                width={b.pct}
                                height={10}
                                fill={b.color.fill}
                              />
                            ))}
                          </svg>
                        </div>
                        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-ink-muted font-mono tabular-nums">
                          {bars.map((b) => (
                            <span key={b.key} className="inline-flex items-center gap-1.5">
                              <span className={`h-2 w-2 rounded-full ${b.color.dot}`} />
                              <span className="font-sans font-semibold text-ink">
                                {SUBTYPE_LABELS[b.key] ?? b.key}
                              </span>
                              <span>
                                {b.val.count}次 · {b.val.distance_km.toFixed(1)}km
                                {b.val.elevation_gain_m && b.val.elevation_gain_m > 0
                                  ? ` · +${Math.round(b.val.elevation_gain_m)}m`
                                  : ""}
                              </span>
                            </span>
                          ))}
                        </div>
                      </div>
                    );
                  })()}

                  {/* Seiler 80/20 Intensity Distribution with Explicit HR Coverage Ratio */}
                  <div className="rounded-2xl border border-slate-200/80 bg-slate-50/50 p-4 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs font-bold text-ink">
                          强度分布结构（Seiler 80/20 极化模型）
                        </span>
                        <StatusPill
                          tone={
                            stats.hr_coverage_ratio >= 0.8
                              ? "success"
                              : stats.hr_coverage_ratio >= 0.5
                                ? "warning"
                                : "neutral"
                          }
                        >
                          有效心率覆盖率 {Math.round(stats.hr_coverage_ratio * 100)}%
                        </StatusPill>
                      </div>
                      {seiler && (
                        <span className="font-mono text-xs text-ink-muted tabular-nums">
                          低强 {seiler.low_pct}% · 中强 {seiler.mid_pct}% · 高强 {seiler.high_pct}%
                        </span>
                      )}
                    </div>

                    {seiler ? (
                      <>
                        <div className="w-full overflow-hidden rounded-full bg-slate-200/80">
                          <svg
                            viewBox="0 0 100 10"
                            preserveAspectRatio="none"
                            className="block w-full"
                            height={10}
                            aria-hidden="true"
                          >
                            <rect x={0} y={0} width={seiler.low_pct} height={10} fill="#3B82F6" />
                            <rect
                              x={seiler.low_pct}
                              y={0}
                              width={seiler.mid_pct}
                              height={10}
                              fill="#F59E0B"
                            />
                            <rect
                              x={seiler.low_pct + seiler.mid_pct}
                              y={0}
                              width={seiler.high_pct}
                              height={10}
                              fill="#E85D3F"
                            />
                          </svg>
                        </div>
                        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-ink-muted">
                          <span className="inline-flex items-center gap-1.5">
                            <span className="h-2 w-2 rounded-full bg-blue-500" />
                            Z1–Z2 低强度有氧 ({seiler.low_pct}%)
                          </span>
                          <span className="inline-flex items-center gap-1.5">
                            <span className="h-2 w-2 rounded-full bg-amber-500" />
                            Z3 灰区/节奏 ({seiler.mid_pct}%)
                          </span>
                          <span className="inline-flex items-center gap-1.5">
                            <span className="h-2 w-2 rounded-full bg-coral" />
                            Z4–Z5 阈值/无氧 ({seiler.high_pct}%)
                          </span>
                        </div>
                      </>
                    ) : (
                      <p className="text-xs text-ink-subtle">
                        本周期无有效心率时长样本（无心率活动严格不计入低强度占比）。
                      </p>
                    )}
                  </div>
                </div>
              )}

              {/* Structured Coach Highlights & Risks */}
              {report.structured &&
                (Boolean(report.structured.highlights?.length) ||
                  Boolean(report.structured.next_period_focus?.length) ||
                  Boolean(report.structured.recommendations?.length)) && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
                    {Boolean(report.structured.highlights?.length) && (
                      <div className="rounded-xl border border-emerald-200/70 bg-emerald-50/50 p-4">
                        <p className="flex items-center gap-1.5 text-xs font-bold text-emerald-800">
                          <CheckCircleIcon size={14} />
                          周期亮点
                        </p>
                        <ul className="mt-2 space-y-1.5 text-xs text-emerald-950 list-disc list-inside leading-relaxed">
                          {report.structured.highlights!.map((h, i) => (
                            <li key={i}>{h}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {Boolean(
                      report.structured.next_period_focus?.length ||
                        report.structured.recommendations?.length
                    ) && (
                      <div className="rounded-xl border border-road-border/70 bg-road-soft/50 p-4">
                        <p className="flex items-center gap-1.5 text-xs font-bold text-road">
                          <SparklesIcon size={14} />
                          下周期重点建议
                        </p>
                        <ul className="mt-2 space-y-1.5 text-xs text-ink-soft list-disc list-inside leading-relaxed">
                          {(
                            report.structured.next_period_focus ||
                            report.structured.recommendations ||
                            []
                          ).map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                )}

              {/* Full Safe Markdown Body */}
              {report.content_markdown && (
                <div className="rounded-2xl border border-slate-200/80 bg-white p-4 sm:p-5">
                  <MarkdownView content={report.content_markdown} />
                </div>
              )}

              {/* Key Runs in Period */}
              {stats && stats.key_runs.length > 0 && (
                <div className="space-y-2.5 pt-2 border-t border-slate-100">
                  <h3 className="text-xs font-bold text-ink">本周期代表性训练课</h3>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    {stats.key_runs.map((run) => (
                      <button
                        key={run.activity_id}
                        type="button"
                        onClick={() => onOpenActivity(run.activity_id)}
                        className="group rounded-xl border border-slate-200/80 bg-slate-50/70 p-3 text-left transition hover:border-coral/50 hover:bg-white active:scale-[0.99]"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-bold text-ink group-hover:text-coral transition truncate">
                            {run.title}
                          </span>
                          <ExternalLinkIcon
                            size={12}
                            className="text-slate-300 group-hover:text-coral shrink-0"
                          />
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-ink-muted tabular-nums">
                          <span>{run.date}</span>
                          <StatusPill tone={subtypeTone(run.run_subtype)}>
                            {SUBTYPE_LABELS[run.run_subtype] ?? run.run_subtype}
                          </StatusPill>
                          <span>{run.distance_km.toFixed(1)} km</span>
                          {run.elevation_gain_m > 0 && <span>+{run.elevation_gain_m} m</span>}
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </article>
      </div>

      {/* Generate Report Bottom Sheet / Modal (History-synced: Back closes it!) */}
      <BottomSheet
        open={showGenModal}
        onClose={() => setShowGenModal(false)}
        title="手动生成周期训练报告"
        icon={<CalendarIcon size={17} className="text-coral" />}
        titleId="gen-report-title"
        historyKey="report-generate"
        footer={
          <div className="flex flex-col-reverse sm:flex-row sm:items-center sm:justify-end gap-2">
            <button
              type="button"
              className="btn-secondary w-full sm:w-auto"
              onClick={() => setShowGenModal(false)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn-coral w-full sm:w-auto"
              disabled={submitting}
              onClick={() => void submitGenerate()}
            >
              <SparklesIcon size={14} />
              {submitting ? "提交中…" : "立即生成"}
            </button>
          </div>
        }
      >
        <div className="space-y-3.5">
          <div>
            <span className="field-label">报告周期类型</span>
            <div className="grid grid-cols-2 gap-2">
              {(
                [
                  ["weekly", "自然周报", "周一至周日（ISO 周）"],
                  ["monthly", "自然月报", "全月趋势与强度复盘"],
                ] as const
              ).map(([val, title, desc]) => (
                <button
                  key={val}
                  type="button"
                  onClick={() => setGenType(val)}
                  className={`rounded-xl border p-3 text-left transition active:scale-[0.98] ${
                    genType === val
                      ? "border-coral bg-coral-soft/50"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <p className="text-xs font-bold text-ink">{title}</p>
                  <p className="mt-0.5 text-[11px] text-ink-subtle">{desc}</p>
                </button>
              ))}
            </div>
          </div>

          <label className="block">
            <span className="field-label">目标日期（留空默认本周 / 本月）</span>
            <input
              type="date"
              className="field-input font-mono"
              value={genDate}
              onChange={(e) => setGenDate(e.target.value)}
            />
            <span className="mt-1 block text-[11px] text-ink-subtle">
              任意选择目标周或月内的某一天即可补生成历史周期报告；同周期将自动递增修订版号。
            </span>
          </label>

          <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3">
            <ToggleSwitch
              checked={genNotify}
              onChange={setGenNotify}
              label="生成完成后同步推送飞书复盘卡"
              description="需已在系统设置中配置飞书 Webhook 或自建应用通道"
            />
          </div>
        </div>
      </BottomSheet>
    </div>
  );
}
