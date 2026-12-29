import { useEffect, useMemo, useState } from "react";
import {
  type ActivitySummary,
  api,
  type Command,
  formatDateTime,
  formatDuration,
  formatPace,
  STATES,
  SUBTYPE_LABELS,
  usePagedData,
} from "../api";
import ActivityDetailDrawer from "../components/ActivityDetailDrawer";
import {
  ActivityIcon,
  AlertCircleIcon,
  ChevronRightIcon,
  CloseIcon,
  ExternalLinkIcon,
  SearchIcon,
  SlidersIcon,
} from "../components/Icons";
import {
  BottomSheet,
  EmptyState,
  StatusPill,
  statusTone,
  subtypeTone,
  type Tone,
} from "../components/UiPrimitives";
import {
  type ActivitiesFilterState,
  type ActivitySortBy,
  type ActivitySortDir,
  getSavedActivitiesFilters,
  resetSavedActivitiesFilters,
  setSavedActivitiesFilters,
} from "../lib/listState";

const PAGE_SIZE = 30;

function gradeBadgeClass(grade: string): string {
  if (grade === "A") return "bg-emerald-50 text-emerald-700 border-emerald-200";
  if (grade === "B") return "bg-amber-50 text-amber-800 border-amber-200";
  return "bg-rose-50 text-rose-700 border-rose-200";
}

function scoreTone(score: number): Tone {
  if (score >= 85) return "success";
  if (score >= 70) return "road";
  return "warning";
}

