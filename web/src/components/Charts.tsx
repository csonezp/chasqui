import { useEffect, useMemo, useRef, useState } from "react";
import * as echarts from "echarts/core";
import { BarChart, LineChart, RadarChart, ScatterChart } from "echarts/charts";
import {
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  RadarComponent,
  TooltipComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import {
  type ActivitySeries,
  type CompareEvolutionPoint,
  type DisciplineProfile,
  type EvolutionPoint,
  formatDuration,
  formatPace,
  type LoadPoint,
  ROAD_DIM_KEYS,
  ROAD_DIM_LABELS,
  TRAIL_DIM_KEYS,
  TRAIL_DIM_LABELS,
  type VolumeBucket,
} from "../api";

echarts.use([
  LineChart,
  BarChart,
  RadarChart,
  ScatterChart,
  GridComponent,
  RadarComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
  MarkAreaComponent,
  MarkLineComponent,
  AxisPointerComponent,
  CanvasRenderer,
]);

const TOOLTIP_BASE = {
  renderMode: "richText" as const,
  confine: true,
  backgroundColor: "rgba(22, 32, 42, 0.94)",
  borderColor: "#334155",
  borderWidth: 1,
  padding: [8, 12],
  textStyle: {
    color: "#F8FAFC",
    fontSize: 11,
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
  },
};

function EChartCanvas({
  option,
  className = "h-72 w-full",
  onInit,
  onNarrowChange,
}: {
  option: Record<string, unknown>;
  className?: string;
  onInit?: (chart: echarts.ECharts) => () => void;
  onNarrowChange?: (narrow: boolean) => void;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const onInitRef = useRef(onInit);
  onInitRef.current = onInit;
  const onNarrowRef = useRef(onNarrowChange);
  onNarrowRef.current = onNarrowChange;

  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;
    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    chartRef.current = chart;
    const cleanupEvents = onInitRef.current?.(chart);

    let lastNarrow: boolean | null = null;
    const checkWidth = (w: number) => {
      if (w <= 0) return;
      const narrow = w < 440;
      if (narrow !== lastNarrow) {
        lastNarrow = narrow;
        onNarrowRef.current?.(narrow);
      }
    };
    checkWidth(el.clientWidth);

    const observer = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width ?? el.clientWidth;
      checkWidth(w);
      chart.resize();
    });
    observer.observe(el);

    return () => {
      cleanupEvents?.();
      observer.disconnect();
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    chartRef.current?.setOption(option, { notMerge: true, lazyUpdate: true });
  }, [option]);

  return <div ref={hostRef} className={`overflow-hidden min-w-0 ${className}`} />;
}

// 1. Five-Dimension Ability Radar Chart (Road or Trail)
export function AbilityRadarChart({
  variant = "road",
  current,
  previous,
  showPrevious,
  previousDate,
}: {
  variant?: "road" | "trail";
  current: Record<string, number>;
  previous?: Record<string, number> | null;
  showPrevious: boolean;
  previousDate?: string | null;
}) {
  const [isNarrow, setIsNarrow] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 460
  );

  const option = useMemo(() => {
    const keys = variant === "trail" ? TRAIL_DIM_KEYS : ROAD_DIM_KEYS;
    const labels = variant === "trail" ? TRAIL_DIM_LABELS : ROAD_DIM_LABELS;
    const strokeColor = variant === "trail" ? "#0D9488" : "#2563EB";
    const fillColor =
      variant === "trail" ? "rgba(13, 148, 136, 0.16)" : "rgba(37, 99, 235, 0.16)";
    const curName = variant === "trail" ? "当前越野能力" : "当前路跑能力";

    const curVals = keys.map((k) => Number((current[k] ?? 0).toFixed(1)));
    const seriesData: Record<string, unknown>[] = [
      {
        value: curVals,
        name: curName,
        symbol: "circle",
        symbolSize: 6,
        lineStyle: { width: 2.2, color: strokeColor },
        itemStyle: { color: strokeColor },
        areaStyle: { color: fillColor },
      },
    ];
    if (showPrevious && previous) {
      seriesData.push({
        value: keys.map((k) => Number((previous[k] ?? 0).toFixed(1))),
        name: previousDate ? `30天前 (${previousDate})` : "30天前",
        symbol: "none",
        lineStyle: { width: 1.6, type: "dashed", color: "#94A3B8" },
        itemStyle: { color: "#94A3B8" },
        areaStyle: { color: "rgba(148, 163, 184, 0.08)" },
      });
    }

    return {
      tooltip: {
        ...TOOLTIP_BASE,
        trigger: "item",
      },
      legend: {
        bottom: 0,
        itemWidth: 12,
        itemHeight: 8,
        textStyle: { color: "#52606D", fontSize: 11 },
      },
      radar: {
        radius: isNarrow ? "62%" : "68%",
        center: ["50%", "47%"],
        splitNumber: 4,
        indicator: keys.map((k) => ({ name: labels[k] ?? k, max: 100 })),
        axisNameGap: isNarrow ? 7 : 12,
        axisName: {
          color: "#2D3B48",
          fontSize: isNarrow ? 10.5 : 11,
          fontWeight: 600,
        },
        splitLine: { lineStyle: { color: "#E2E8F0" } },
        splitArea: { areaStyle: { color: ["#FFFFFF", "#F8FAFC"] } },
        axisLine: { lineStyle: { color: "#E2E8F0" } },
      },
      series: [{ type: "radar", data: seriesData }],
    };
  }, [variant, current, previous, showPrevious, previousDate, isNarrow]);

  return (
    <EChartCanvas
      option={option}
      className="h-[240px] sm:h-[270px] w-full"
      onNarrowChange={setIsNarrow}
    />
  );
}

