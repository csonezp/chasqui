import { useEffect, useMemo, useRef, useState } from "react";
import {
  type ActivityTrack,
  formatDuration,
  formatPace,
  type TrackPoint,
} from "../api";
import { CloseIcon, LayersIcon, MapPinIcon, ShieldIcon } from "./Icons";
import { ConfirmModal, StatusPill } from "./UiPrimitives";

type ColorMetric = "pace" | "hr" | "power" | "alt";
type TileMode = "offline" | "osm" | "amap";

const METRIC_LABELS: Record<ColorMetric, string> = {
  pace: "配速",
  hr: "心率",
  power: "功率",
  alt: "海拔",
};

const TILE_LABELS: Record<TileMode, string> = {
  offline: "纯离线轨迹",
  osm: "OpenStreetMap",
  amap: "高德底图",
};

// Web Mercator helpers for exact offline & slippy tile alignment
function lonToTileX(lon: number, z: number): number {
  return ((lon + 180) / 360) * Math.pow(2, z);
}

function latToTileY(lat: number, z: number): number {
  const rad = (lat * Math.PI) / 180;
  return (
    ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) *
    Math.pow(2, z)
  );
}

function tileUrl(mode: TileMode, z: number, x: number, y: number): string {
  if (mode === "amap") {
    const server = ((x + y) % 4) + 1;
    return `https://webrd0${server}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x=${x}&y=${y}&z=${z}`;
  }
  return `https://tile.openstreetmap.org/${z}/${x}/${y}.png`;
}

// Perceptual 5-stop color ramp: emerald -> teal -> amber -> coral -> crimson
function rampColor(ratio: number, invert = false): string {
  const t = Math.max(0, Math.min(1, invert ? 1 - ratio : ratio));
  const stops: [number, number, number][] = [
    [16, 185, 129], // #10B981
    [13, 148, 136], // #0D9488
    [245, 158, 11], // #F59E0B
    [232, 93, 63],  // #E85D3F
    [220, 38, 38],  // #DC2626
  ];
  const scaled = t * (stops.length - 1);
  const lo = Math.floor(scaled);
  const hi = Math.min(stops.length - 1, lo + 1);
  const f = scaled - lo;
  const r = Math.round(stops[lo][0] + (stops[hi][0] - stops[lo][0]) * f);
  const g = Math.round(stops[lo][1] + (stops[hi][1] - stops[lo][1]) * f);
  const b = Math.round(stops[lo][2] + (stops[hi][2] - stops[lo][2]) * f);
  return `rgb(${r},${g},${b})`;
}

function metricValue(pt: TrackPoint, metric: ColorMetric): number | null {
  if (metric === "pace") return pt.pace;
  if (metric === "hr") return pt.hr;
  if (metric === "power") return pt.power;
  return pt.alt;
}

function formatMetricVal(val: number | null, metric: ColorMetric): string {
  if (val == null || !Number.isFinite(val)) return "—";
  if (metric === "pace") return `${formatPace(val)}/km`;
  if (metric === "hr") return `${Math.round(val)} bpm`;
  if (metric === "power") return `${Math.round(val)} W`;
  return `${Math.round(val)} m`;
}

