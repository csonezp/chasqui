import { useEffect, useMemo, useState } from "react";
import {
  api,
  type Command,
  formatDuration,
  formatPace,
  type TreadmillCalibrationInfo,
  useData,
} from "../api";
import { CloseIcon, RefreshIcon, SlidersIcon } from "./Icons";
import { StatusPill } from "./UiPrimitives";

type DistanceRow = { id: string; distance_km: string; speed_kmh: string };
type TimeRow = {
  id: string;
  start_str: string;
  end_str: string;
  speed_kmh: string;
  watch_speed_kmh?: number;
  avg_hr?: number | null;
};

function fmtClock(sec: number): string {
  const s = Math.max(0, Math.round(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function parseClock(text: string): number | null {
  const clean = text.trim();
  if (!clean) return null;
  if (/^\d+(?:\.\d+)?$/.test(clean)) return Number(clean);
  const parts = clean.split(":").map((p) => p.trim());
  if (parts.some((p) => !/^\d+(?:\.\d+)?$/.test(p))) return null;
  if (parts.length === 2) return Number(parts[0]) * 60 + Number(parts[1]);
  if (parts.length === 3) return Number(parts[0]) * 3600 + Number(parts[1]) * 60 + Number(parts[2]);
  return null;
}

function parseShorthand(input: string): DistanceRow[] | null {
  const tokens = input
    .split(/[,，;；\n]+/)
    .map((t) => t.trim())
    .filter(Boolean);
  if (!tokens.length) return null;
  const rows: DistanceRow[] = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const m = tokens[i].match(
      /^(\d+(?:\.\d+)?)\s*(?:km|公里|k)?\s*[@×*xX/]\s*(\d+(?:\.\d+)?)\s*(?:km\/h|kph)?$/i
    );
    if (!m) return null;
    rows.push({ id: `q-${Date.now()}-${i}`, distance_km: m[1], speed_kmh: m[2] });
  }
  return rows;
}

export function TreadmillCalibrationPanel({
  activityId,
  command,
  onClose,
}: {
  activityId: string;
  command: Command;
  onClose: () => void;
}) {
  const query = useData<TreadmillCalibrationInfo>(
    `/activities/${activityId}/treadmill-calibration`,
    0
  );
  const info = query.data;

  const [tab, setTab] = useState<"distance_segments" | "time_segments">("distance_segments");
  const [distRows, setDistRows] = useState<DistanceRow[]>([]);
  const [timeRows, setTimeRows] = useState<TimeRow[]>([]);
  const [quickInput, setQuickInput] = useState("");
  const [cascade, setCascade] = useState(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [initialized, setInitialized] = useState(false);

  useEffect(() => {
    setInitialized(false);
  }, [activityId]);

  useEffect(() => {
    if (!info || initialized) return;
    const saved = info.saved_config;
    const plateaus = info.detected_plateaus ?? [];

    if (saved?.mode === "time_segments" && saved.segments?.length) {
      setTab("time_segments");
      setTimeRows(
        saved.segments.map((s, idx) => ({
          id: `t-${idx}`,
          start_str: fmtClock(s.start_s ?? 0),
          end_str: fmtClock(s.end_s ?? info.moving_duration_s),
          speed_kmh: String(s.speed_kmh),
          watch_speed_kmh: plateaus[idx]?.watch_speed_kmh,
          avg_hr: plateaus[idx]?.avg_hr,
        }))
      );
    } else if (plateaus.length) {
      setTimeRows(
        plateaus.map((p, idx) => ({
          id: `p-${idx}`,
          start_str: fmtClock(p.start_s),
          end_str: fmtClock(p.end_s),
          speed_kmh: String(Number(p.auto_speed_kmh.toFixed(1))),
          watch_speed_kmh: p.watch_speed_kmh,
          avg_hr: p.avg_hr,
        }))
      );
    } else {
      const avgKmh =
        info.moving_duration_s > 0
          ? Number(((info.calibrated_distance_m / info.moving_duration_s) * 3.6).toFixed(1))
          : 10.0;
      setTimeRows([
        {
          id: "p-0",
          start_str: "00:00",
          end_str: fmtClock(info.moving_duration_s),
          speed_kmh: String(avgKmh),
        },
      ]);
    }

    if (saved?.mode === "distance_segments" && saved.segments?.length) {
      setTab("distance_segments");
      setDistRows(
        saved.segments.map((s, idx) => ({
          id: `d-${idx}`,
          distance_km: String(Number(((s.distance_m ?? 1000) / 1000).toFixed(2))),
          speed_kmh: String(s.speed_kmh),
        }))
      );
    } else if (plateaus.length) {
      setDistRows(
        plateaus.map((p, idx) => ({
          id: `d-${idx}`,
          distance_km: String(Number(Math.max(0.1, p.estimated_distance_m / 1000).toFixed(2))),
          speed_kmh: String(Number(p.auto_speed_kmh.toFixed(1))),
        }))
      );
    } else {
      const avgKmh =
        info.moving_duration_s > 0
          ? Number(((info.calibrated_distance_m / info.moving_duration_s) * 3.6).toFixed(1))
          : 10.0;
      setDistRows([
        {
          id: "d-0",
          distance_km: String(Number((info.calibrated_distance_m / 1000).toFixed(2))),
          speed_kmh: String(avgKmh),
        },
      ]);
    }

    setInitialized(true);
  }, [info, initialized]);

  const distSummary = useMemo(() => {
    let totalKm = 0;
    let theoSec = 0;
    for (const r of distRows) {
      const d = Number(r.distance_km);
      const s = Number(r.speed_kmh);
      if (Number.isFinite(d) && d > 0 && Number.isFinite(s) && s >= 3) {
        totalKm += d;
        theoSec += (d / s) * 3600;
      }
    }
    return { totalKm, theoSec };
  }, [distRows]);

  function applyQuickInput() {
    const parsed = parseShorthand(quickInput);
    if (!parsed) {
      setError("速填格式示例：1@9.9, 3@12, 2@14, 1@10（公里@时速，用逗号分隔）");
      return;
    }
    setError("");
    setDistRows(parsed);
  }

  function resetPlateaus() {
    if (!info?.detected_plateaus?.length) return;
    setError("");
    setTimeRows(
      info.detected_plateaus.map((p, idx) => ({
        id: `p-${Date.now()}-${idx}`,
        start_str: fmtClock(p.start_s),
        end_str: fmtClock(p.end_s),
        speed_kmh: String(Number(p.auto_speed_kmh.toFixed(1))),
        watch_speed_kmh: p.watch_speed_kmh,
        avg_hr: p.avg_hr,
      }))
    );
  }

  async function submitManual() {
    setError("");
    let payload: Record<string, unknown>;
    if (tab === "distance_segments") {
      const segments = [];
      for (let i = 0; i < distRows.length; i += 1) {
        const dKm = Number(distRows[i].distance_km);
        const spd = Number(distRows[i].speed_kmh);
        if (!Number.isFinite(dKm) || dKm < 0.05 || dKm > 100) {
          setError(`第 ${i + 1} 段距离需在 0.05–100 km 之间`);
          return;
        }
        if (!Number.isFinite(spd) || spd < 3 || spd > 26) {
          setError(`第 ${i + 1} 段时速需在 3.0–26.0 km/h 之间`);
          return;
        }
        segments.push({ distance_m: Math.round(dKm * 10000) / 10, speed_kmh: spd });
      }
      if (!segments.length) {
        setError("请至少保留 1 个距离分段");
        return;
      }
      payload = { mode: "distance_segments", segments, cascade };
    } else {
      const segments = [];
      let prevEnd = -1;
      for (let i = 0; i < timeRows.length; i += 1) {
        const startS = parseClock(timeRows[i].start_str);
        const endS = parseClock(timeRows[i].end_str);
        const spd = Number(timeRows[i].speed_kmh);
        if (startS == null || endS == null || endS <= startS) {
          setError(`第 ${i + 1} 段起止时间无效（支持 mm:ss 或秒数）`);
          return;
        }
        if (prevEnd >= 0 && startS < prevEnd - 1) {
          setError(`第 ${i + 1} 段与前一段存在时间重叠`);
          return;
        }
        if (!Number.isFinite(spd) || spd < 3 || spd > 26) {
          setError(`第 ${i + 1} 段时速需在 3.0–26.0 km/h 之间`);
          return;
        }
        prevEnd = endS;
        segments.push({ start_s: startS, end_s: endS, speed_kmh: spd });
      }
      if (!segments.length) {
        setError("请至少保留 1 个时间平台");
        return;
      }
      payload = { mode: "time_segments", segments, cascade };
    }

    setSaving(true);
    try {
      const ok = await command("跑步机分段校准已提交，正在重建曲线与分段", () =>
        api(`/activities/${activityId}/treadmill-calibration`, "PATCH", payload)
      );
      if (ok) onClose();
    } finally {
      setSaving(false);
    }
  }

  async function resetToAuto() {
    setError("");
    setSaving(true);
    try {
      const ok = await command("已恢复跑步机生理先验自动纠偏并排队重评", () =>
        api(`/activities/${activityId}/treadmill-calibration`, "PATCH", {
          mode: "auto",
          cascade,
        })
      );
      if (ok) onClose();
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="rounded-2xl border border-blue-200/80 bg-slate-50/90 p-3.5 sm:p-4 space-y-3.5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 text-xs font-bold text-ink">
              <SlidersIcon size={13} className="text-road" />
              跑步机分段时速校准
            </span>
            {info?.mode && info.mode !== "auto" ? (
              <StatusPill tone="coral">当前：手动分段校准</StatusPill>
            ) : info?.active_calibration?.method === "auto_physio" ||
              info?.auto_preview?.method === "auto_physio" ? (
              <StatusPill tone="info">当前：生理先验自动纠偏</StatusPill>
            ) : (
              <StatusPill tone="neutral">当前：总距等比校准</StatusPill>
            )}
          </div>
          <p className="text-[11px] text-ink-subtle leading-relaxed">
            系统默认使用心率动力学自动纠正腕表在高速段的非线性漂移；若你记得跑带设置时速，可在此直接录入精确还原每公里配速、步幅与功率。
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="收起跑步机校准面板"
          className="rounded-lg border border-slate-200 bg-white p-1.5 text-ink-muted hover:text-ink transition"
        >
          <CloseIcon size={14} />
        </button>
      </div>

      {query.isLoading && !info ? (
        <div className="py-6 text-center text-xs text-ink-subtle">
          正在分析 FIT 原始速度平台与心率动力学…
        </div>
      ) : !info ? (
        <div className="py-4 text-center text-xs text-amber-800">
          未能加载跑步机原始轨迹信息，请稍后重试。
        </div>
      ) : (
        <>
          {/* Compact telemetry summary */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-xl bg-white border border-slate-200/80 px-3 py-2 text-[11px] font-mono tabular-nums text-ink-muted">
            {info.raw_stream_distance_m != null && (
              <span>
                手表原估 <strong className="text-ink">{(info.raw_stream_distance_m / 1000).toFixed(2)} km</strong>
              </span>
            )}
            <span>
              当前总距 <strong className="text-ink">{(info.calibrated_distance_m / 1000).toFixed(2)} km</strong>
            </span>
            <span>
              移动时长 <strong className="text-ink">{formatDuration(info.moving_duration_s)}</strong>
            </span>
            {info.auto_preview?.method === "auto_physio" && info.auto_preview.hinge_kmh != null && (
              <span className="font-sans text-road">
                自动纠偏检测：拐点 {info.auto_preview.hinge_kmh} km/h · 斜率 ×
                {Number(info.auto_preview.slope_k ?? 1).toFixed(2)} · HR 拟合 RMSE{" "}
                {info.auto_preview.base_rmse}→{info.auto_preview.opt_rmse} bpm
              </span>
            )}
          </div>

          {/* Mode tabs */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex rounded-xl bg-white border border-slate-200 p-0.5 text-xs font-medium">
              <button
                type="button"
                onClick={() => {
                  setTab("distance_segments");
                  setError("");
                }}
                className={`rounded-lg px-3 py-1.5 transition ${
                  tab === "distance_segments"
                    ? "bg-road text-white font-semibold shadow-sm"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                按距离 + 时速（推荐）
              </button>
              <button
                type="button"
                onClick={() => {
                  setTab("time_segments");
                  setError("");
                }}
                className={`rounded-lg px-3 py-1.5 transition ${
                  tab === "time_segments"
                    ? "bg-road text-white font-semibold shadow-sm"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                按检测平台（{info.detected_plateaus.length || timeRows.length} 段）
              </button>
            </div>

            {tab === "time_segments" && info.detected_plateaus.length > 0 && (
              <button
                type="button"
                onClick={resetPlateaus}
                className="text-[11px] font-medium text-road hover:underline"
              >
                恢复自动检测平台
              </button>
            )}
          </div>

          {tab === "distance_segments" ? (
            <div className="space-y-3">
              {/* Quick shorthand input */}
              <div className="flex flex-col sm:flex-row gap-2">
                <input
                  type="text"
                  value={quickInput}
                  onChange={(e) => setQuickInput(e.target.value)}
                  placeholder="快捷速填，如：1@9.9, 3@12, 2@14, 1@10（公里@时速）"
                  className="flex-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs text-ink placeholder:text-ink-subtle focus:border-road focus:outline-none font-mono"
                />
                <button
                  type="button"
                  onClick={applyQuickInput}
                  className="btn-secondary py-1.5 px-3 text-xs shrink-0"
                >
                  一键解析填入
                </button>
              </div>

              <div className="space-y-2">
                {distRows.map((row, idx) => {
                  const spdNum = Number(row.speed_kmh);
                  const pacePreview =
                    Number.isFinite(spdNum) && spdNum >= 3 ? `${formatPace(3600 / spdNum)}/km` : "—";
                  return (
                    <div
                      key={row.id}
                      className="grid grid-cols-12 items-center gap-2 rounded-xl bg-white border border-slate-200/80 px-2.5 py-2 text-xs"
                    >
                      <span className="col-span-2 sm:col-span-1 font-mono font-semibold text-ink-subtle">
                        #{idx + 1}
                      </span>
                      <label className="col-span-4 sm:col-span-4 flex items-center gap-1.5">
                        <input
                          type="number"
                          step="0.1"
                          min="0.05"
                          max="100"
                          aria-label={`第 ${idx + 1} 段距离 (km)`}
                          value={row.distance_km}
                          onChange={(e) =>
                            setDistRows((prev) =>
                              prev.map((item) =>
                                item.id === row.id ? { ...item, distance_km: e.target.value } : item
                              )
                            )
                          }
                          className="w-full rounded-lg border border-slate-200 px-2 py-1 font-mono text-xs text-ink focus:border-road focus:outline-none"
                        />
                        <span className="text-[11px] text-ink-subtle shrink-0">km</span>
                      </label>
                      <label className="col-span-4 sm:col-span-4 flex items-center gap-1.5">
                        <input
                          type="number"
                          step="0.1"
                          min="3"
                          max="26"
                          aria-label={`第 ${idx + 1} 段时速 (km/h)`}
                          value={row.speed_kmh}
                          onChange={(e) =>
                            setDistRows((prev) =>
                              prev.map((item) =>
                                item.id === row.id ? { ...item, speed_kmh: e.target.value } : item
                              )
                            )
                          }
                          className="w-full rounded-lg border border-slate-200 px-2 py-1 font-mono text-xs text-ink focus:border-road focus:outline-none"
                        />
                        <span className="text-[11px] text-ink-subtle shrink-0">km/h</span>
                      </label>
                      <span className="hidden sm:block sm:col-span-2 text-right font-mono text-[11px] text-ink-muted tabular-nums">
                        {pacePreview}
                      </span>
                      <div className="col-span-2 sm:col-span-1 text-right">
                        <button
                          type="button"
                          disabled={distRows.length <= 1}
                          onClick={() =>
                            setDistRows((prev) => prev.filter((item) => item.id !== row.id))
                          }
                          className="text-[11px] text-ink-subtle hover:text-coral disabled:opacity-30"
                        >
                          删除
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                <button
                  type="button"
                  onClick={() =>
                    setDistRows((prev) => [
                      ...prev,
                      {
                        id: `d-${Date.now()}`,
                        distance_km: "1.0",
                        speed_kmh: prev[prev.length - 1]?.speed_kmh || "10.0",
                      },
                    ])
                  }
                  className="font-semibold text-road hover:underline"
                >
                  + 添加分段
                </button>
                <span className="font-mono text-ink-muted tabular-nums">
                  合计 {distSummary.totalKm.toFixed(2)} km · 理论稳态{" "}
                  {formatDuration(distSummary.theoSec)}
                  {info.moving_duration_s > 0 && distSummary.theoSec > 0
                    ? `（与实测差 ${info.moving_duration_s - distSummary.theoSec >= 0 ? "+" : ""}${Math.round(info.moving_duration_s - distSummary.theoSec)}s）`
                    : ""}
                </span>
              </div>
            </div>
          ) : (
            <div className="space-y-2.5">
              <div className="space-y-2">
                {timeRows.map((row, idx) => {
                  const spdNum = Number(row.speed_kmh);
                  const pacePreview =
                    Number.isFinite(spdNum) && spdNum >= 3 ? `${formatPace(3600 / spdNum)}/km` : "—";
                  return (
                    <div
                      key={row.id}
                      className="grid grid-cols-12 items-center gap-2 rounded-xl bg-white border border-slate-200/80 px-2.5 py-2 text-xs"
                    >
                      <span className="col-span-2 sm:col-span-1 font-mono font-semibold text-ink-subtle">
                        P{idx + 1}
                      </span>
                      <div className="col-span-5 sm:col-span-4 flex items-center gap-1 font-mono">
                        <input
                          type="text"
                          aria-label={`平台 ${idx + 1} 开始时间`}
                          value={row.start_str}
                          onChange={(e) =>
                            setTimeRows((prev) =>
                              prev.map((item) =>
                                item.id === row.id ? { ...item, start_str: e.target.value } : item
                              )
                            )
                          }
                          className="w-16 rounded-lg border border-slate-200 px-1.5 py-1 text-center text-xs text-ink focus:border-road focus:outline-none"
                        />
                        <span className="text-ink-subtle">–</span>
                        <input
                          type="text"
                          aria-label={`平台 ${idx + 1} 结束时间`}
                          value={row.end_str}
                          onChange={(e) =>
                            setTimeRows((prev) =>
                              prev.map((item) =>
                                item.id === row.id ? { ...item, end_str: e.target.value } : item
                              )
                            )
                          }
                          className="w-16 rounded-lg border border-slate-200 px-1.5 py-1 text-center text-xs text-ink focus:border-road focus:outline-none"
                        />
                      </div>
                      <label className="col-span-4 sm:col-span-3 flex items-center gap-1">
                        <input
                          type="number"
                          step="0.1"
                          min="3"
                          max="26"
                          aria-label={`平台 ${idx + 1} 实设时速`}
                          value={row.speed_kmh}
                          onChange={(e) =>
                            setTimeRows((prev) =>
                              prev.map((item) =>
                                item.id === row.id ? { ...item, speed_kmh: e.target.value } : item
                              )
                            )
                          }
                          className="w-full rounded-lg border border-slate-200 px-2 py-1 font-mono text-xs text-ink focus:border-road focus:outline-none"
                        />
                        <span className="text-[11px] text-ink-subtle shrink-0">km/h</span>
                      </label>
                      <span className="hidden sm:block sm:col-span-3 text-right font-mono text-[11px] text-ink-subtle tabular-nums">
                        {pacePreview}
                        {row.watch_speed_kmh != null && ` · 表${row.watch_speed_kmh.toFixed(1)}`}
                        {row.avg_hr != null && ` · ${Math.round(row.avg_hr)}bpm`}
                      </span>
                      <div className="col-span-1 text-right">
                        <button
                          type="button"
                          disabled={timeRows.length <= 1}
                          onClick={() =>
                            setTimeRows((prev) => prev.filter((item) => item.id !== row.id))
                          }
                          className="text-[11px] text-ink-subtle hover:text-coral disabled:opacity-30"
                        >
                          删
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>

              <button
                type="button"
                onClick={() =>
                  setTimeRows((prev) => {
                    const last = prev[prev.length - 1];
                    return [
                      ...prev,
                      {
                        id: `t-${Date.now()}`,
                        start_str: last?.end_str || "00:00",
                        end_str: fmtClock(info.moving_duration_s),
                        speed_kmh: last?.speed_kmh || "10.0",
                      },
                    ];
                  })
                }
                className="text-[11px] font-semibold text-road hover:underline"
              >
                + 添加时间平台
              </button>
            </div>
          )}

          {error && (
            <p className="rounded-lg border border-coral-border bg-coral-soft px-3 py-1.5 text-xs text-coral">
              {error}
            </p>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2.5 pt-2 border-t border-slate-200/70">
            <label className="inline-flex items-center gap-1.5 text-xs text-ink-muted cursor-pointer select-none">
              <input
                type="checkbox"
                className="h-3.5 w-3.5 rounded border-slate-300 accent-coral"
                checked={cascade}
                onChange={(e) => setCascade(e.target.checked)}
              />
              同时重评后续能力曲线
            </label>

            <div className="flex flex-wrap items-center gap-2">
              {info.mode !== "auto" && (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void resetToAuto()}
                  className="btn-secondary py-1.5 px-3 text-xs"
                >
                  恢复自动纠偏
                </button>
              )}
              <button
                type="button"
                disabled={saving}
                onClick={() => void submitManual()}
                className="btn-primary py-1.5 px-3.5 text-xs"
              >
                <RefreshIcon size={12} className={saving ? "animate-spin" : ""} />
                应用分段校准并重评
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