// 2. Road & Trail Ability Evolution Line + Scatter Chart
export function AbilityEvolutionChart({
  evolution,
  compareEvolution,
  disciplineProfile = "dual",
  onSelectActivity,
}: {
  evolution: EvolutionPoint[];
  compareEvolution?: CompareEvolutionPoint[];
  disciplineProfile?: DisciplineProfile;
  onSelectActivity?: (activityId: string) => void;
}) {
  const [isNarrow, setIsNarrow] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 460
  );
  const onSelectRef = useRef(onSelectActivity);
  onSelectRef.current = onSelectActivity;
  const evolutionRef = useRef(evolution);
  evolutionRef.current = evolution;

  const option = useMemo(() => {
    const labels = evolution.map((p) => p.date.slice(5, 10));
    const compareMap = new Map<string, CompareEvolutionPoint>();
    for (const pt of compareEvolution ?? []) {
      compareMap.set(pt.activity_id, pt);
    }

    const showRoad = disciplineProfile !== "trail_only";
    const showTrail = disciplineProfile !== "road_only";

    const series: Record<string, unknown>[] = [];
    if (showRoad) {
      series.push({
        name: "路跑综合分",
        type: "line",
        smooth: 0.25,
        showSymbol: evolution.length <= 24,
        symbolSize: 6,
        lineStyle: { width: 2.2, color: "#2563EB" },
        itemStyle: { color: "#2563EB" },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "rgba(37, 99, 235, 0.12)" },
            { offset: 1, color: "rgba(37, 99, 235, 0.0)" },
          ]),
        },
        data: evolution.map((p) => p.road_ability_score),
      });
    }
    if (showTrail) {
      series.push({
        name: "越野综合分",
        type: "line",
        smooth: 0.25,
        showSymbol: evolution.length <= 24,
        symbolSize: 6,
        lineStyle: { width: 2.2, color: "#0D9488" },
        itemStyle: { color: "#0D9488" },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "rgba(13, 148, 136, 0.12)" },
            { offset: 1, color: "rgba(13, 148, 136, 0.0)" },
          ]),
        },
        data: evolution.map((p) => p.trail_ability_score),
      });
    }

    if (disciplineProfile === "dual") {
      series.push(
        {
          name: "路跑单次",
          type: "scatter",
          symbolSize: 7,
          itemStyle: { color: "rgba(37, 99, 235, 0.78)", borderColor: "#FFFFFF", borderWidth: 1 },
          data: evolution.map((p) => (p.run_subtype !== "trail_run" ? p.single_ability_score : null)),
        },
        {
          name: "越野单次",
          type: "scatter",
          symbolSize: 7,
          itemStyle: { color: "rgba(13, 148, 136, 0.82)", borderColor: "#FFFFFF", borderWidth: 1 },
          data: evolution.map((p) => (p.run_subtype === "trail_run" ? p.single_ability_score : null)),
        }
      );
    } else {
      series.push({
        name: "单次能力表现",
        type: "scatter",
        symbolSize: 7,
        itemStyle: { color: "rgba(232, 93, 63, 0.76)", borderColor: "#FFFFFF", borderWidth: 1 },
        data: evolution.map((p) => p.single_ability_score),
      });
    }

    if (compareEvolution && compareEvolution.length > 0) {
      if (showRoad) {
        series.push({
          name: disciplineProfile === "dual" ? "历史版本（路跑）" : "对比历史版本",
          type: "line",
          smooth: 0.25,
          showSymbol: false,
          lineStyle: { width: 1.7, type: "dashed", color: "#64748B" },
          itemStyle: { color: "#64748B" },
          data: evolution.map((p) => compareMap.get(p.activity_id)?.road_ability_score ?? null),
        });
      }
      if (showTrail) {
        series.push({
          name: disciplineProfile === "dual" ? "历史版本（越野）" : "对比历史版本",
          type: "line",
          smooth: 0.25,
          showSymbol: false,
          lineStyle: { width: 1.7, type: "dashed", color: "#14B8A6" },
          itemStyle: { color: "#14B8A6" },
          data: evolution.map((p) => compareMap.get(p.activity_id)?.trail_ability_score ?? null),
        });
      }
    }

    return {
      tooltip: {
        ...TOOLTIP_BASE,
        trigger: "axis",
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [];
          if (!list.length) return "";
          const idx = (list[0] as { dataIndex?: number }).dataIndex ?? 0;
          const pt = evolution[idx];
          if (!pt) return "";
          const scoreParts: string[] = [];
          if (showRoad) scoreParts.push(`路跑综合分: ${pt.road_ability_score.toFixed(1)}`);
          if (showTrail) scoreParts.push(`越野综合分: ${pt.trail_ability_score.toFixed(1)}`);
          const lines = [`${pt.date} · ${pt.title}`, scoreParts.join("   ")];
          if (pt.single_ability_score != null || pt.single_quality_score != null) {
            const singleTag = pt.run_subtype === "trail_run" ? "越野单次" : "路跑单次";
            lines.push(
              `${singleTag}: ${pt.single_ability_score?.toFixed(1) ?? "—"}   执行质量: ${pt.single_quality_score?.toFixed(1) ?? "—"}`
            );
          }
          const comp = compareMap.get(pt.activity_id);
          if (comp) {
            const compParts: string[] = [];
            if (showRoad) compParts.push(`历史路跑: ${comp.road_ability_score.toFixed(1)}`);
            if (showTrail) compParts.push(`历史越野: ${comp.trail_ability_score.toFixed(1)}`);
            lines.push(compParts.join("   "));
          }
          lines.push("点击数据点直达单次详情");
          return lines.join("\n");
        },
      },
      legend: {
        type: "scroll",
        top: 0,
        left: isNarrow ? 0 : undefined,
        right: 4,
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { color: "#52606D", fontSize: isNarrow ? 10 : 11 },
      },
      grid: { top: 34, left: isNarrow ? 32 : 38, right: isNarrow ? 10 : 16, bottom: 24 },
      xAxis: {
        type: "category",
        data: labels,
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#7B8794", fontSize: isNarrow ? 10 : 11 },
      },
      yAxis: {
        type: "value",
        scale: true,
        splitLine: { lineStyle: { color: "#F1F5F9" } },
        axisLabel: { color: "#7B8794", fontSize: isNarrow ? 10 : 11 },
      },
      series,
    };
  }, [evolution, compareEvolution, disciplineProfile, isNarrow]);

  return (
    <EChartCanvas
      option={option}
      className="h-[235px] sm:h-[270px] w-full"
      onNarrowChange={setIsNarrow}
      onInit={(chart) => {
        const handler = (params: { dataIndex?: number }) => {
          if (params.dataIndex == null) return;
          const pt = evolutionRef.current[params.dataIndex];
          if (pt && onSelectRef.current) onSelectRef.current(pt.activity_id);
        };
        chart.on("click", handler);
        return () => chart.off("click", handler);
      }}
    />
  );
}