export function TrackMap({
  trackData,
  hoverTime,
  onHoverTime,
}: {
  trackData: ActivityTrack;
  hoverTime: number | null;
  onHoverTime?: (t: number | null) => void;
}) {
  const [metric, setMetric] = useState<ColorMetric>("pace");
  const [tileMode, setTileMode] = useState<TileMode>("offline");
  const [pendingTileMode, setPendingTileMode] = useState<TileMode | null>(null);
  const [tileConsentGiven, setTileConsentGiven] = useState(false);
  const [localHoverIdx, setLocalHoverIdx] = useState<number | null>(null);
  const [tileTick, setTileTick] = useState(0);

  const canvasRef = useRef<HTMLCanvasElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const tileCacheRef = useRef<Map<string, HTMLImageElement>>(new Map());
  const screenPtsRef = useRef<{ x: number; y: number; pt: TrackPoint }[]>([]);
  const [canvasSize, setCanvasSize] = useState({ width: 460, height: 380 });

  const availableMetrics = useMemo(() => {
    const pts = trackData.track;
    return {
      pace: pts.some((p) => p.pace != null),
      hr: pts.some((p) => p.hr != null),
      power: pts.some((p) => p.power != null),
      alt: pts.some((p) => p.alt != null),
    };
  }, [trackData.track]);

  // Compute robust metric bounds (5th–95th percentile so outliers don't flatten colors)
  const metricBounds = useMemo(() => {
    const vals = trackData.track
      .map((pt) => metricValue(pt, metric))
      .filter((v): v is number => v != null && Number.isFinite(v))
      .sort((a, b) => a - b);
    if (!vals.length) return { min: 0, max: 1 };
    const p05 = vals[Math.floor(vals.length * 0.05)];
    const p95 = vals[Math.min(vals.length - 1, Math.ceil(vals.length * 0.95))];
    return { min: p05, max: p95 > p05 ? p95 : p05 + 1 };
  }, [trackData.track, metric]);

  // Observe container resize
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const obs = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (rect && rect.width > 0) {
        const isSmall = rect.width < 430;
        setCanvasSize({
          width: Math.round(rect.width),
          height: isSmall
            ? Math.max(255, Math.min(325, Math.round(rect.width * 0.8)))
            : Math.max(320, Math.min(430, Math.round(rect.width * 0.78))),
        });
      }
    });
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  // Resolve active highlight point (from FitTelemetryChart hoverTime OR direct canvas mouse hover)
  const activePoint = useMemo(() => {
    const pts = trackData.track;
    if (!pts.length) return null;
    if (localHoverIdx != null && pts[localHoverIdx]) return pts[localHoverIdx];
    if (hoverTime == null) return null;
    let best = pts[0];
    let bestDiff = Math.abs(pts[0].t - hoverTime);
    for (let i = 1; i < pts.length; i += 1) {
      const diff = Math.abs(pts[i].t - hoverTime);
      if (diff < bestDiff) {
        best = pts[i];
        bestDiff = diff;
      }
    }
    return best;
  }, [trackData.track, localHoverIdx, hoverTime]);

  // Main Canvas render loop (100% offline by default; optional viewport-only tiles on opt-in)
  useEffect(() => {
    const canvas = canvasRef.current;
    const pts = trackData.track;
    if (!canvas || !pts.length) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const { width, height } = canvasSize;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // 1. Fit Web Mercator zoom to bounding box
    let minLat = Infinity;
    let maxLat = -Infinity;
    let minLon = Infinity;
    let maxLon = -Infinity;
    for (const pt of pts) {
      if (pt.lat < minLat) minLat = pt.lat;
      if (pt.lat > maxLat) maxLat = pt.lat;
      if (pt.lon < minLon) minLon = pt.lon;
      if (pt.lon > maxLon) maxLon = pt.lon;
    }

    const pad = 42;
    const usableW = Math.max(60, width - pad * 2);
    const usableH = Math.max(60, height - pad * 2);
    const centerLat = (minLat + maxLat) / 2;
    const centerLon = (minLon + maxLon) / 2;

    let zoom = 16;
    for (let z = 17; z >= 8; z -= 1) {
      const dx = Math.abs(lonToTileX(maxLon, z) - lonToTileX(minLon, z)) * 256;
      const dy = Math.abs(latToTileY(minLat, z) - latToTileY(maxLat, z)) * 256;
      if (dx <= usableW && dy <= usableH) {
        zoom = z;
        break;
      }
      zoom = z;
    }

    const worldScale = tileMode === "offline"
      ? (() => {
          const dx = Math.max(1e-6, Math.abs(lonToTileX(maxLon, zoom) - lonToTileX(minLon, zoom)) * 256);
          const dy = Math.max(1e-6, Math.abs(latToTileY(minLat, zoom) - latToTileY(maxLat, zoom)) * 256);
          return Math.min(usableW / dx, usableH / dy);
        })()
      : 1;

    const cTx = lonToTileX(centerLon, zoom);
    const cTy = latToTileY(centerLat, zoom);
    const project = (lat: number, lon: number) => ({
      x: width / 2 + (lonToTileX(lon, zoom) - cTx) * 256 * worldScale,
      y: height / 2 + (latToTileY(lat, zoom) - cTy) * 256 * worldScale,
    });

    // 2. Background: clean editorial topographic canvas OR opt-in slippy tiles (viewport only)
    ctx.fillStyle = "#F8FAFC";
    ctx.fillRect(0, 0, width, height);

    if (tileMode === "offline") {
      // Crisp subtle local coordinate grid (zero network)
      ctx.strokeStyle = "#E2E8F0";
      ctx.lineWidth = 1;
      const step = 44;
      for (let gx = step; gx < width; gx += step) {
        ctx.beginPath();
        ctx.moveTo(gx + 0.5, 0);
        ctx.lineTo(gx + 0.5, height);
        ctx.stroke();
      }
      for (let gy = step; gy < height; gy += step) {
        ctx.beginPath();
        ctx.moveTo(0, gy + 0.5);
        ctx.lineTo(width, gy + 0.5);
        ctx.stroke();
      }
    } else {
      // Strictly viewport-bounded slippy tiles (zero batch prefetch)
      const halfTilesX = width / 2 / 256;
      const halfTilesY = height / 2 / 256;
      const xMin = Math.floor(cTx - halfTilesX);
      const xMax = Math.floor(cTx + halfTilesX);
      const yMin = Math.floor(cTy - halfTilesY);
      const yMax = Math.floor(cTy + halfTilesY);
      const maxIndex = Math.pow(2, zoom) - 1;

      for (let tx = xMin; tx <= xMax; tx += 1) {
        for (let ty = yMin; ty <= yMax; ty += 1) {
          if (tx < 0 || ty < 0 || tx > maxIndex || ty > maxIndex) continue;
          const key = `${tileMode}:${zoom}:${tx}:${ty}`;
          let img = tileCacheRef.current.get(key);
          if (!img) {
            img = new Image();
            img.onload = () => setTileTick((n) => n + 1);
            img.src = tileUrl(tileMode, zoom, tx, ty);
            tileCacheRef.current.set(key, img);
          }
          if (img.complete && img.naturalWidth > 0) {
            const px = Math.round(width / 2 + (tx - cTx) * 256);
            const py = Math.round(height / 2 + (ty - cTy) * 256);
            ctx.drawImage(img, px, py, 256, 256);
          }
        }
      }
      // Subtle translucent veil so colored route stays ultra legible over map labels
      ctx.fillStyle = "rgba(255, 255, 255, 0.22)";
      ctx.fillRect(0, 0, width, height);
    }

    // 3. Project all points
    const projected = pts.map((pt) => ({ ...project(pt.lat, pt.lon), pt }));
    screenPtsRef.current = projected;

    // 4. Outer track halo for depth & contrast
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    projected.forEach((p, idx) => {
      if (idx === 0) ctx.moveTo(p.x, p.y);
      else ctx.lineTo(p.x, p.y);
    });
    ctx.strokeStyle = tileMode === "offline" ? "rgba(22, 32, 42, 0.14)" : "rgba(255, 255, 255, 0.92)";
    ctx.lineWidth = 7.5;
    ctx.stroke();

    // 5. Color-graded route segments
    const invertRamp = metric === "pace"; // Faster pace = lower s/km = warmer/higher intensity
    for (let i = 1; i < projected.length; i += 1) {
      const a = projected[i - 1];
      const b = projected[i];
      // Do not bridge huge teleportation/pause jumps
      if (b.pt.t - a.pt.t > 60) continue;
      const val = metricValue(b.pt, metric);
      const ratio =
        val != null ? (val - metricBounds.min) / (metricBounds.max - metricBounds.min) : 0.5;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.strokeStyle = val != null ? rampColor(ratio, invertRamp) : "#64748B";
      ctx.lineWidth = 4;
      ctx.stroke();
    }

    // 6. Complete-km pins (auto-thinned so dense loops remain uncluttered)
    const kmStep = trackData.km_markers.length > 16 ? 5 : trackData.km_markers.length > 8 ? 2 : 1;
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const marker of trackData.km_markers) {
      if (marker.km % kmStep !== 0) continue;
      const p = project(marker.lat, marker.lon);
      ctx.beginPath();
      ctx.arc(p.x, p.y, 9, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(255, 255, 255, 0.95)";
      ctx.fill();
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = "#16202A";
      ctx.stroke();
      ctx.fillStyle = "#16202A";
      ctx.fillText(String(marker.km), p.x, p.y + 0.5);
    }

    // 7. Start & Finish pins (offset cleanly on loop routes so both remain legible)
    const startPt = projected[0];
    const endPt = projected[projected.length - 1];
    const drawEndpoint = (p: { x: number; y: number }, label: string, bg: string) => {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 11, 0, Math.PI * 2);
      ctx.fillStyle = bg;
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#FFFFFF";
      ctx.stroke();
      ctx.fillStyle = "#FFFFFF";
      ctx.font = "700 10px -apple-system, BlinkMacSystemFont, PingFang SC, sans-serif";
      ctx.fillText(label, p.x, p.y + 0.5);
    };
    const endDist = Math.hypot(endPt.x - startPt.x, endPt.y - startPt.y);
    if (endDist < 22) {
      drawEndpoint({ x: startPt.x - 10, y: startPt.y }, "起", "#10B981");
      drawEndpoint({ x: endPt.x + 10, y: endPt.y }, "终", "#16202A");
    } else {
      drawEndpoint(startPt, "起", "#10B981");
      drawEndpoint(endPt, "终", "#16202A");
    }

    // 8. Live hover sync beacon
    if (activePoint) {
      const hp = project(activePoint.lat, activePoint.lon);
      ctx.beginPath();
      ctx.arc(hp.x, hp.y, 12, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(232, 93, 63, 0.25)";
      ctx.fill();
      ctx.beginPath();
      ctx.arc(hp.x, hp.y, 6, 0, Math.PI * 2);
      ctx.fillStyle = "#E85D3F";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#FFFFFF";
      ctx.stroke();
    }

    // 9. Accurate local scale bar (bottom-left)
    const metersPerPixel =
      (156543.03392 * Math.cos((centerLat * Math.PI) / 180)) /
      (Math.pow(2, zoom) * worldScale);
    const niceMeters = [50, 100, 200, 500, 1000, 2000, 5000].find(
      (m) => m / metersPerPixel >= 48 && m / metersPerPixel <= 120
    ) ?? 500;
    const barPx = Math.max(36, Math.min(130, niceMeters / metersPerPixel));
    const bx = 14;
    const by = height - 16;
    ctx.fillStyle = "rgba(255, 255, 255, 0.88)";
    ctx.fillRect(bx - 6, by - 18, barPx + 12, 24);
    ctx.strokeStyle = "#16202A";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(bx, by - 3);
    ctx.lineTo(bx, by);
    ctx.lineTo(bx + barPx, by);
    ctx.lineTo(bx + barPx, by - 3);
    ctx.stroke();
    ctx.fillStyle = "#16202A";
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "left";
    ctx.fillText(niceMeters >= 1000 ? `${niceMeters / 1000} km` : `${niceMeters} m`, bx, by - 10);
  }, [trackData, metric, metricBounds, tileMode, canvasSize, activePoint, tileTick]);

  const handleTileSelection = (next: TileMode) => {
    if (next === "offline" || tileConsentGiven) {
      setTileMode(next);
      return;
    }
    setPendingTileMode(next);
  };

  if (!trackData.has_gps || trackData.track.length === 0) {
    return null;
  }

  return (
    <div className="surface-card overflow-hidden flex flex-col">
      {/* Header Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3">
        <div className="flex items-center gap-2">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-trail-soft text-trail">
            <MapPinIcon size={15} />
          </span>
          <div>
            <h3 className="text-xs font-bold text-ink">GPS 轨迹染色回放</h3>
            <p className="text-[11px] text-ink-subtle">
              {tileMode === "offline"
                ? "离线绘制 · 点按轨迹可与曲线联动"
                : `已叠加 ${TILE_LABELS[tileMode]} 底图`}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* Metric color switcher */}
          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-[11px] font-medium">
            {(["pace", "hr", "power", "alt"] as ColorMetric[])
              .filter((m) => availableMetrics[m])
              .map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setMetric(m)}
                  className={`rounded-md px-2 py-1 transition ${
                    metric === m
                      ? "bg-white text-ink shadow-card font-semibold"
                      : "text-ink-muted hover:text-ink"
                  }`}
                >
                  {METRIC_LABELS[m]}
                </button>
              ))}
          </div>

          {/* Tile overlay switcher */}
          <label className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-ink-muted">
            <LayersIcon size={12} />
            <span className="sr-only">地图底图模式</span>
            <select
              aria-label="叠加在线底图"
              className="bg-transparent text-[11px] font-medium text-ink focus:outline-none"
              value={tileMode}
              onChange={(e) => handleTileSelection(e.target.value as TileMode)}
            >
              <option value="offline">纯离线轨迹（默认）</option>
              <option value="osm">叠加 OpenStreetMap</option>
              <option value="amap">叠加高德地图</option>
            </select>
          </label>
        </div>
      </div>

      {/* Interactive Canvas (supports desktop hover + mobile tap-to-inspect without blocking scroll) */}
      <div ref={containerRef} className="relative flex-1 bg-slate-50">
        <canvas
          ref={canvasRef}
          className="block w-full cursor-crosshair"
          onMouseMove={(e) => {
            const rect = e.currentTarget.getBoundingClientRect();
            const mx = e.clientX - rect.left;
            const my = e.clientY - rect.top;
            let bestIdx = -1;
            let bestDistSq = 32 * 32;
            const list = screenPtsRef.current;
            for (let i = 0; i < list.length; i += 1) {
              const dx = list[i].x - mx;
              const dy = list[i].y - my;
              const d2 = dx * dx + dy * dy;
              if (d2 < bestDistSq) {
                bestDistSq = d2;
                bestIdx = i;
              }
            }
            if (bestIdx >= 0) {
              setLocalHoverIdx(bestIdx);
              onHoverTime?.(list[bestIdx].pt.t);
            } else {
              setLocalHoverIdx(null);
              onHoverTime?.(null);
            }
          }}
          onClick={(e) => {
            const rect = e.currentTarget.getBoundingClientRect();
            const mx = e.clientX - rect.left;
            const my = e.clientY - rect.top;
            let bestIdx = -1;
            let bestDistSq = 44 * 44;
            const list = screenPtsRef.current;
            for (let i = 0; i < list.length; i += 1) {
              const dx = list[i].x - mx;
              const dy = list[i].y - my;
              const d2 = dx * dx + dy * dy;
              if (d2 < bestDistSq) {
                bestDistSq = d2;
                bestIdx = i;
              }
            }
            if (bestIdx >= 0) {
              setLocalHoverIdx(bestIdx);
              onHoverTime?.(list[bestIdx].pt.t);
            } else {
              setLocalHoverIdx(null);
              onHoverTime?.(null);
            }
          }}
          onMouseLeave={() => {
            setLocalHoverIdx(null);
            onHoverTime?.(null);
          }}
        />

        {/* Floating Live Telemetry Pill */}
        {activePoint && (
          <div className="absolute top-3 left-3 right-3 flex justify-start pointer-events-none">
            <div className="pointer-events-auto inline-flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-xl bg-ink/90 px-3 py-1.5 font-mono text-[11px] text-white shadow-float backdrop-blur-sm tabular-nums">
              <span>{formatDuration(activePoint.t)}</span>
              {activePoint.dist != null && (
                <span>{(activePoint.dist / 1000).toFixed(2)} km</span>
              )}
              {activePoint.pace != null && (
                <span className="text-sky-300">{formatPace(activePoint.pace)}/km</span>
              )}
              {activePoint.hr != null && (
                <span className="text-rose-300">{Math.round(activePoint.hr)} bpm</span>
              )}
              {activePoint.power != null && (
                <span className="text-violet-300">{Math.round(activePoint.power)} W</span>
              )}
              {activePoint.alt != null && (
                <span className="text-teal-300">{Math.round(activePoint.alt)} m</span>
              )}
              {localHoverIdx != null && (
                <button
                  type="button"
                  aria-label="清除轨迹选中点"
                  onClick={() => {
                    setLocalHoverIdx(null);
                    onHoverTime?.(null);
                  }}
                  className="ml-0.5 rounded p-0.5 text-slate-300 hover:text-white md:hidden"
                >
                  <CloseIcon size={12} />
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Footer Colorbar Legend + Privacy Badge */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 bg-white px-4 py-2.5 text-[11px]">
        <div className="flex items-center gap-2 font-mono tabular-nums text-ink-muted">
          <span className="font-sans font-semibold text-ink">{METRIC_LABELS[metric]}色阶</span>
          <span>
            {metric === "pace"
              ? formatMetricVal(metricBounds.max, metric)
              : formatMetricVal(metricBounds.min, metric)}
          </span>
          <svg width={88} height={8} viewBox="0 0 88 8" aria-hidden="true" className="rounded-full overflow-hidden">
            <defs>
              <linearGradient id="chasqui-track-ramp" x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stopColor="#10B981" />
                <stop offset="30%" stopColor="#0D9488" />
                <stop offset="55%" stopColor="#F59E0B" />
                <stop offset="80%" stopColor="#E85D3F" />
                <stop offset="100%" stopColor="#DC2626" />
              </linearGradient>
            </defs>
            <rect x={0} y={0} width={88} height={8} rx={4} fill="url(#chasqui-track-ramp)" />
          </svg>
          <span>
            {metric === "pace"
              ? formatMetricVal(metricBounds.min, metric)
              : formatMetricVal(metricBounds.max, metric)}
          </span>
        </div>

        <StatusPill tone={tileMode === "offline" ? "success" : "warning"}>
          <ShieldIcon size={11} />
          {tileMode === "offline" ? "纯离线" : "在线底图"}
        </StatusPill>
      </div>

      <ConfirmModal
        open={pendingTileMode !== null}
        title="加载在线地图底图"
        description={`切换到 ${pendingTileMode ? TILE_LABELS[pendingTileMode] : ""} 后，浏览器会按当前视野加载地图背景，不会上传你的跑步文件或完整轨迹，随时可切回纯离线模式。`}
        confirmLabel="开启在线底图"
        onConfirm={() => {
          if (pendingTileMode) {
            setTileConsentGiven(true);
            setTileMode(pendingTileMode);
          }
          setPendingTileMode(null);
        }}
        onCancel={() => setPendingTileMode(null)}
      />
    </div>
  );
}