export default function Activities({
  command,
  onOpenDetail,
}: {
  command: Command;
  onOpenDetail: (activityId: string) => void;
}) {
  const [filters, setFilters] = useState<ActivitiesFilterState>(() => getSavedActivitiesFilters());
  const [debouncedQ, setDebouncedQ] = useState(() => filters.keyword.trim());
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [mobileFilterOpen, setMobileFilterOpen] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [conflictTarget, setConflictTarget] = useState<ActivitySummary | null>(null);

  const patchFilters = (partial: Partial<ActivitiesFilterState>, resetPage = true) => {
    setFilters((prev) => {
      const next = { ...prev, ...partial, ...(resetPage ? { offset: 0 } : {}) };
      setSavedActivitiesFilters(next);
      return next;
    });
  };

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const trimmed = filters.keyword.trim();
      setDebouncedQ((prev) => {
        if (prev !== trimmed) {
          setFilters((cur) => {
            const next = { ...cur, offset: 0 };
            setSavedActivitiesFilters(next);
            return next;
          });
        }
        return trimmed;
      });
    }, 260);
    return () => window.clearTimeout(timer);
  }, [filters.keyword]);

  const queryPath = useMemo(() => {
    const params = new URLSearchParams();
    if (filters.subtype) params.set("subtype", filters.subtype);
    if (filters.status) params.set("status", filters.status);
    if (filters.grade) params.set("grade", filters.grade);
    if (debouncedQ) params.set("q", debouncedQ);
    if (filters.dateFrom) params.set("date_from", filters.dateFrom);
    if (filters.dateTo) params.set("date_to", filters.dateTo);
    if (filters.minAbility !== "") params.set("min_ability", filters.minAbility);
    if (filters.maxAbility !== "") params.set("max_ability", filters.maxAbility);
    if (filters.minQuality !== "") params.set("min_quality", filters.minQuality);
    if (filters.maxQuality !== "") params.set("max_quality", filters.maxQuality);
    params.set("sort_by", filters.sortBy);
    params.set("sort_dir", filters.sortDir);
    params.set("offset", String(filters.offset));
    params.set("limit", String(PAGE_SIZE));
    return `/activities?${params.toString()}`;
  }, [
    filters.subtype,
    filters.status,
    filters.grade,
    debouncedQ,
    filters.dateFrom,
    filters.dateTo,
    filters.minAbility,
    filters.maxAbility,
    filters.minQuality,
    filters.maxQuality,
    filters.sortBy,
    filters.sortDir,
    filters.offset,
  ]);

  const result = usePagedData<ActivitySummary[]>(queryPath, 3000);
  const rows = result.data?.data ?? [];
  const totalCount = result.data?.totalCount ?? rows.length;
  const totalPages = Math.max(1, Math.ceil(totalCount / PAGE_SIZE));
  const currentPage = Math.floor(filters.offset / PAGE_SIZE) + 1;

  const advancedCount = [
    filters.status,
    filters.grade,
    filters.dateFrom,
    filters.dateTo,
    filters.minAbility,
    filters.maxAbility,
    filters.minQuality,
    filters.maxQuality,
    filters.sortBy !== "date" || filters.sortDir !== "desc" ? "sorted" : "",
  ].filter(Boolean).length;

  const hasFilters = Boolean(
    filters.subtype ||
      filters.status ||
      filters.grade ||
      debouncedQ ||
      filters.dateFrom ||
      filters.dateTo ||
      filters.minAbility ||
      filters.maxAbility ||
      filters.minQuality ||
      filters.maxQuality
  );

  const pageSummary = useMemo(() => {
    const totalKm = rows.reduce((s, r) => s + (r.calibrated_distance_m || 0), 0) / 1000;
    const totalClimb = rows.reduce((s, r) => s + (r.elevation_gain_m || 0), 0);
    return { totalKm, totalClimb };
  }, [rows]);

  const resetFilters = () => {
    const fresh = resetSavedActivitiesFilters();
    setFilters(fresh);
    setDebouncedQ("");
  };

  return (
    <section className="space-y-3 md:space-y-0 md:surface-card md:overflow-hidden">
      {/* Mobile Compact Header + Sticky Search + Scrollable Subtype Pills (< md) */}
      <div className="md:hidden space-y-2.5">
        <div className="flex items-center justify-between gap-2 px-0.5">
          <div className="flex items-center gap-2 min-w-0">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-coral-soft text-coral">
              <ActivityIcon size={16} />
            </span>
            <div className="min-w-0">
              <h1 className="text-base font-bold text-ink leading-tight">跑步记录</h1>
              <p className="text-[11px] font-mono text-ink-subtle tabular-nums">
                匹配 {totalCount} 条 · 本页 {pageSummary.totalKm.toFixed(1)} km
                {pageSummary.totalClimb > 0 ? ` · +${Math.round(pageSummary.totalClimb)} m` : ""}
              </p>
            </div>
          </div>
          {hasFilters && (
            <button
              type="button"
              onClick={resetFilters}
              className="rounded-lg px-2 py-1 text-xs font-semibold text-coral active:bg-coral-soft"
            >
              清空筛选
            </button>
          )}
        </div>

        {/* Sticky mobile search & filter sheet trigger */}
        <div className="sticky top-14 z-20 -mx-3.5 px-3.5 py-2 bg-canvas/95 backdrop-blur-md border-b border-slate-200/70 space-y-2">
          <div className="flex items-center gap-2">
            <div className="relative flex-1 min-w-0">
              <SearchIcon
                size={15}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400"
              />
              <input
                type="search"
                aria-label="搜索跑步标题或评语"
                className="w-full rounded-xl border border-slate-200 bg-white py-2 pl-9 pr-8 text-base text-ink placeholder:text-slate-400 focus:border-coral focus:outline-none"
                placeholder="搜索标题 / 评语…"
                value={filters.keyword}
                onChange={(e) => patchFilters({ keyword: e.target.value }, false)}
              />
              {filters.keyword && (
                <button
                  type="button"
                  aria-label="清空搜索"
                  onClick={() => patchFilters({ keyword: "" }, false)}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1 text-slate-400 active:bg-slate-100"
                >
                  <CloseIcon size={14} />
                </button>
              )}
            </div>
            <button
              type="button"
              onClick={() => setMobileFilterOpen(true)}
              aria-label="打开筛选与排序面板"
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3.5 min-h-[42px] text-xs font-semibold shrink-0 transition active:scale-95 ${
                advancedCount > 0
                  ? "border-coral bg-coral-soft text-coral"
                  : "border-slate-200 bg-white text-ink"
              }`}
            >
              <SlidersIcon size={14} />
              <span>筛选</span>
              {advancedCount > 0 && (
                <span className="flex h-4 min-w-[16px] items-center justify-center rounded-full bg-coral px-1 font-mono text-[10px] font-bold text-white">
                  {advancedCount}
                </span>
              )}
            </button>
          </div>

          {/* Horizontal scrollable subtype chips */}
          <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar pb-0.5">
            <button
              type="button"
              onClick={() => patchFilters({ subtype: "" })}
              className={`shrink-0 rounded-full px-3 py-1.5 text-xs font-medium transition active:scale-95 ${
                filters.subtype === ""
                  ? "bg-ink text-white font-semibold"
                  : "bg-white border border-slate-200 text-ink-muted"
              }`}
            >
              全部类型
            </button>
            {Object.entries(SUBTYPE_LABELS).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => patchFilters({ subtype: key })}
                className={`inline-flex items-center gap-1.5 shrink-0 rounded-full px-3 py-1.5 text-xs font-medium transition active:scale-95 ${
                  filters.subtype === key
                    ? "bg-ink text-white font-semibold"
                    : "bg-white border border-slate-200 text-ink-muted"
                }`}
              >
                {(key === "road_run" || key === "trail_run") && (
                  <span
                    aria-hidden="true"
                    className={`h-1.5 w-1.5 rounded-full ${
                      key === "trail_run" ? "bg-trail" : "bg-road"
                    }`}
                  />
                )}
                {label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Desktop Header & Summary (>= md) */}
      <div className="hidden md:flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-4">
        <div className="flex items-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-coral-soft text-coral">
            <ActivityIcon size={18} />
          </span>
          <div>
            <h2 className="text-base font-bold text-ink">跑步记录</h2>
            <p className="text-xs text-ink-subtle">
              点击记录快速预览，或进入详情页查看配速曲线与轨迹
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs text-ink-muted font-mono tabular-nums">
          <span>
            匹配 <strong className="text-ink">{totalCount}</strong> 条
          </span>
          <span>
            本页 <strong className="text-ink">{pageSummary.totalKm.toFixed(1)} km</strong>
          </span>
          {pageSummary.totalClimb > 0 && (
            <span>
              爬升 <strong className="text-ink">+{Math.round(pageSummary.totalClimb)} m</strong>
            </span>
          )}
        </div>
      </div>

      {/* Desktop Primary Filter, Search & Sort Toolbar (>= md) */}
      <div className="hidden md:block space-y-3 border-b border-slate-100 bg-slate-50/60 px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Subtype chips */}
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => patchFilters({ subtype: "" })}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                filters.subtype === ""
                  ? "bg-ink text-white"
                  : "bg-white border border-slate-200 text-ink-muted hover:text-ink"
              }`}
            >
              全部类型
            </button>
            {Object.entries(SUBTYPE_LABELS).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => patchFilters({ subtype: key })}
                className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                  filters.subtype === key
                    ? "bg-ink text-white"
                    : "bg-white border border-slate-200 text-ink-muted hover:text-ink"
                }`}
              >
                {(key === "road_run" || key === "trail_run") && (
                  <span
                    aria-hidden="true"
                    className={`h-1.5 w-1.5 rounded-full ${
                      key === "trail_run" ? "bg-trail" : "bg-road"
                    }`}
                  />
                )}
                {label}
              </button>
            ))}
          </div>

          {/* Search, status, sort & advanced toggle */}
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <SearchIcon
                size={14}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400"
              />
              <input
                type="search"
                aria-label="全文搜索活动标题或评语"
                className="w-48 sm:w-56 rounded-xl border border-slate-200 bg-white py-1.5 pl-8 pr-7 text-xs text-ink placeholder:text-slate-400 focus:border-coral focus:outline-none"
                placeholder="搜索标题 / 评语…"
                value={filters.keyword}
                onChange={(e) => patchFilters({ keyword: e.target.value }, false)}
              />
              {filters.keyword && (
                <button
                  type="button"
                  aria-label="清空搜索"
                  onClick={() => patchFilters({ keyword: "" }, false)}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-slate-400 hover:text-ink"
                >
                  <CloseIcon size={12} />
                </button>
              )}
            </div>

            <select
              aria-label="状态筛选"
              className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-ink focus:border-coral focus:outline-none"
              value={filters.status}
              onChange={(e) => patchFilters({ status: e.target.value })}
            >
              <option value="">全部状态</option>
              {["ready", "ai_evaluating", "review_missing", "pending_ai", "conflict", "ignored_short"].map((key) => (
                <option key={key} value={key}>
                  {STATES[key]}
                </option>
              ))}
            </select>

            <select
              aria-label="排序字段"
              className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-ink focus:border-coral focus:outline-none"
              value={`${filters.sortBy}:${filters.sortDir}`}
              onChange={(e) => {
                const [col, dir] = e.target.value.split(":") as [ActivitySortBy, ActivitySortDir];
                patchFilters({ sortBy: col, sortDir: dir });
              }}
            >
              <option value="date:desc">按日期（最新优先）</option>
              <option value="date:asc">按日期（最早优先）</option>
              <option value="distance:desc">按距离（从长到短）</option>
              <option value="elevation:desc">按爬升（从高到低）</option>
              <option value="ability:desc">按单次能力分（高→低）</option>
              <option value="quality:desc">按执行质量分（高→低）</option>
            </select>

            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs font-medium transition ${
                showAdvanced
                  ? "border-coral bg-coral-soft text-coral"
                  : "border-slate-200 bg-white text-ink-muted hover:text-ink"
              }`}
            >
              <SlidersIcon size={13} />
              高级筛选
            </button>
          </div>
        </div>

        {/* Collapsible Desktop Advanced Filter Row */}
        {showAdvanced && (
          <div className="pt-2.5 border-t border-slate-200/70 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2.5 items-end text-xs">
            <label className="block">
              <span className="block text-[11px] font-semibold text-ink-subtle mb-1">开始日期</span>
              <input
                type="date"
                className="field-input py-1.5 text-xs font-mono"
                value={filters.dateFrom}
                onChange={(e) => patchFilters({ dateFrom: e.target.value })}
              />
            </label>
            <label className="block">
              <span className="block text-[11px] font-semibold text-ink-subtle mb-1">结束日期</span>
              <input
                type="date"
                className="field-input py-1.5 text-xs font-mono"
                value={filters.dateTo}
                onChange={(e) => patchFilters({ dateTo: e.target.value })}
              />
            </label>
            <label className="block">
              <span className="block text-[11px] font-semibold text-ink-subtle mb-1">数据质量</span>
              <select
                aria-label="数据质量等级"
                className="field-input py-1.5 text-xs"
                value={filters.grade}
                onChange={(e) => patchFilters({ grade: e.target.value })}
              >
                <option value="">全部等级</option>
                <option value="A">A 级（优）</option>
                <option value="B">B 级（良）</option>
                <option value="C">C 级（有缺失/干扰）</option>
              </select>
            </label>
            <label className="block">
              <span className="block text-[11px] font-semibold text-ink-subtle mb-1">能力分 ≥</span>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="0"
                className="field-input py-1.5 text-xs font-mono"
                value={filters.minAbility}
                onChange={(e) => patchFilters({ minAbility: e.target.value })}
              />
            </label>
            <label className="block">
              <span className="block text-[11px] font-semibold text-ink-subtle mb-1">能力分 ≤</span>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="100"
                className="field-input py-1.5 text-xs font-mono"
                value={filters.maxAbility}
                onChange={(e) => patchFilters({ maxAbility: e.target.value })}
              />
            </label>
            <label className="block">
              <span className="block text-[11px] font-semibold text-ink-subtle mb-1">执行分 ≥</span>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="0"
                className="field-input py-1.5 text-xs font-mono"
                value={filters.minQuality}
                onChange={(e) => patchFilters({ minQuality: e.target.value })}
              />
            </label>
            <div className="flex items-center gap-1.5">
              <label className="block flex-1">
                <span className="block text-[11px] font-semibold text-ink-subtle mb-1">执行分 ≤</span>
                <input
                  type="number"
                  min={0}
                  max={100}
                  placeholder="100"
                  className="field-input py-1.5 text-xs font-mono"
                  value={filters.maxQuality}
                  onChange={(e) => patchFilters({ maxQuality: e.target.value })}
                />
              </label>
              {hasFilters && (
                <button
                  type="button"
                  onClick={resetFilters}
                  className="btn-ghost text-xs py-1.5 px-2 text-coral shrink-0"
                >
                  清空
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Content Area: Empty State / Mobile Card Feed / Desktop Table */}
      {rows.length === 0 ? (
        <div className="surface-card md:border-0 md:rounded-none md:shadow-none p-5 md:p-6">
          <EmptyState
            icon={<ActivityIcon size={20} />}
            title="没有匹配的跑步记录。"
            description={
              hasFilters
                ? "尝试放宽日期、分数区间或搜索词查看全部归档记录。"
                : "前往「同步中心」上传佳明官方全量 ZIP 或拉取佳明 API 后，跑步记录将展示在这里。"
            }
            action={
              hasFilters ? (
                <button type="button" className="btn-secondary text-xs" onClick={resetFilters}>
                  清除全部筛选条件
                </button>
              ) : undefined
            }
          />
        </div>
      ) : (
        <>
          {/* Mobile Card Feed (< md): Tap directly enters full ActivityDetail */}
          <div className="md:hidden space-y-2.5">
            {rows.map((row) => {
              const avgPace =
                row.calibrated_distance_m > 0
                  ? (row.moving_duration_s * 1000) / row.calibrated_distance_m
                  : null;
              return (
                <article
                  key={row.activity_id}
                  className="surface-card overflow-hidden transition active:scale-[0.99]"
                >
                  <button
                    type="button"
                    onClick={() => onOpenDetail(row.activity_id)}
                    className="w-full p-4 text-left space-y-2.5"
                  >
                    {/* Row 1: Meta chips & date */}
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                        <StatusPill tone={subtypeTone(row.run_subtype)}>
                          {SUBTYPE_LABELS[row.run_subtype] ?? row.run_subtype}
                        </StatusPill>
                        {row.run_type_label_zh && (
                          <span className="rounded-md bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-ink-muted">
                            {row.run_type_label_zh}
                          </span>
                        )}
                        {row.run_subtype === "trail_run" && row.itra_realized_score != null && (
                          <span className="rounded-md bg-trail-soft border border-trail-border/60 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-trail tabular-nums">
                            ITRA {row.itra_realized_score}
                          </span>
                        )}
                        {(row.status === "ai_evaluating" || row.status === "review_missing") && (
                          <StatusPill
                            tone={statusTone(row.status)}
                            dot
                            pulse={row.status === "ai_evaluating"}
                          >
                            {STATES[row.status] ?? row.status}
                          </StatusPill>
                        )}
                      </div>

                      <div className="flex items-center gap-1.5 shrink-0">
                        {row.data_quality_grade && row.data_quality_grade !== "A" && (
                          <span
                            title={`数据质量 ${row.data_quality_grade}`}
                            className={`inline-flex h-5 w-5 items-center justify-center rounded-md border font-mono text-[10px] font-bold ${gradeBadgeClass(
                              row.data_quality_grade
                            )}`}
                          >
                            {row.data_quality_grade}
                          </span>
                        )}
                        <span className="font-mono text-[11px] text-ink-subtle tabular-nums">
                          {formatDateTime(row.start_time_local).slice(5)}
                        </span>
                        <ChevronRightIcon size={16} className="text-slate-300" />
                      </div>
                    </div>

                    {/* Row 2: Title & headline */}
                    <div>
                      <h3 className="text-[15px] font-bold text-ink leading-snug line-clamp-1">
                        {row.title}
                      </h3>
                      {row.headline && (
                        <p className="mt-0.5 text-xs text-ink-muted line-clamp-1">
                          {row.headline}
                        </p>
                      )}
                    </div>

                    {/* Row 3: 3-column crisp KPI bento */}
                    <div className="grid grid-cols-3 gap-2 rounded-xl bg-slate-50/90 border border-slate-100 px-3 py-2.5 font-mono tabular-nums">
                      <div>
                        <span className="block font-sans text-[10px] text-ink-subtle">距离</span>
                        <strong className="mt-0.5 block text-[13px] font-bold text-ink">
                          {(row.calibrated_distance_m / 1000).toFixed(2)} km
                        </strong>
                        {row.elevation_gain_m != null && row.elevation_gain_m > 0 && (
                          <span className="block text-[10px] text-trail">
                            +{Math.round(row.elevation_gain_m)} m
                          </span>
                        )}
                      </div>
                      <div>
                        <span className="block font-sans text-[10px] text-ink-subtle">配速 / 时长</span>
                        <strong className="mt-0.5 block text-[13px] font-bold text-ink">
                          {formatPace(avgPace)}/km
                        </strong>
                        <span className="block text-[10px] text-ink-subtle">
                          {formatDuration(row.moving_duration_s)}
                        </span>
                      </div>
                      <div className="text-right">
                        <span className="block font-sans text-[10px] text-ink-subtle">能力 / 执行</span>
                        {row.single_ability_score != null || row.single_quality_score != null ? (
                          <div className="mt-0.5 flex flex-col items-end gap-0.5">
                            <span
                              className={`text-[13px] font-bold ${
                                row.run_subtype === "trail_run" ? "text-trail" : "text-road"
                              }`}
                            >
                              {row.single_ability_score?.toFixed(1) ?? "—"}
                              <span className="text-slate-300 mx-0.5 font-normal">/</span>
                              <span
                                className={
                                  row.single_quality_score != null && row.single_quality_score >= 85
                                    ? "text-emerald-700"
                                    : row.single_quality_score != null && row.single_quality_score >= 70
                                      ? "text-road"
                                      : "text-amber-700"
                                }
                              >
                                {row.single_quality_score?.toFixed(1) ?? "—"}
                              </span>
                            </span>
                          </div>
                        ) : (
                          <StatusPill tone={statusTone(row.status)} dot className="mt-0.5">
                            {STATES[row.status] ?? row.status}
                          </StatusPill>
                        )}
                      </div>
                    </div>
                  </button>

                  {row.status === "conflict" && (
                    <div className="border-t border-rose-100 bg-rose-50/70 px-4 py-2 flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1 text-xs font-semibold text-rose-700">
                        <AlertCircleIcon size={13} />
                        检测到疑似重复记录，待确认
                      </span>
                      <button
                        type="button"
                        className="btn-danger min-h-[34px] py-1 px-3 text-xs"
                        onClick={() => setConflictTarget(row)}
                      >
                        去处理
                      </button>
                    </div>
                  )}
                </article>
              );
            })}
          </div>

          {/* Desktop 7-Column Table (>= md) */}
          <div className="hidden md:block overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-100 bg-white text-[11px] font-semibold uppercase tracking-wider text-ink-subtle">
                  <th className="py-3 pl-5 pr-4">日期 / 活动与复盘标题</th>
                  <th className="py-3 px-3">类型</th>
                  <th className="py-3 px-3">距离 / 爬升</th>
                  <th className="py-3 px-3">时长 / 均配速</th>
                  <th className="py-3 px-3 text-center">质量</th>
                  <th className="py-3 px-3">能力 / 执行</th>
                  <th className="py-3 pl-3 pr-5 text-right">状态与操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {rows.map((row) => {
                  const avgPace =
                    row.calibrated_distance_m > 0
                      ? (row.moving_duration_s * 1000) / row.calibrated_distance_m
                      : null;
                  return (
                    <tr
                      key={row.activity_id}
                      onClick={() => setSelectedId(row.activity_id)}
                      className="group cursor-pointer transition hover:bg-slate-50/90"
                    >
                      <td className="py-3.5 pl-5 pr-4 max-w-md">
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setSelectedId(row.activity_id);
                            }}
                            className="text-left font-semibold text-ink group-hover:text-coral transition"
                          >
                            {row.title}
                          </button>
                          {row.run_type_label_zh && (
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-ink-muted">
                              {row.run_type_label_zh}
                            </span>
                          )}
                          {row.run_subtype === "trail_run" && row.itra_realized_score != null && (
                            <span className="rounded bg-trail-soft border border-trail-border/60 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-trail tabular-nums">
                              ITRA 估算 {row.itra_realized_score}
                            </span>
                          )}
                          {Boolean(row.conflict_flag) && (
                            <span className="inline-flex items-center gap-0.5 rounded bg-rose-50 px-1.5 py-0.5 text-[10px] font-semibold text-rose-700">
                              <AlertCircleIcon size={11} />
                              冲突
                            </span>
                          )}
                        </div>
                        {row.headline && (
                          <p className="mt-0.5 text-xs text-ink-muted truncate">{row.headline}</p>
                        )}
                        <span className="mt-0.5 block font-mono text-[11px] text-ink-subtle tabular-nums">
                          {formatDateTime(row.start_time_local)}
                        </span>
                      </td>

                      <td className="py-3.5 px-3 whitespace-nowrap">
                        <StatusPill tone={subtypeTone(row.run_subtype)}>
                          {SUBTYPE_LABELS[row.run_subtype] ?? row.run_subtype}
                        </StatusPill>
                      </td>

                      <td className="py-3.5 px-3 whitespace-nowrap font-mono tabular-nums">
                        <span className="font-semibold text-ink">
                          {(row.calibrated_distance_m / 1000).toFixed(2)} km
                        </span>
                        {row.elevation_gain_m != null && row.elevation_gain_m > 0 && (
                          <span className="block text-[11px] text-ink-subtle">
                            +{Math.round(row.elevation_gain_m)} m
                          </span>
                        )}
                      </td>

                      <td className="py-3.5 px-3 whitespace-nowrap font-mono tabular-nums">
                        <span className="text-ink">{formatDuration(row.moving_duration_s)}</span>
                        <span className="block text-[11px] text-ink-subtle">
                          {formatPace(avgPace)}/km
                        </span>
                      </td>

                      <td className="py-3.5 px-3 text-center whitespace-nowrap">
                        <span
                          className={`inline-flex h-6 w-6 items-center justify-center rounded-lg border font-mono text-xs font-bold ${gradeBadgeClass(
                            row.data_quality_grade
                          )}`}
                        >
                          {row.data_quality_grade}
                        </span>
                      </td>

                      <td className="py-3.5 px-3 whitespace-nowrap">
                        {row.single_ability_score != null || row.single_quality_score != null ? (
                          <div className="inline-flex items-center gap-1.5 font-mono tabular-nums">
                            <StatusPill tone={row.run_subtype === "trail_run" ? "trail" : "road"}>
                              能力 {row.single_ability_score?.toFixed(1) ?? "—"}
                            </StatusPill>
                            <StatusPill
                              tone={
                                row.single_quality_score != null
                                  ? scoreTone(row.single_quality_score)
                                  : "neutral"
                              }
                            >
                              执行 {row.single_quality_score?.toFixed(1) ?? "—"}
                            </StatusPill>
                          </div>
                        ) : (
                          <span className="text-xs text-ink-subtle">— / —</span>
                        )}
                      </td>

                      <td className="py-3.5 pl-3 pr-5 text-right whitespace-nowrap">
                        <div
                          className="inline-flex items-center gap-2"
                          onClick={(e) => e.stopPropagation()}
                        >
                          {row.status === "conflict" ? (
                            <button
                              type="button"
                              className="btn-danger py-1 px-2.5 text-xs"
                              onClick={() => setConflictTarget(row)}
                            >
                              处理冲突
                            </button>
                          ) : (
                            <StatusPill
                              tone={statusTone(row.status)}
                              dot
                              pulse={row.status === "ai_evaluating"}
                            >
                              {STATES[row.status] ?? row.status}
                            </StatusPill>
                          )}
                          <button
                            type="button"
                            onClick={() => onOpenDetail(row.activity_id)}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-semibold text-ink hover:border-coral hover:text-coral transition"
                          >
                            详情页
                            <ExternalLinkIcon size={12} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* Pagination Footer */}
      <div className="surface-card md:rounded-none md:border-0 md:border-t md:border-slate-100 md:bg-slate-50/50 md:shadow-none flex items-center justify-between gap-2 px-4 sm:px-5 py-3 text-xs text-ink-muted">
        <span className="font-mono tabular-nums">
          第 {currentPage} / {totalPages} 页 · 共 {totalCount} 条
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="btn-secondary min-h-[36px] sm:min-h-0 py-1.5 px-3 text-xs"
            disabled={filters.offset === 0}
            onClick={() => {
              patchFilters({ offset: Math.max(0, filters.offset - PAGE_SIZE) }, false);
              window.scrollTo({ top: 0, behavior: "smooth" });
            }}
          >
            上一页
          </button>
          <button
            type="button"
            className="btn-secondary min-h-[36px] sm:min-h-0 py-1.5 px-3 text-xs"
            disabled={filters.offset + PAGE_SIZE >= totalCount}
            onClick={() => {
              patchFilters({ offset: filters.offset + PAGE_SIZE }, false);
              window.scrollTo({ top: 0, behavior: "smooth" });
            }}
          >
            下一页
          </button>
        </div>
      </div>

      {/* Mobile Filter & Sort Bottom Sheet (History-synced: Back closes it!) */}
      <BottomSheet
        open={mobileFilterOpen}
        onClose={() => setMobileFilterOpen(false)}
        title="筛选与排序"
        subtitle="实时生效 · 按返回键或下滑顶部把手关闭"
        icon={<SlidersIcon size={17} className="text-coral" />}
        historyKey="activities-filter"
        footer={
          <div className="flex items-center gap-2.5">
            <button
              type="button"
              className="btn-secondary flex-1"
              onClick={resetFilters}
              disabled={!hasFilters && filters.sortBy === "date" && filters.sortDir === "desc"}
            >
              重置条件
            </button>
            <button
              type="button"
              className="btn-coral flex-[2]"
              onClick={() => setMobileFilterOpen(false)}
            >
              查看 {totalCount} 条记录
            </button>
          </div>
        }
      >
        <div className="space-y-4">
          <div>
            <span className="field-label">排序方式</span>
            <select
              aria-label="移动端排序方式"
              className="field-input"
              value={`${filters.sortBy}:${filters.sortDir}`}
              onChange={(e) => {
                const [col, dir] = e.target.value.split(":") as [ActivitySortBy, ActivitySortDir];
                patchFilters({ sortBy: col, sortDir: dir });
              }}
            >
              <option value="date:desc">按日期（最新优先）</option>
              <option value="date:asc">按日期（最早优先）</option>
              <option value="distance:desc">按距离（从长到短）</option>
              <option value="elevation:desc">按爬升（从高到低）</option>
              <option value="ability:desc">按单次能力分（高→低）</option>
              <option value="quality:desc">按执行质量分（高→低）</option>
            </select>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="field-label">活动状态</span>
              <select
                aria-label="移动端状态筛选"
                className="field-input"
                value={filters.status}
                onChange={(e) => patchFilters({ status: e.target.value })}
              >
                <option value="">全部状态</option>
                {["ready", "ai_evaluating", "review_missing", "pending_ai", "conflict", "ignored_short"].map((key) => (
                  <option key={key} value={key}>
                    {STATES[key]}
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="field-label">数据质量</span>
              <select
                aria-label="移动端质量等级"
                className="field-input"
                value={filters.grade}
                onChange={(e) => patchFilters({ grade: e.target.value })}
              >
                <option value="">全部等级</option>
                <option value="A">A 级（优）</option>
                <option value="B">B 级（良）</option>
                <option value="C">C 级（有缺失/干扰）</option>
              </select>
            </label>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="field-label">开始日期</span>
              <input
                type="date"
                className="field-input font-mono"
                value={filters.dateFrom}
                onChange={(e) => patchFilters({ dateFrom: e.target.value })}
              />
            </label>
            <label className="block">
              <span className="field-label">结束日期</span>
              <input
                type="date"
                className="field-input font-mono"
                value={filters.dateTo}
                onChange={(e) => patchFilters({ dateTo: e.target.value })}
              />
            </label>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="field-label">能力分 ≥</span>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="0"
                className="field-input font-mono"
                value={filters.minAbility}
                onChange={(e) => patchFilters({ minAbility: e.target.value })}
              />
            </label>
            <label className="block">
              <span className="field-label">能力分 ≤</span>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="100"
                className="field-input font-mono"
                value={filters.maxAbility}
                onChange={(e) => patchFilters({ maxAbility: e.target.value })}
              />
            </label>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="field-label">执行分 ≥</span>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="0"
                className="field-input font-mono"
                value={filters.minQuality}
                onChange={(e) => patchFilters({ minQuality: e.target.value })}
              />
            </label>
            <label className="block">
              <span className="field-label">执行分 ≤</span>
              <input
                type="number"
                min={0}
                max={100}
                placeholder="100"
                className="field-input font-mono"
                value={filters.maxQuality}
                onChange={(e) => patchFilters({ maxQuality: e.target.value })}
              />
            </label>
          </div>
        </div>
      </BottomSheet>

      {selectedId && (
        <ActivityDetailDrawer
          key={selectedId}
          id={selectedId}
          close={() => setSelectedId("")}
          command={command}
          onOpenFullPage={(actId) => {
            setSelectedId("");
            onOpenDetail(actId);
          }}
        />
      )}

      {/* Conflict Resolution Bottom Sheet / Modal */}
      <BottomSheet
        open={Boolean(conflictTarget)}
        onClose={() => setConflictTarget(null)}
        title="处理疑似重复记录"
        icon={<AlertCircleIcon size={18} className="text-rose-600" />}
        titleId="conflict-modal-title"
        historyKey="conflict-resolve"
      >
        {conflictTarget && (
          <div className="space-y-4">
            <p className="text-xs leading-relaxed text-ink-muted">
              记录 <strong className="text-ink">「{conflictTarget.title}」</strong>（
              {formatDateTime(conflictTarget.start_time_local)}，
              {(conflictTarget.calibrated_distance_m / 1000).toFixed(2)} km）与另一条已有记录的时间和距离高度重合，已暂时隔离。请选择处理方式：
            </p>
            <div className="grid grid-cols-1 gap-2.5 pt-1">
              <button
                type="button"
                className="btn-primary justify-between px-4 py-3 text-left"
                onClick={() => {
                  const targetId = conflictTarget.activity_id;
                  setConflictTarget(null);
                  void command("已解除冲突隔离并提交单条评分", () =>
                    api(`/activities/${targetId}/resolve-conflict`, "POST", { action: "keep" })
                  );
                }}
              >
                <span>保留为独立有效记录并评分</span>
                <span className="text-[11px] opacity-80">不同设备真实训练</span>
              </button>
              <button
                type="button"
                className="btn-secondary justify-between px-4 py-3 text-left text-rose-700 border-rose-200 hover:bg-rose-50"
                onClick={() => {
                  const targetId = conflictTarget.activity_id;
                  setConflictTarget(null);
                  void command("已将该重复记录标记为忽略", () =>
                    api(`/activities/${targetId}/resolve-conflict`, "POST", { action: "ignore" })
                  );
                }}
              >
                <span>标记为重复记录并忽略</span>
                <span className="text-[11px] opacity-80">不计入跑量与曲线</span>
              </button>
            </div>
          </div>
        )}
      </BottomSheet>
    </section>
  );
}