// 3. Volume (km) & Elevation Gain (m) Dual-Axis Chart
export function VolumeClimbChart({
  buckets,
  disciplineProfile = "dual",
}: {
  buckets: VolumeBucket[];
  disciplineProfile?: DisciplineProfile;
}) {
  const [isNarrow, setIsNarrow] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 460
  );

  const option = useMemo(() => {
    const hasClimb = buckets.some((b) => b.elevation_gain_m > 0);
    const hasSplit =
      disciplineProfile === "dual" &&
      buckets.some((b) => b.road_distance_km != null || b.trail_distance_km != null);
    const climbColor = disciplineProfile === "road_only" ? "#0D9488" : "#D97706";

    const barSeries: Record<string, unknown>[] = hasSplit
      ? [
          {
            name: "路跑跑量 (km)",
            type: "bar",
            stack: "volume",
            barMaxWidth: isNarrow ? 14 : 20,
            itemStyle: { color: "#2563EB" },
            data: buckets.map((b) => {
              const roadKm = b.road_distance_km ?? 0;
              const trailKm = b.trail_distance_km ?? 0;
              return {
                value: roadKm,
                itemStyle: { borderRadius: trailKm > 0 ? [0, 0, 0, 0] : [4, 4, 0, 0] },
              };
            }),
          },
          {
            name: "越野跑量 (km)",
            type: "bar",
            stack: "volume",
            barMaxWidth: isNarrow ? 14 : 20,
            itemStyle: { color: "#0D9488", borderRadius: [4, 4, 0, 0] },
            data: buckets.map((b) => b.trail_distance_km ?? 0),
          },
        ]
      : [
          {
            name: disciplineProfile === "trail_only" ? "越野跑量 (km)" : "路跑跑量 (km)",
            type: "bar",
            barMaxWidth: isNarrow ? 14 : 20,
            itemStyle: {
              borderRadius: [5, 5, 0, 0],
              color:
                disciplineProfile === "trail_only"
                  ? new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                      { offset: 0, color: "#0D9488" },
                      { offset: 1, color: "#5EEAD4" },
                    ])
                  : new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                      { offset: 0, color: "#2563EB" },
                      { offset: 1, color: "#60A5FA" },
                    ]),
            },
            data: buckets.map((b) => b.distance_km),
          },
        ];

    return {
      tooltip: {
        ...TOOLTIP_BASE,
        trigger: "axis",
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [];
          if (!list.length) return "";
          const idx = (list[0] as { dataIndex?: number }).dataIndex ?? 0;
          const b = buckets[idx];
          if (!b) return "";
          const lines = [
            `${b.start ? `周起始 ${b.start}` : b.label}（${b.run_count} 次有效跑）`,
            `总跑量: ${b.distance_km.toFixed(1)} km   时长: ${b.duration_h.toFixed(1)} h`,
          ];
          if (hasSplit) {
            lines.push(
              `路跑: ${(b.road_distance_km ?? 0).toFixed(1)} km（${b.road_run_count ?? 0}次）   越野: ${(b.trail_distance_km ?? 0).toFixed(1)} km（${b.trail_run_count ?? 0}次）`
            );
          }
          if (b.elevation_gain_m > 0 || hasClimb) {
            lines.push(`爬升: +${Math.round(b.elevation_gain_m)} m`);
          }
          return lines.join("\n");
        },
      },
      legend: {
        type: "scroll",
        top: 0,
        left: "center",
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { color: "#52606D", fontSize: isNarrow ? 10 : 11 },
      },
      grid: {
        top: 42,
        left: isNarrow ? 34 : 40,
        right: hasClimb ? (isNarrow ? 38 : 48) : 14,
        bottom: 24,
      },
      xAxis: {
        type: "category",
        data: buckets.map((b) => b.label),
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#7B8794", fontSize: 10 },
      },
      yAxis: [
        {
          type: "value",
          name: "km",
          nameTextStyle: { color: "#7B8794", fontSize: 10 },
          splitLine: { lineStyle: { color: "#F1F5F9" } },
          axisLabel: { color: "#7B8794", fontSize: 10 },
        },
        ...(hasClimb
          ? [
              {
                type: "value",
                name: "爬升m",
                nameTextStyle: { color: climbColor, fontSize: 10 },
                splitLine: { show: false },
                axisLabel: { color: climbColor, fontSize: 10 },
              },
            ]
          : []),
      ],
      series: [
        ...barSeries,
        ...(hasClimb
          ? [
              {
                name: "爬升 (m)",
                type: "line",
                yAxisIndex: 1,
                smooth: 0.25,
                symbolSize: 5,
                lineStyle: { width: 2, color: climbColor },
                itemStyle: { color: climbColor },
                data: buckets.map((b) => b.elevation_gain_m),
              },
            ]
          : []),
      ],
    };
  }, [buckets, disciplineProfile, isNarrow]);

  return (
    <EChartCanvas
      option={option}
      className="h-[225px] sm:h-[248px] w-full"
      onNarrowChange={setIsNarrow}
    />
  );
}

// 4. Training Load (CTL / ATL / TSB) Curve
export function TrainingLoadChart({ curve }: { curve: LoadPoint[] }) {
  const [isNarrow, setIsNarrow] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 460
  );

  const option = useMemo(() => {
    return {
      tooltip: {
        ...TOOLTIP_BASE,
        trigger: "axis",
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [];
          if (!list.length) return "";
          const idx = (list[0] as { dataIndex?: number }).dataIndex ?? 0;
          const pt = curve[idx];
          if (!pt) return "";
          return [
            `${pt.date} · ${pt.title}`,
            `体能 CTL: ${pt.ctl.toFixed(1)}   疲劳 ATL: ${pt.atl.toFixed(1)}`,
            `状态 TSB: ${pt.tsb >= 0 ? "+" : ""}${pt.tsb.toFixed(1)}   单次负荷: ${pt.training_load.toFixed(0)}`,
          ].join("\n");
        },
      },
      legend: {
        type: "scroll",
        top: 0,
        left: isNarrow ? 0 : undefined,
        right: 4,
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { color: "#52606D", fontSize: isNarrow ? 10 : 11 },
      },
      grid: { top: 34, left: isNarrow ? 32 : 38, right: isNarrow ? 10 : 16, bottom: 24 },
      xAxis: {
        type: "category",
        data: curve.map((p) => p.date.slice(5)),
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#7B8794", fontSize: 10 },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: "#F1F5F9" } },
        axisLabel: { color: "#7B8794", fontSize: 10 },
      },
      series: [
        {
          name: "体能 CTL",
          type: "line",
          smooth: 0.25,
          showSymbol: false,
          lineStyle: { width: 2.2, color: "#2563EB" },
          itemStyle: { color: "#2563EB" },
          data: curve.map((p) => p.ctl),
        },
        {
          name: "疲劳 ATL",
          type: "line",
          smooth: 0.25,
          showSymbol: false,
          lineStyle: { width: 2, color: "#E85D3F" },
          itemStyle: { color: "#E85D3F" },
          data: curve.map((p) => p.atl),
        },
        {
          name: "状态 TSB",
          type: "line",
          smooth: 0.25,
          showSymbol: false,
          lineStyle: { width: 1.8, color: "#10B981" },
          itemStyle: { color: "#10B981" },
          areaStyle: { color: "rgba(16, 185, 129, 0.10)" },
          markLine: {
            silent: true,
            symbol: "none",
            label: { show: false },
            lineStyle: { type: "dashed", color: "#CBD5E1", width: 1 },
            data: [{ yAxis: 0 }],
          },
          data: curve.map((p) => p.tsb),
        },
      ],
    };
  }, [curve, isNarrow]);

  return (
    <EChartCanvas
      option={option}
      className="h-[225px] sm:h-[248px] w-full"
      onNarrowChange={setIsNarrow}
    />
  );
}

// 5. Synchronized Multi-Panel FIT Telemetry Chart (Pace/GAP + HR Zones/Masked + Elevation + Zoom-to-1Hz)
export function FitTelemetryChart({
  series,
  xMode,
  paceMode,
  overlayMetric,
  onHoverTime,
  onZoomRange,
}: {
  series: ActivitySeries;
  xMode: "time" | "dist";
  paceMode: "pace" | "gap";
  overlayMetric: "none" | "power" | "cadence";
  onHoverTime?: (t: number | null) => void;
  onZoomRange?: (startS: number, endS: number) => void;
}) {
  const [isNarrow, setIsNarrow] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 520
  );
  const seriesRef = useRef(series);
  seriesRef.current = series;
  const hoverRef = useRef(onHoverTime);
  hoverRef.current = onHoverTime;
  const zoomRef = useRef(onZoomRange);
  zoomRef.current = onZoomRange;
  const zoomTimerRef = useRef<number | null>(null);

  const hasHr = useMemo(() => series.hr.some((v) => v != null), [series.hr]);
  const hasAlt = useMemo(() => series.alt.some((v) => v != null), [series.alt]);
  const hasOverlay = useMemo(() => {
    if (overlayMetric === "power") return series.power.some((v) => v != null);
    if (overlayMetric === "cadence") return series.spm.some((v) => v != null);
    return false;
  }, [overlayMetric, series.power, series.spm]);

  const option = useMemo(() => {
    const xLabels = series.t.map((t, idx) => {
      if (xMode === "dist" && series.dist_m[idx] != null) {
        return `${((series.dist_m[idx] as number) / 1000).toFixed(2)}km`;
      }
      return formatDuration(t);
    });

    const paceValues = paceMode === "gap" ? series.gap_s_km : series.pace_s_km;
    const sortedPaces = paceValues
      .filter((v): v is number => v != null && Number.isFinite(v) && v > 90 && v < 1500)
      .sort((a, b) => a - b);
    const p02 = sortedPaces.length
      ? sortedPaces[Math.floor((sortedPaces.length - 1) * 0.02)]
      : 240;
    const p98 = sortedPaces.length
      ? sortedPaces[Math.ceil((sortedPaces.length - 1) * 0.98)]
      : 480;
    const paceMin = sortedPaces.length
      ? Math.max(140, Math.floor((p02 - 15) / 10) * 10)
      : 240;
    const paceMax = sortedPaces.length
      ? Math.min(900, Math.max(paceMin + 40, Math.ceil((p98 + 20) / 10) * 10))
      : 480;
    const clippedPaceValues = paceValues.map((v) =>
      v == null || !Number.isFinite(v) ? null : Math.max(paceMin, Math.min(paceMax, v))
    );

    // Build masked HR contiguous markArea bands
    const hrMaskAreas: [{ xAxis: number }, { xAxis: number }][] = [];
    let maskStart: number | null = null;
    for (let i = 0; i < series.hr_masked.length; i += 1) {
      if (series.hr_masked[i] === 1 && maskStart === null) {
        maskStart = i;
      } else if (series.hr_masked[i] !== 1 && maskStart !== null) {
        hrMaskAreas.push([{ xAxis: maskStart }, { xAxis: i - 1 }]);
        maskStart = null;
      }
    }
    if (maskStart !== null) {
      hrMaskAreas.push([{ xAxis: maskStart }, { xAxis: series.hr_masked.length - 1 }]);
    }

    // Build HR Zone subtle horizontal bands
    const bounds =
      series.hr_zone_bounds?.length === 4 ? series.hr_zone_bounds : [135, 148, 161, 174];
    const hrZoneAreas = [
      [{ yAxis: 80, itemStyle: { color: "rgba(148, 163, 184, 0.06)" } }, { yAxis: bounds[0] }],
      [{ yAxis: bounds[0], itemStyle: { color: "rgba(59, 130, 246, 0.06)" } }, { yAxis: bounds[1] }],
      [{ yAxis: bounds[1], itemStyle: { color: "rgba(16, 185, 129, 0.06)" } }, { yAxis: bounds[2] }],
      [{ yAxis: bounds[2], itemStyle: { color: "rgba(245, 158, 11, 0.07)" } }, { yAxis: bounds[3] }],
      [{ yAxis: bounds[3], itemStyle: { color: "rgba(232, 93, 63, 0.07)" } }, { yAxis: 225 }],
    ];

    const panelCount = 1 + (hasHr ? 1 : 0) + (hasAlt ? 1 : 0);
    const grids: Record<string, unknown>[] = [];
    const xAxes: Record<string, unknown>[] = [];
    const yAxes: Record<string, unknown>[] = [];
    const chartSeries: Record<string, unknown>[] = [];

    const leftPad = isNarrow ? 44 : 58;
    const rightPad = hasOverlay ? (isNarrow ? 38 : 50) : isNarrow ? 10 : 18;

    const panelSpecs: { top: string; height: string }[] =
      panelCount === 3
        ? [
            { top: "7%", height: "23%" },
            { top: "38%", height: "21%" },
            { top: "67%", height: "16%" },
          ]
        : panelCount === 2
          ? [
              { top: "8%", height: "37%" },
              { top: "53%", height: "30%" },
            ]
          : [{ top: "8%", height: "74%" }];

    let gIdx = 0;

    // Panel 0: Pace / GAP (+ optional Power or Cadence right Y-axis)
    grids.push({ left: leftPad, right: rightPad, ...panelSpecs[gIdx] });
    xAxes.push({
      type: "category",
      gridIndex: gIdx,
      data: xLabels,
      boundaryGap: false,
      axisLine: { lineStyle: { color: "#E2E8F0" } },
      axisLabel: { show: panelCount === 1, color: "#7B8794", fontSize: 10 },
      axisTick: { show: panelCount === 1 },
    });
    const paceYAxisIdx = yAxes.length;
    yAxes.push({
      type: "value",
      gridIndex: gIdx,
      inverse: true,
      min: paceMin,
      max: paceMax,
      splitNumber: 3,
      name: paceMode === "gap" ? "GAP" : "配速",
      nameLocation: "start",
      nameGap: 8,
      nameTextStyle: { color: "#2563EB", fontSize: 10, fontWeight: 600, align: "right" },
      splitLine: { lineStyle: { color: "#F1F5F9" } },
      axisLabel: {
        color: "#64748B",
        fontSize: 10,
        formatter: (v: number) => formatPace(v),
      },
    });
    chartSeries.push({
      name: paceMode === "gap" ? "等强配速 GAP" : "实时配速",
      type: "line",
      xAxisIndex: gIdx,
      yAxisIndex: paceYAxisIdx,
      showSymbol: false,
      connectNulls: false,
      smooth: 0.15,
      lineStyle: { width: 1.8, color: "#2563EB" },
      itemStyle: { color: "#2563EB" },
      data: clippedPaceValues,
    });

    if (hasOverlay) {
      const ovYAxisIdx = yAxes.length;
      const isPower = overlayMetric === "power";
      yAxes.push({
        type: "value",
        gridIndex: gIdx,
        position: "right",
        scale: true,
        name: isPower ? "W" : "spm",
        nameTextStyle: { color: "#7C3AED", fontSize: 10 },
        splitLine: { show: false },
        axisLabel: { color: "#7C3AED", fontSize: 10 },
      });
      chartSeries.push({
        name: isPower ? "功率 (W)" : "步频 (spm)",
        type: "line",
        xAxisIndex: gIdx,
        yAxisIndex: ovYAxisIdx,
        showSymbol: false,
        connectNulls: false,
        smooth: 0.15,
        lineStyle: { width: 1.3, color: "#7C3AED", opacity: 0.85 },
        itemStyle: { color: "#7C3AED" },
        data: isPower ? series.power : series.spm,
      });
    }
    gIdx += 1;

    // Panel 1: Heart Rate + Z1-Z5 bands + hr_masked grey sections
    if (hasHr) {
      const isLast = !hasAlt;
      grids.push({ left: leftPad, right: rightPad, ...panelSpecs[gIdx] });
      xAxes.push({
        type: "category",
        gridIndex: gIdx,
        data: xLabels,
        boundaryGap: false,
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { show: isLast, color: "#7B8794", fontSize: 10 },
        axisTick: { show: isLast },
      });
      const hrYAxisIdx = yAxes.length;
      const validHr = series.hr.filter((v): v is number => v != null && Number.isFinite(v));
      const hrMin = validHr.length
        ? Math.max(70, Math.floor((Math.min(...validHr) - 10) / 5) * 5)
        : 100;
      const hrMax = validHr.length
        ? Math.min(220, Math.ceil((Math.max(...validHr) + 8) / 5) * 5)
        : 195;
      yAxes.push({
        type: "value",
        gridIndex: gIdx,
        min: hrMin,
        max: hrMax,
        splitNumber: 3,
        name: isNarrow ? "心率" : "心率 bpm",
        nameGap: 8,
        nameTextStyle: { color: "#E85D3F", fontSize: 10, fontWeight: 600, align: "right" },
        splitLine: { lineStyle: { color: "#F1F5F9" } },
        axisLabel: { color: "#64748B", fontSize: 10 },
      });
      chartSeries.push({
        name: "心率 (bpm)",
        type: "line",
        xAxisIndex: gIdx,
        yAxisIndex: hrYAxisIdx,
        showSymbol: false,
        connectNulls: false,
        smooth: 0.15,
        lineStyle: { width: 1.8, color: "#E85D3F" },
        itemStyle: { color: "#E85D3F" },
        markArea: {
          silent: true,
          data: [
            ...hrZoneAreas,
            ...hrMaskAreas.map(([s, e]) => [
              { ...s, itemStyle: { color: "rgba(100, 116, 139, 0.24)" } },
              e,
            ]),
          ],
        },
        data: series.hr,
      });
      gIdx += 1;
    }

    // Panel 2: Elevation Profile
    if (hasAlt) {
      grids.push({ left: leftPad, right: rightPad, ...panelSpecs[gIdx] });
      xAxes.push({
        type: "category",
        gridIndex: gIdx,
        data: xLabels,
        boundaryGap: false,
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#7B8794", fontSize: 10 },
      });
      const altYAxisIdx = yAxes.length;
      yAxes.push({
        type: "value",
        gridIndex: gIdx,
        scale: true,
        splitNumber: 2,
        name: isNarrow ? "海拔" : "海拔 m",
        nameGap: 8,
        nameTextStyle: { color: "#0D9488", fontSize: 10, fontWeight: 600, align: "right" },
        splitLine: { lineStyle: { color: "#F1F5F9" } },
        axisLabel: { color: "#64748B", fontSize: 10 },
      });
      chartSeries.push({
        name: "海拔 (m)",
        type: "line",
        xAxisIndex: gIdx,
        yAxisIndex: altYAxisIdx,
        showSymbol: false,
        connectNulls: false,
        smooth: 0.2,
        lineStyle: { width: 1.5, color: "#0D9488" },
        itemStyle: { color: "#0D9488" },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "rgba(13, 148, 136, 0.26)" },
            { offset: 1, color: "rgba(13, 148, 136, 0.03)" },
          ]),
        },
        data: series.alt,
      });
    }

    const allXIndices = xAxes.map((_, idx) => idx);
    const dataZoom: Record<string, unknown>[] = [
      {
        type: "slider",
        xAxisIndex: allXIndices,
        bottom: 4,
        height: isNarrow ? 28 : 22,
        borderColor: "#E2E8F0",
        fillerColor: "rgba(37, 99, 235, 0.14)",
        handleSize: isNarrow ? "115%" : "100%",
        handleStyle: { color: "#2563EB", borderColor: "#FFFFFF" },
        textStyle: { color: "#64748B", fontSize: 10 },
        filterMode: "none",
      },
    ];
    // Enable wheel/drag inside zoom on desktop; omit on narrow mobile to prevent vertical scroll-trapping
    if (!isNarrow) {
      dataZoom.unshift({
        type: "inside",
        xAxisIndex: allXIndices,
        filterMode: "none",
      });
    }

    return {
      animation: false,
      axisPointer: {
        link: [{ xAxisIndex: "all" }],
        lineStyle: { color: "#64748B", width: 1, type: "dashed" },
      },
      tooltip: {
        ...TOOLTIP_BASE,
        trigger: "axis",
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [];
          if (!list.length) return "";
          const idx = (list[0] as { dataIndex?: number }).dataIndex ?? 0;
          const tVal = series.t[idx];
          const distVal = series.dist_m[idx];
          const paceVal = series.pace_s_km[idx];
          const gapVal = series.gap_s_km[idx];
          const hrVal = series.hr[idx];
          const pwrVal = series.power[idx];
          const spmVal = series.spm[idx];
          const altVal = series.alt[idx];
          const gradeVal = series.grade[idx];
          const masked = series.hr_masked[idx] === 1;
          const phase = series.phase[idx];

          if (phase === "pause") {
            return `${formatDuration(tVal)} · 计时暂停`;
          }

          const lines = [
            `时间 ${formatDuration(tVal)}${distVal != null ? `  ·  ${(distVal / 1000).toFixed(2)} km` : ""}`,
            `配速 ${formatPace(paceVal)}/km${gapVal != null ? `  ·  GAP ${formatPace(gapVal)}/km` : ""}`,
          ];
          if (hrVal != null || masked) {
            lines.push(
              masked
                ? "心率 异常波动已过滤"
                : `心率 ${Math.round(hrVal as number)} bpm`
            );
          }
          const extras: string[] = [];
          if (pwrVal != null) extras.push(`功率 ${Math.round(pwrVal)} W`);
          if (spmVal != null) extras.push(`步频 ${Math.round(spmVal)} spm`);
          if (altVal != null) {
            extras.push(
              `海拔 ${altVal.toFixed(1)} m${gradeVal != null ? ` (${gradeVal >= 0 ? "+" : ""}${gradeVal.toFixed(1)}%)` : ""}`
            );
          }
          if (extras.length) lines.push(extras.join("  ·  "));
          return lines.join("\n");
        },
      },
      grid: grids,
      xAxis: xAxes,
      yAxis: yAxes,
      dataZoom,
      series: chartSeries,
    };
  }, [series, xMode, paceMode, overlayMetric, hasHr, hasAlt, hasOverlay, isNarrow]);

  return (
    <EChartCanvas
      option={option}
      className={
        hasHr && hasAlt
          ? "h-[410px] sm:h-[465px] w-full"
          : hasHr || hasAlt
            ? "h-[315px] sm:h-[340px] w-full"
            : "h-[235px] sm:h-[250px] w-full"
      }
      onNarrowChange={setIsNarrow}
      onInit={(chart) => {
        const onPointer = (rawEv: unknown) => {
          const ev = rawEv as { axesInfo?: { value?: number }[] };
          const idx = ev.axesInfo?.[0]?.value;
          if (idx == null || !Number.isFinite(idx)) return;
          const tVal = seriesRef.current.t[Math.round(idx)];
          if (tVal != null) hoverRef.current?.(tVal);
        };
        const onOut = () => hoverRef.current?.(null);
        const onZoom = (rawEv: unknown) => {
          const ev = rawEv as {
            start?: number;
            end?: number;
            batch?: { start?: number; end?: number }[];
          };
          const item = ev.batch?.[0] ?? ev;
          const startPct = item.start ?? 0;
          const endPct = item.end ?? 100;
          const cur = seriesRef.current;
          if (!cur.t.length || !zoomRef.current) return;
          if (cur.mode === "overview" && endPct - startPct <= 65 && cur.total_duration_s > 900) {
            const loIdx = Math.max(0, Math.floor((startPct / 100) * (cur.t.length - 1)));
            const hiIdx = Math.min(cur.t.length - 1, Math.ceil((endPct / 100) * (cur.t.length - 1)));
            const s0 = cur.t[loIdx];
            const s1 = cur.t[hiIdx];
            if (zoomTimerRef.current) window.clearTimeout(zoomTimerRef.current);
            zoomTimerRef.current = window.setTimeout(() => {
              zoomRef.current?.(s0, s1);
            }, 350);
          }
        };
        chart.on("updateAxisPointer", onPointer);
        chart.on("globalout", onOut);
        chart.on("datazoom", onZoom);
        return () => {
          if (zoomTimerRef.current) window.clearTimeout(zoomTimerRef.current);
          chart.off("updateAxisPointer", onPointer);
          chart.off("globalout", onOut);
          chart.off("datazoom", onZoom);
        };
      }}
    />
  );
}
