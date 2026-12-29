"""High-DPI (1080px Retina) Pillow PNG report renderer for Feishu App Bot image cards.

Replicates the Chasqui web ActivityDetail & Reports visual language (clean slate canvas,
rounded white cards, coral/road/trail accents, visual pace bars, Z1-Z5 colored HR bars,
pace/HR/elevation mini trend chart, and structured physiology grids) with zero browser runtime.
"""

from __future__ import annotations

import io
import logging
import subprocess
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from PIL import __version__ as PIL_VERSION
from PIL import features as PIL_FEATURES

from chasqui.ai.schemas import normalize_trail_breakdown

logger = logging.getLogger(__name__)

WIDTH = 1080
PAD_X = 36
CARD_W = WIDTH - PAD_X * 2
CARD_PAD = 32
CARD_GAP = 22

# Chasqui Web Design Tokens
BG_CANVAS = "#F3F5F8"
BG_CARD = "#FFFFFF"
BG_INSET = "#F8FAFC"
BORDER_CARD = "#E2E8F0"
BORDER_LIGHT = "#EEF2F6"
INK = "#16202A"
INK_SOFT = "#334155"
INK_MUTED = "#64748B"
INK_SUBTLE = "#94A3B8"

CORAL = "#E85D3F"
CORAL_SOFT = "#FDF1EE"
CORAL_BORDER = "#F8CEC4"
ROAD = "#2563EB"
ROAD_SOFT = "#EFF6FF"
ROAD_BORDER = "#BFDBFE"
TRAIL = "#0D9488"
TRAIL_SOFT = "#F0FDFA"
TRAIL_BORDER = "#99F6E4"
INDIGO = "#4F46E5"
INDIGO_SOFT = "#EEF2FF"
SUCCESS = "#059669"
SUCCESS_SOFT = "#ECFDF5"
WARNING = "#D97706"
WARNING_SOFT = "#FFFBEB"
WARNING_BORDER = "#FDE68A"
DANGER = "#DC2626"

ZONE_STYLES = (
    ("Z1 恢复", "#64748B", "#F1F5F9", "#94A3B8"),
    ("Z2 有氧", "#1D4ED8", "#EFF6FF", "#3B82F6"),
    ("Z3 节奏", "#047857", "#ECFDF5", "#10B981"),
    ("Z4 阈值", "#B45309", "#FFFBEB", "#F59E0B"),
    ("Z5 无氧", "#C2410C", "#FDF1EE", "#E85D3F"),
)

SUBTYPE_META = {
    "road_run": ("路跑", ROAD, ROAD_SOFT),
    "trail_run": ("越野跑", TRAIL, TRAIL_SOFT),
    "track_run": ("操场跑", CORAL, CORAL_SOFT),
    "treadmill_run": ("跑步机", INK_MUTED, "#F1F5F9"),
    "other_run": ("跑步", INK_MUTED, "#F1F5F9"),
}

ROAD_DIMS = (
    ("endurance", "耐力"),
    ("speed", "速度"),
    ("aerobic_efficiency", "有氧"),
    ("running_economy", "跑姿"),
    ("consistency", "规律"),
)

TRAIL_DIMS = (
    ("aerobic_base", "底座"),
    ("climbing", "爬坡"),
    ("trail_gap_efficiency", "起伏"),
    ("mountain_endurance", "耐力"),
    ("downhill_control", "下坡"),
)

_BUNDLED_VF_FONT = Path(__file__).resolve().parent / "fonts" / "NotoSansSC-VF.ttf"

_SYSTEM_REGULAR_CJK_FONTS = (
    ("/System/Library/Fonts/PingFang.ttc", 0),
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
)

_SYSTEM_BOLD_CJK_FONTS = (
    ("/System/Library/Fonts/PingFang.ttc", 2),
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf", 0),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
)

_FALLBACK_LATIN_FONTS = (
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
)


def _load_bundled_cjk_font(size: int, bold: bool = False):
    if not _BUNDLED_VF_FONT.is_file():
        logger.warning("Bundled CJK font missing at %s", _BUNDLED_VF_FONT)
        return None
    try:
        font = ImageFont.truetype(str(_BUNDLED_VF_FONT), size=size)
        try:
            font.set_variation_by_axes([700 if bold else 400])
        except (OSError, ValueError, NotImplementedError) as exc:
            logger.debug("Variable font weight axis not applied (%s); using default weight", exc)
        return font
    except OSError as exc:
        logger.warning("Failed to load bundled CJK font %s: %s", _BUNDLED_VF_FONT, exc)
        return None


@lru_cache(maxsize=2)
def _fontconfig_cjk_path(bold: bool = False) -> str | None:
    pattern = "sans-serif:lang=zh-cn:weight=bold" if bold else "sans-serif:lang=zh-cn"
    try:
        proc = subprocess.run(
            ["fc-match", "-f", "%{file}\n", pattern],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        candidate = proc.stdout.strip().splitlines()[0].strip() if proc.stdout.strip() else ""
        if candidate and Path(candidate).is_file():
            return candidate
    except (OSError, subprocess.SubprocessError):
        return None
    return None


@lru_cache(maxsize=64)
def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    # Prefer bundled Noto Sans SC (guaranteed CJK glyphs on bare Linux / Docker / macOS)
    bundled = _load_bundled_cjk_font(size, bold=bold)
    if bundled is not None:
        return bundled
    candidates = _SYSTEM_BOLD_CJK_FONTS if bold else _SYSTEM_REGULAR_CJK_FONTS
    for path_str, index in candidates:
        if Path(path_str).is_file():
            try:
                return ImageFont.truetype(path_str, size=size, index=index)
            except OSError:
                try:
                    return ImageFont.truetype(path_str, size=size, index=0)
                except OSError:
                    continue
    fc_path = _fontconfig_cjk_path(bold=bold)
    if fc_path:
        try:
            return ImageFont.truetype(fc_path, size=size)
        except OSError:
            pass
    for bold_p, reg_p in _FALLBACK_LATIN_FONTS:
        p = bold_p if bold else reg_p
        if Path(p).is_file():
            try:
                logger.warning("No CJK font found; falling back to Latin-only font %s", p)
                return ImageFont.truetype(p, size=size)
            except OSError:
                continue
    logger.warning("No TrueType font found; falling back to Pillow bitmap default font")
    return ImageFont.load_default()


def font_diagnostics() -> dict:
    """Return runtime font resolution and real glyph-rendering verification for diagnostics."""
    reg_f = _font(32, bold=False)
    bold_f = _font(32, bold=True)

    def _glyph_bytes(ch: str, fnt) -> bytes:
        im = Image.new("L", (44, 44), 255)
        ImageDraw.Draw(im).text((4, 4), ch, font=fnt, fill=0)
        return im.tobytes()

    g_notdef = _glyph_bytes("\ufffe", reg_f)
    g_pao = _glyph_bytes("跑", reg_f)
    g_bu = _glyph_bytes("步", reg_f)
    g_xin = _glyph_bytes("心", reg_f)
    cjk_ready = len({g_pao, g_bu, g_xin}) == 3 and g_notdef not in {g_pao, g_bu, g_xin}

    def _describe(fnt) -> dict:
        name = fnt.getname() if hasattr(fnt, "getname") else ("default", "")
        return {
            "path": getattr(fnt, "path", None),
            "family": name[0] if isinstance(name, tuple) and len(name) > 0 else str(name),
            "style": name[1] if isinstance(name, tuple) and len(name) > 1 else "",
        }

    return {
        "bundled_path": str(_BUNDLED_VF_FONT),
        "bundled_exists": _BUNDLED_VF_FONT.is_file(),
        "bundled_bytes": _BUNDLED_VF_FONT.stat().st_size if _BUNDLED_VF_FONT.is_file() else 0,
        "cjk_ready": cjk_ready,
        "regular": _describe(reg_f),
        "bold": _describe(bold_f),
        "pillow_version": PIL_VERSION,
        "freetype_version": PIL_FEATURES.version_module("freetype2"),
    }


def _fmt_pace(sec_per_km, *, with_unit=True):
    if sec_per_km is None or sec_per_km <= 0:
        return "—"
    rounded = round(float(sec_per_km))
    base = f"{rounded // 60}:{rounded % 60:02d}"
    return f"{base}/km" if with_unit else base


def _fmt_dur(seconds):
    if seconds is None or seconds < 0:
        return "—"
    total = round(float(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_num(val, digits=1, suffix=""):
    if val is None:
        return "—"
    return f"{float(val):.{digits}f}{suffix}"


def _tw(draw: ImageDraw.ImageDraw, text: str, font) -> float:
    box = draw.textbbox((0, 0), text, font=font)
    return float(box[2] - box[0])


def _truncate(draw: ImageDraw.ImageDraw, text: str, font, max_w: float) -> str:
    if _tw(draw, text, font) <= max_w:
        return text
    out = text
    while len(out) > 1 and _tw(draw, out + "…", font) > max_w:
        out = out[:-1]
    return out + "…"


def _draw_pill(draw, x, y, text, font, bg, fg, *, border=None, pad_x=16, pad_y=7):
    w = _tw(draw, text, font) + pad_x * 2
    box = draw.textbbox((0, 0), text, font=font)
    th = box[3] - box[1]
    h = th + pad_y * 2
    draw.rounded_rectangle(
        (x, y, x + w, y + h),
        radius=h / 2,
        fill=bg,
        outline=border,
        width=2 if border else 0,
    )
    draw.text((x + pad_x, y + pad_y - box[1]), text, font=font, fill=fg)
    return w, h


def _bucket_splits(splits):
    """Aggregate ultra-long split lists to keep image height sleek (<= 20 rows)."""
    n = len(splits)
    if n <= 20:
        bucket = 1
    elif n <= 44:
        bucket = 2
    elif n <= 100:
        bucket = 5
    else:
        bucket = 10

    if bucket == 1:
        rows = []
        for s in splits:
            dist = float(s.get("distance_m") or 0.0)
            rows.append(
                {
                    "label": f"KM {s.get('km', len(rows) + 1)}",
                    "distance_m": dist,
                    "pace_s_km": s.get("pace_s_km"),
                    "avg_gap_s_km": s.get("avg_gap_s_km"),
                    "avg_hr": s.get("avg_hr"),
                    "avg_cadence": s.get("avg_cadence"),
                    "elevation_gain_m": s.get("elevation_gain_m"),
                    "elevation_loss_m": s.get("elevation_loss_m"),
                    "is_partial": bool(s.get("is_partial") or (dist > 0 and dist < 980.0)),
                }
            )
        return rows, 1

    rows = []
    for idx in range(0, n, bucket):
        chunk = splits[idx : idx + bucket]
        k0 = chunk[0].get("km", idx + 1)
        k1 = chunk[-1].get("km", idx + len(chunk))
        dist = sum(float(s.get("distance_m") or 0.0) for s in chunk)
        time_s = sum(float(s.get("time_s") or 0.0) for s in chunk)
        pace_s = (time_s * 1000.0 / dist) if dist > 0 and time_s > 0 else None

        gap_dist, gap_time = 0.0, 0.0
        for s in chunk:
            g = s.get("avg_gap_s_km")
            d = float(s.get("distance_m") or 0.0)
            if g and g > 0 and d > 0:
                gap_dist += d
                gap_time += (d / 1000.0) * float(g)
        avg_gap = (gap_time * 1000.0 / gap_dist) if gap_dist > 0 else None

        def _tw_avg(key, items=chunk):
            num, den = 0.0, 0.0
            for s in items:
                val = s.get(key)
                w = float(s.get("time_s") or s.get("distance_m") or 0.0)
                if val is not None and w > 0:
                    num += float(val) * w
                    den += w
            return (num / den) if den > 0 else None

        gains = [float(s["elevation_gain_m"]) for s in chunk if s.get("elevation_gain_m") is not None]
        losses = [float(s["elevation_loss_m"]) for s in chunk if s.get("elevation_loss_m") is not None]
        rows.append(
            {
                "label": f"KM {k0}" if k0 == k1 else f"{k0}–{k1}K",
                "distance_m": dist,
                "pace_s_km": pace_s,
                "avg_gap_s_km": avg_gap,
                "avg_hr": _tw_avg("avg_hr"),
                "avg_cadence": _tw_avg("avg_cadence"),
                "elevation_gain_m": round(sum(gains), 1) if gains else None,
                "elevation_loss_m": round(sum(losses), 1) if losses else None,
                "is_partial": dist < bucket * 980.0 and (idx + bucket >= n),
            }
        )
    return rows, bucket


def _extract_trend_data(series_points, splits, is_trail):
    """Build smooth ~64-point pace, HR, and elevation profiles from series_points or splits."""
    paces: list[float | None] = []
    hrs: list[float | None] = []
    alts: list[float | None] = []

    if isinstance(series_points, list) and len(series_points) >= 6:
        bins = min(72, len(series_points))
        step = len(series_points) / bins
        for i in range(bins):
            seg = series_points[int(i * step) : max(int(i * step) + 1, int((i + 1) * step))]
            spds = [
                float(p["gap"] if (is_trail and p.get("gap")) else p["speed"])
                for p in seg
                if (p.get("gap") if (is_trail and p.get("gap")) else p.get("speed"))
                and float(p["gap"] if (is_trail and p.get("gap")) else p["speed"]) > 0.8
            ]
            p_vals = [1000.0 / s for s in spds if 120.0 <= 1000.0 / s <= 1200.0]
            h_vals = [float(p["hr"]) for p in seg if p.get("hr") and not p.get("hr_masked")]
            a_vals = [float(p["alt"]) for p in seg if p.get("alt") is not None]
            paces.append(sum(p_vals) / len(p_vals) if p_vals else None)
            hrs.append(sum(h_vals) / len(h_vals) if h_vals else None)
            alts.append(sum(a_vals) / len(a_vals) if a_vals else None)
    elif isinstance(splits, list) and len(splits) >= 3:
        cum_alt = 0.0
        has_elev = any((s.get("elevation_gain_m") or 0) > 0 or (s.get("elevation_loss_m") or 0) > 0 for s in splits)
        for s in splits:
            p = s.get("avg_gap_s_km") if (is_trail and s.get("avg_gap_s_km")) else s.get("pace_s_km")
            paces.append(float(p) if p and 120.0 <= float(p) <= 1200.0 else None)
            hrs.append(float(s["avg_hr"]) if s.get("avg_hr") is not None else None)
            if has_elev:
                cum_alt += float(s.get("elevation_gain_m") or 0.0) - float(s.get("elevation_loss_m") or 0.0)
                alts.append(cum_alt)
            else:
                alts.append(None)
    else:
        return None

    valid_p = [v for v in paces if v is not None]
    valid_h = [v for v in hrs if v is not None]
    valid_a = [v for v in alts if v is not None]
    if len(valid_p) < 3 and len(valid_h) < 3 and len(valid_a) < 3:
        return None
    return {"paces": paces, "hrs": hrs, "alts": alts}


def _draw_trend_chart(img: Image.Image, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int, trend: dict, accent: str):
    """Draw anti-aliased elevation fill + inverted pace curve + HR curve inside `(x0, y0, x0+w, y0+h)`."""
    # Inset chart frame
    draw.rounded_rectangle((x0, y0, x0 + w, y0 + h), radius=16, fill=BG_INSET, outline=BORDER_LIGHT, width=2)

    pad_l, pad_r, pad_t, pad_b = 18, 18, 36, 34
    cx0, cy0, cx1, cy1 = x0 + pad_l, y0 + pad_t, x0 + w - pad_r, y0 + h - pad_b
    cw, ch = cx1 - cx0, cy1 - cy0

    # Horizontal subtle gridlines
    for frac in (0.25, 0.5, 0.75):
        gy = int(cy0 + ch * frac)
        draw.line((cx0, gy, cx1, gy), fill="#E6ECF2", width=1)

    n = max(len(trend["paces"]), len(trend["hrs"]), len(trend["alts"]))
    if n < 2:
        return

    def _x(idx: int) -> float:
        return cx0 + (idx / max(1, n - 1)) * cw

    # 1. Elevation translucent area fill (RGBA composited cleanly)
    alts = trend["alts"]
    valid_a = [v for v in alts if v is not None]
    if len(valid_a) >= 3 and (max(valid_a) - min(valid_a)) >= 5.0:
        a_min, a_max = min(valid_a), max(valid_a)
        a_span = max(10.0, a_max - a_min)
        poly = []
        top_pts = []
        for idx, val in enumerate(alts):
            if val is None:
                continue
            px = _x(idx)
            # Occupy bottom 65% of chart height so pace & HR curves remain readable above
            py = cy1 - ((val - a_min) / a_span) * (ch * 0.62)
            top_pts.append((px, py))
        if len(top_pts) >= 2:
            poly = [(top_pts[0][0], cy1), *top_pts, (top_pts[-1][0], cy1)]
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            odraw.polygon(poly, fill=(13, 148, 136, 34))
            odraw.line(top_pts, fill=(13, 148, 136, 130), width=2)
            img.alpha_composite(overlay)
            # Re-bind draw after alpha_composite (same underlying RGBA buffer)

    # 2. Pace curve (inverted Y: faster pace = higher on chart; robust p5..p95 scaling)
    paces = trend["paces"]
    valid_p = sorted(v for v in paces if v is not None)
    if len(valid_p) >= 3:
        lo = valid_p[max(0, int(len(valid_p) * 0.05))]
        hi = valid_p[min(len(valid_p) - 1, int(len(valid_p) * 0.95))]
        if hi - lo < 20.0:
            mid = (lo + hi) / 2.0
            lo, hi = mid - 15.0, mid + 15.0
        span = hi - lo
        pts = []
        for idx, val in enumerate(paces):
            if val is None:
                if len(pts) >= 2:
                    draw.line(pts, fill=accent, width=4, joint="curve")
                pts = []
                continue
            clamped = max(lo, min(hi, val))
            py = cy0 + ((clamped - lo) / span) * (ch * 0.86) + ch * 0.04
            pts.append((_x(idx), py))
        if len(pts) >= 2:
            draw.line(pts, fill=accent, width=4, joint="curve")

    # 3. Heart Rate curve (coral, higher HR = higher on chart)
    hrs = trend["hrs"]
    valid_h = sorted(v for v in hrs if v is not None)
    if len(valid_h) >= 3:
        h_lo = valid_h[max(0, int(len(valid_h) * 0.05))]
        h_hi = valid_h[min(len(valid_h) - 1, int(len(valid_h) * 0.95))]
        if h_hi - h_lo < 12.0:
            mid = (h_lo + h_hi) / 2.0
            h_lo, h_hi = mid - 8.0, mid + 8.0
        h_span = h_hi - h_lo
        pts = []
        for idx, val in enumerate(hrs):
            if val is None:
                if len(pts) >= 2:
                    draw.line(pts, fill=CORAL, width=3, joint="curve")
                pts = []
                continue
            clamped = max(h_lo, min(h_hi, val))
            py = cy1 - ((clamped - h_lo) / h_span) * (ch * 0.82) - ch * 0.06
            pts.append((_x(idx), py))
        if len(pts) >= 2:
            draw.line(pts, fill=CORAL, width=3, joint="curve")

    # Corner range annotations placed cleanly in top/bottom bands outside curves
    f_micro = _font(19, bold=False)
    if len(valid_p) >= 3:
        p_fast = _fmt_pace(valid_p[max(0, int(len(valid_p) * 0.05))], with_unit=False)
        p_slow = _fmt_pace(valid_p[min(len(valid_p) - 1, int(len(valid_p) * 0.95))], with_unit=False)
        draw.text((cx0 + 2, y0 + 8), f"快 {p_fast}", font=f_micro, fill=accent)
        draw.text((cx0 + 2, y0 + h - 28), f"慢 {p_slow}", font=f_micro, fill=INK_SUBTLE)
    if len(valid_h) >= 3:
        hr_top = f"HR {round(valid_h[-1])}"
        hr_bot = f"HR {round(valid_h[0])}"
        draw.text((cx1 - _tw(draw, hr_top, f_micro) - 2, y0 + 8), hr_top, font=f_micro, fill=CORAL)
        draw.text((cx1 - _tw(draw, hr_bot, f_micro) - 2, y0 + h - 28), hr_bot, font=f_micro, fill=INK_SUBTLE)


def _draw_hr_zones_bars(draw, x0: int, y: int, width: int, zones_s=None, zones_pct=None) -> int:
    """Draw rounded horizontal Z1-Z5 bars matching the web UI. Returns updated y."""
    rows = []
    total_s = 0.0
    if isinstance(zones_s, list) and len(zones_s) == 5:
        total_s = sum(float(v or 0.0) for v in zones_s)
        if total_s > 0:
            for idx, (label, fg, bg, bar_color) in enumerate(ZONE_STYLES):
                sec = float(zones_s[idx] or 0.0)
                pct = (sec / total_s) * 100.0
                rows.append((label, fg, bg, bar_color, pct, _fmt_dur(sec), f"{pct:.0f}%"))
    elif isinstance(zones_pct, list) and len(zones_pct) == 5 and sum(float(v or 0.0) for v in zones_pct) > 0:
        for idx, (label, fg, bg, bar_color) in enumerate(ZONE_STYLES):
            pct = float(zones_pct[idx] or 0.0)
            rows.append((label, fg, bg, bar_color, pct, "", f"{pct:.1f}%"))

    if not rows:
        return y

    f_badge = _font(21, bold=True)
    f_dur = _font(22, bold=False)
    f_pct = _font(22, bold=True)
    badge_w = 132
    pct_w = 72
    dur_w = 112 if total_s > 0 else 0
    val_w = dur_w + pct_w
    bar_x = x0 + badge_w + 18
    bar_w = width - badge_w - val_w - 36
    bar_h = 20

    for label, fg, bg, bar_color, pct, dur_txt, pct_txt in rows:
        # Left colored zone badge
        draw.rounded_rectangle((x0, y, x0 + badge_w, y + 36), radius=10, fill=bg)
        tw = _tw(draw, label, f_badge)
        draw.text((x0 + (badge_w - tw) / 2, y + 6), label, font=f_badge, fill=fg)

        # Track + rounded bar
        by = y + 8
        draw.rounded_rectangle((bar_x, by, bar_x + bar_w, by + bar_h), radius=10, fill="#EEF2F6")
        if pct > 0.3:
            fill_w = max(20, int(bar_w * min(100.0, pct) / 100.0))
            draw.rounded_rectangle((bar_x, by, bar_x + fill_w, by + bar_h), radius=10, fill=bar_color)

        # Right-aligned duration & fixed-column percentage
        if dur_txt:
            dw = _tw(draw, dur_txt, f_dur)
            draw.text((x0 + width - pct_w - dw - 8, y + 6), dur_txt, font=f_dur, fill=INK_MUTED)
        pw = _tw(draw, pct_txt, f_pct)
        draw.text((x0 + width - pw, y + 6), pct_txt, font=f_pct, fill=INK_SOFT)
        y += 48
    return y


def _draw_kv_grid(draw, x0: int, y: int, width: int, items: list[tuple[str, str]], *, cols: int = 4) -> int:
    """Draw crisp rounded soft-inset KPI tiles in `cols` columns. Returns updated y."""
    if not items:
        return y
    gap = 14
    cell_w = (width - gap * (cols - 1)) / cols
    cell_h = 92
    f_lbl = _font(21, bold=False)
    f_val = _font(27, bold=True)

    for idx, (label, value) in enumerate(items):
        r, c = divmod(idx, cols)
        cx = int(x0 + c * (cell_w + gap))
        cy = int(y + r * (cell_h + gap))
        draw.rounded_rectangle((cx, cy, int(cx + cell_w), cy + cell_h), radius=16, fill=BG_INSET)
        draw.text((cx + 18, cy + 14), _truncate(draw, label, f_lbl, cell_w - 32), font=f_lbl, fill=INK_MUTED)
        draw.text((cx + 18, cy + 46), _truncate(draw, value, f_val, cell_w - 32), font=f_val, fill=INK)

    row_count = (len(items) + cols - 1) // cols
    return y + row_count * cell_h + max(0, row_count - 1) * gap


def render_single_run_png(data: dict, series_points: list[dict] | None = None) -> bytes:
    """Render a 1080px Retina PNG workout report for a single run."""
    return _render_single_run_composed(data, series_points)


def _compose_cards(cards: list[Image.Image], footer_text: str | None = None) -> bytes:
    """Stack rendered card surfaces cleanly onto the studio canvas with uniform spacing."""
    footer_h = 56 if footer_text else 28
    total_h = 28 + sum(c.height for c in cards) + CARD_GAP * max(0, len(cards) - 1) + footer_h
    canvas = Image.new("RGBA", (WIDTH, total_h), BG_CANVAS)
    y = 28
    for card in cards:
        canvas.alpha_composite(card, (PAD_X, y))
        y += card.height + CARD_GAP
    if footer_text:
        draw = ImageDraw.Draw(canvas)
        f_foot = _font(21, bold=False)
        fw = _tw(draw, footer_text, f_foot)
        draw.text(((WIDTH - fw) / 2, total_h - 42), footer_text, font=f_foot, fill=INK_SUBTLE)
    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _new_card_surface(max_h: int = 2400) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    surf = Image.new("RGBA", (CARD_W, max_h), (0, 0, 0, 0))
    return surf, ImageDraw.Draw(surf)


def _finalize_card(content: Image.Image, height: int, *, accent_top: str | None = None) -> Image.Image:
    """Wrap content drawn on transparent surface into a crisp rounded white card of exact height."""
    card = Image.new("RGBA", (CARD_W, height), (0, 0, 0, 0))
    bg_draw = ImageDraw.Draw(card)
    bg_draw.rounded_rectangle(
        (0, 0, CARD_W - 1, height - 1),
        radius=24,
        fill=BG_CARD,
        outline=BORDER_CARD,
        width=2,
    )
    if accent_top:
        bg_draw.rounded_rectangle((18, 2, CARD_W - 19, 10), radius=4, fill=accent_top)
    card.alpha_composite(content.crop((0, 0, CARD_W, height)), (0, 0))
    return card


def _render_single_run_composed(data: dict, series_points: list[dict] | None = None) -> bytes:
    result = data["result"]
    scores = result["single_scores"]
    overall = result["overall_scores_update"]
    metrics = data.get("metrics") or {}

    subtype = data.get("run_subtype") or "road_run"
    is_trail = subtype == "trail_run" or "越野" in str(result.get("run_type_label_zh", ""))
    discipline_profile = data.get("discipline_profile") or "dual"
    accent = TRAIL if is_trail else (CORAL if subtype == "track_run" else ROAD)
    sub_label, sub_fg, sub_bg = SUBTYPE_META.get(subtype, ("跑步", INK_MUTED, "#F1F5F9"))

    dist_km = float(data.get("distance_m") or 0.0) / 1000.0
    duration_s = data.get("duration_s")
    elev_m = metrics.get("elevation_gain_m")
    avg_pace_s = metrics.get("avg_pace_s_per_km") or (
        (float(duration_s) * 1000.0 / float(data["distance_m"]))
        if duration_s and data.get("distance_m")
        else None
    )
    avg_gap_s = metrics.get("avg_gap_s_per_km")
    itra_eq = metrics.get("itra_eq_km")
    if itra_eq is None and elev_m is not None and elev_m >= 50:
        itra_eq = round(dist_km + float(elev_m) / 100.0, 1)

    ix = CARD_PAD
    iw = CARD_W - CARD_PAD * 2
    cards: list[Image.Image] = []

    # -------------------------------------------------------------------------
    # CARD 1: Header + Hero Score Strip + 6-KPI Core Grid
    # -------------------------------------------------------------------------
    c1, d1 = _new_card_surface(900)
    y = 32

    px = ix
    pw, _ = _draw_pill(d1, px, y, sub_label, _font(22, bold=True), sub_bg, sub_fg)
    px += pw + 12
    grade = data.get("data_quality_grade")
    if grade:
        g_fg = SUCCESS if grade == "A" else (ROAD if grade == "B" else WARNING)
        g_bg = SUCCESS_SOFT if grade == "A" else (ROAD_SOFT if grade == "B" else WARNING_SOFT)
        pw, _ = _draw_pill(d1, px, y, f"质量 {grade}", _font(22, bold=True), g_bg, g_fg)
        px += pw + 12
    if data.get("calibrated"):
        pw, _ = _draw_pill(d1, px, y, "已校准", _font(22, bold=True), "#F0F9FF", "#0369A1")
        px += pw + 12

    dt_raw = str(data.get("start_time_local") or "")[:16].replace("T", " ")
    if dt_raw:
        f_dt = _font(23, bold=False)
        d1.text((ix + iw - _tw(d1, dt_raw, f_dt), y + 7), dt_raw, font=f_dt, fill=INK_MUTED)
    y += 54

    elev_part = f" · +{round(elev_m)}m" if elev_m and elev_m >= 50 else ""
    main_title = f"{result['run_type_label_zh']} · {dist_km:.2f} km{elev_part}"
    f_title = _font(44 if len(main_title) <= 18 else 38, bold=True)
    d1.text((ix, y), _truncate(d1, main_title, f_title, iw), font=f_title, fill=INK)
    y += 58

    act_name = str(data.get("title") or "").strip()
    if act_name:
        f_sub = _font(25, bold=False)
        d1.text((ix, y), _truncate(d1, act_name, f_sub, iw), font=f_sub, fill=INK_MUTED)
        y += 42
    else:
        y += 10

    # Hero Score Inset Box
    if discipline_profile == "trail_only" or (discipline_profile != "road_only" and is_trail):
        ov_label = "越野综合分"
        ov_val = f"{overall['trail_ability_score']:.1f}"
        ov_delta = overall.get("trail_delta")
    else:
        ov_label = "路跑综合分"
        ov_val = f"{overall['road_ability_score']:.1f}"
        ov_delta = overall.get("road_delta")

    sub_bits = []
    if discipline_profile == "dual":
        if is_trail:
            sub_bits.append(f"路跑综合分 {overall['road_ability_score']:.1f} ({overall.get('road_delta', 0):+.1f})")
        else:
            sub_bits.append(f"越野综合分 {overall['trail_ability_score']:.1f} ({overall.get('trail_delta', 0):+.1f})")
    itra_single = scores.get("itra_score")
    itra_overall = overall.get("itra_index")
    if is_trail and isinstance(itra_single, dict) and itra_single.get("realized_score") is not None:
        r_lo, r_hi = itra_single.get("range_low"), itra_single.get("range_high")
        r_s = f" ({r_lo}–{r_hi})" if r_lo is not None and r_hi is not None else ""
        sub_bits.append(f"本场 ITRA {itra_single['realized_score']}{r_s}")
    if is_trail and isinstance(itra_overall, dict) and itra_overall.get("score") is not None:
        sub_bits.append(f"综合 ITRA 预估 {itra_overall['score']}")

    score_top = y
    score_h = 178 if sub_bits else 138
    d1.rounded_rectangle(
        (ix, score_top, ix + iw, score_top + score_h),
        radius=18,
        fill=BG_INSET,
        outline=BORDER_LIGHT,
        width=2,
    )
    col_w = iw / 3
    f_slbl = _font(23, bold=False)
    f_sval = _font(54, bold=True)
    f_delta = _font(24, bold=True)
    hero_items = [
        ("单次能力", f"{scores['ability_score']:.1f}", None, INK),
        ("执行质量", f"{scores['quality_score']:.1f}", None, SUCCESS if float(scores["quality_score"]) >= 85 else accent),
        (ov_label, ov_val, ov_delta, accent),
    ]
    for idx, (lbl, val, delta, val_color) in enumerate(hero_items):
        cx = ix + idx * col_w
        if idx > 0:
            d1.line((cx, score_top + 24, cx, score_top + 114), fill=BORDER_CARD, width=2)
        lw = _tw(d1, lbl, f_slbl)
        d1.text((cx + (col_w - lw) / 2, score_top + 18), lbl, font=f_slbl, fill=INK_MUTED)
        if delta is not None:
            d_txt = f"{float(delta):+.1f}"
            d_col = SUCCESS if float(delta) > 0 else (DANGER if float(delta) < 0 else INK_SUBTLE)
            vw = _tw(d1, val, f_sval)
            dw = _tw(d1, d_txt, f_delta)
            sx = cx + (col_w - (vw + 10 + dw)) / 2
            d1.text((sx, score_top + 54), val, font=f_sval, fill=val_color)
            d1.text((sx + vw + 10, score_top + 76), d_txt, font=f_delta, fill=d_col)
        else:
            vw = _tw(d1, val, f_sval)
            d1.text((cx + (col_w - vw) / 2, score_top + 54), val, font=f_sval, fill=val_color)

    if sub_bits:
        d1.line((ix + 24, score_top + 128, ix + iw - 24, score_top + 128), fill=BORDER_CARD, width=1)
        f_meta = _font(22, bold=False)
        meta_txt = _truncate(d1, "  ·  ".join(sub_bits), f_meta, iw - 40)
        mw = _tw(d1, meta_txt, f_meta)
        d1.text((ix + (iw - mw) / 2, score_top + 140), meta_txt, font=f_meta, fill=INK_MUTED)

    y = score_top + score_h + 26

    # 6 Core KPIs (3 x 2)
    dist_sub = f"ITRA等强 {float(itra_eq):.1f} km" if (is_trail or (elev_m and elev_m >= 100)) and itra_eq else None
    if is_trail and avg_gap_s is not None:
        pace_lbl, pace_val, pace_sub = "均 GAP", _fmt_pace(avg_gap_s), f"实测 {_fmt_pace(avg_pace_s)}"
    else:
        pace_lbl, pace_val = "均配速", _fmt_pace(avg_pace_s)
        pace_sub = f"GAP {_fmt_pace(avg_gap_s)}" if avg_gap_s is not None else None
    hr_val = f"{round(metrics['avg_hr'])} bpm" if metrics.get("avg_hr") is not None else "—"
    hr_sub = f"最高 {round(metrics['max_hr'])} bpm" if metrics.get("max_hr") is not None else None
    elev_val = f"+{round(elev_m)} m" if elev_m is not None and elev_m > 0 else "0 m"
    elev_sub = (
        f"爬坡 VAM {round(metrics['climbing_vam_m_per_h'])} m/h"
        if metrics.get("climbing_vam_m_per_h") is not None
        else None
    )
    dec_val = metrics.get("aerobic_decoupling_pct")
    if metrics.get("efficiency_factor") is not None:
        sixth = ("效率因子 EF", _fmt_num(metrics.get("efficiency_factor"), 2), f"有氧解耦 {dec_val:.1f}%" if dec_val is not None else None)
    elif metrics.get("avg_cadence") is not None:
        sixth = ("平均步频", f"{round(metrics['avg_cadence'])} spm", f"NP {round(metrics['normalized_power_w'])} W" if metrics.get("normalized_power_w") else None)
    else:
        sixth = ("训练负荷", _fmt_num(metrics.get("banister_trimp") or metrics.get("training_load"), 1), None)

    core_6 = [
        ("距离", f"{dist_km:.2f} km", dist_sub),
        (pace_lbl, pace_val, pace_sub),
        ("移动时长", _fmt_dur(duration_s), None),
        ("均心率", hr_val, hr_sub),
        ("累计爬升", elev_val, elev_sub),
        sixth,
    ]
    f_klbl = _font(22, bold=False)
    f_kval = _font(36, bold=True)
    f_ksub = _font(21, bold=False)
    k_row_h = 114
    for idx, (kl, kv, ks) in enumerate(core_6):
        r, c = divmod(idx, 3)
        kx = ix + c * col_w
        ky = y + r * k_row_h
        if r == 1 and c == 0:
            d1.line((ix, ky - 12, ix + iw, ky - 12), fill=BORDER_LIGHT, width=2)
        d1.text((kx + 4, ky + 2), kl, font=f_klbl, fill=INK_MUTED)
        d1.text((kx + 4, ky + 32), _truncate(d1, kv, f_kval, col_w - 14), font=f_kval, fill=INK)
        if ks:
            d1.text((kx + 4, ky + 78), _truncate(d1, ks, f_ksub, col_w - 14), font=f_ksub, fill=INK_SUBTLE)

    y += k_row_h * 2 + 16
    cards.append(_finalize_card(c1, y, accent_top=accent))

    # -------------------------------------------------------------------------
    # CARD 2: Pace / HR / Elevation Mini Trend Chart
    # -------------------------------------------------------------------------
    trend = _extract_trend_data(series_points, metrics.get("splits"), is_trail)
    if trend:
        c2, d2 = _new_card_surface(360)
        ty = 28
        f_sec = _font(29, bold=True)
        d2.text((ix, ty), "配速、心率与海拔趋势", font=f_sec, fill=INK)

        # Compact inline legend on right
        leg_items = [(("GAP" if is_trail else "配速"), accent)]
        if any(v is not None for v in trend["hrs"]):
            leg_items.append(("心率", CORAL))
        if any(v is not None for v in trend["alts"]):
            leg_items.append(("海拔", TRAIL))
        f_leg = _font(21, bold=False)
        rx = ix + iw
        for l_txt, l_col in reversed(leg_items):
            lw = _tw(d2, l_txt, f_leg)
            rx -= lw
            d2.text((rx, ty + 6), l_txt, font=f_leg, fill=INK_MUTED)
            rx -= 22
            d2.rounded_rectangle((rx, ty + 14, rx + 14, ty + 22), radius=4, fill=l_col)
            rx -= 18

        ty += 48
        _draw_trend_chart(c2, d2, ix, ty, iw, 210, trend, accent)
        ty += 236
        cards.append(_finalize_card(c2, ty))

    # -------------------------------------------------------------------------
    # CARD 3: Per-km Splits Visual Pace Bars
    # -------------------------------------------------------------------------
    splits = metrics.get("splits")
    if isinstance(splits, list) and splits:
        rows_data, bucket = _bucket_splits(splits)
        full_paces = [r["pace_s_km"] for r in rows_data if not r["is_partial"] and r.get("pace_s_km")]
        fastest = min(full_paces) if len(full_paces) >= 2 else None
        slowest = max(full_paces) if len(full_paces) >= 2 else None
        if fastest is not None and slowest is not None and abs(slowest - fastest) < 2.0:
            fastest = slowest = None

        has_gap = any(r.get("avg_gap_s_km") is not None for r in rows_data)
        has_hr = any(r.get("avg_hr") is not None for r in rows_data)
        has_elev = any((r.get("elevation_gain_m") or 0) >= 1.0 or (r.get("elevation_loss_m") or 0) >= 1.0 for r in rows_data)
        has_cad = (not has_elev) and any(r.get("avg_cadence") is not None for r in rows_data)

        est_h = 150 + len(rows_data) * 58 + 20
        c3, d3 = _new_card_surface(est_h)
        sy = 28
        f_sec = _font(29, bold=True)
        d3.text((ix, sy), "每公里分段明细", font=f_sec, fill=INK)
        hint_parts = [f"共 {len(splits)} 段"]
        if bucket > 1:
            hint_parts.append(f"每 {bucket}km 聚合")
        elif fastest and slowest:
            hint_parts.append(f"最快 {_fmt_pace(fastest, with_unit=False)} · 最慢 {_fmt_pace(slowest, with_unit=False)}")
        f_hint = _font(22, bold=False)
        hint_txt = " · ".join(hint_parts)
        d3.text((ix + iw - _tw(d3, hint_txt, f_hint), sy + 6), hint_txt, font=f_hint, fill=INK_MUTED)
        sy += 54

        # Table Column Geometry (total iw = 944px)
        # Right numeric columns first, then Pace Bar fills the middle cleanly!
        col_defs = []
        rx = ix + iw
        if has_elev:
            col_defs.append(("elev", "爬/降", rx - 132, rx))
            rx -= 142
        elif has_cad:
            col_defs.append(("cad", "步频", rx - 84, rx))
            rx -= 94
        if has_hr:
            col_defs.append(("hr", "心率", rx - 82, rx))
            rx -= 92
        if has_gap:
            col_defs.append(("gap", "GAP", rx - 94, rx))
            rx -= 104
        col_defs.append(("pace", "配速", rx - 96, rx))
        rx -= 114
        col_defs.reverse()

        km_w = 186
        bar_x = ix + km_w
        bar_w = max(140, rx - bar_x)

        # Header Strip
        d3.rounded_rectangle((ix, sy, ix + iw, sy + 40), radius=10, fill=BG_INSET)
        f_th = _font(21, bold=True)
        d3.text((ix + 14, sy + 8), "分段", font=f_th, fill=INK_MUTED)
        d3.text((bar_x, sy + 8), "配速节奏", font=f_th, fill=INK_MUTED)
        for _, label, _, x_right in col_defs:
            d3.text((x_right - _tw(d3, label, f_th) - 6, sy + 8), label, font=f_th, fill=INK_MUTED)
        sy += 48

        f_km = _font(24, bold=True)
        f_cell = _font(24, bold=False)
        f_cell_b = _font(24, bold=True)
        f_tag = _font(18, bold=True)
        row_h = 54
        for idx, r in enumerate(rows_data):
            if idx % 2 == 1:
                d3.rounded_rectangle((ix, sy, ix + iw, sy + row_h - 4), radius=10, fill="#FAFBFD")
            is_fast = not r["is_partial"] and fastest is not None and r.get("pace_s_km") == fastest
            is_slow = not r["is_partial"] and slowest is not None and r.get("pace_s_km") == slowest

            d3.text((ix + 14, sy + 12), r["label"], font=f_km, fill=INK if not r["is_partial"] else INK_MUTED)
            tag_x = ix + 14 + _tw(d3, r["label"], f_km) + 10
            if r["is_partial"]:
                _draw_pill(d3, tag_x, sy + 14, f"{r['distance_m'] / 1000.0:.2f}k", f_tag, "#EEF2F6", INK_MUTED, pad_x=10, pad_y=4)
            elif is_fast:
                _draw_pill(d3, tag_x, sy + 14, "最快", f_tag, SUCCESS_SOFT, SUCCESS, pad_x=10, pad_y=4)
            elif is_slow:
                _draw_pill(d3, tag_x, sy + 14, "最慢", f_tag, WARNING_SOFT, WARNING, pad_x=10, pad_y=4)

            # Visual pace bar
            p_val = r.get("pace_s_km")
            if p_val and fastest and slowest and slowest > fastest:
                ratio = max(0.24, min(1.0, 1.0 - ((p_val - fastest) / (slowest - fastest)) * 0.62))
            else:
                ratio = 0.72
            bar_color = "#CBD5E1" if r["is_partial"] else (SUCCESS if is_fast else (WARNING if is_slow else accent))
            by = sy + 19
            d3.rounded_rectangle((bar_x, by, bar_x + bar_w, by + 14), radius=7, fill="#EEF2F6")
            if p_val:
                d3.rounded_rectangle((bar_x, by, bar_x + max(18, int(bar_w * ratio)), by + 14), radius=7, fill=bar_color)

            # Right numeric values
            vals = {
                "pace": _fmt_pace(p_val, with_unit=False),
                "gap": _fmt_pace(r.get("avg_gap_s_km"), with_unit=False),
                "hr": f"{round(r['avg_hr'])}" if r.get("avg_hr") is not None else "—",
                "elev": f"+{round(r.get('elevation_gain_m') or 0)}/-{round(r.get('elevation_loss_m') or 0)}",
                "cad": f"{round(r['avg_cadence'])}" if r.get("avg_cadence") is not None else "—",
            }
            for key, _, _, x_right in col_defs:
                txt = vals[key]
                fn = f_cell_b if key == "pace" else f_cell
                col = CORAL if (key == "hr" and txt != "—") else (INK if key == "pace" else INK_SOFT)
                d3.text((x_right - _tw(d3, txt, fn) - 6, sy + 12), txt, font=fn, fill=col)
            sy += row_h

        sy += 14
        cards.append(_finalize_card(c3, sy))

    # -------------------------------------------------------------------------
    # CARD 4: HR Zones Z1-Z5 + Aerobic Efficiency Grid
    # -------------------------------------------------------------------------
    c4, d4 = _new_card_surface(820)
    ay = 28
    d4.text((ix, ay), "有氧效率与心率区间", font=_font(29, bold=True), fill=INK)
    zones_s = metrics.get("hr_zones_s")
    if isinstance(zones_s, list) and len(zones_s) == 5 and sum(float(v or 0) for v in zones_s) > 0:
        tot_z = sum(float(v or 0) for v in zones_s)
        low_p = (float(zones_s[0] or 0) + float(zones_s[1] or 0)) * 100.0 / tot_z
        mid_p = float(zones_s[2] or 0) * 100.0 / tot_z
        high_p = (float(zones_s[3] or 0) + float(zones_s[4] or 0)) * 100.0 / tot_z
        z_hint = f"Z1–Z2 {low_p:.0f}% · Z3 {mid_p:.0f}% · Z4–Z5 {high_p:.0f}%"
        f_zh = _font(22, bold=False)
        d4.text((ix + iw - _tw(d4, z_hint, f_zh), ay + 6), z_hint, font=f_zh, fill=INK_MUTED)
        ay += 54
        ay = _draw_hr_zones_bars(d4, ix, ay, iw, zones_s=zones_s)
        ay += 12
    else:
        ay += 48
        d4.text((ix, ay), "本次活动缺少有效心率区间数据（严格保留 NULL，不计入低强度）", font=_font(22), fill=INK_SUBTLE)
        ay += 42

    aero_items = [
        ("等强配速 GAP", _fmt_pace(avg_gap_s)),
        ("效率因子 EF", _fmt_num(metrics.get("efficiency_factor"), 2)),
        ("有氧解耦 Pw:Hr", _fmt_num(dec_val, 1, "%")),
        ("有效 VDOT", _fmt_num(metrics.get("effective_vdot") or metrics.get("estimated_vdot"), 1)),
        ("最大心率", _fmt_num(metrics.get("max_hr"), 0, " bpm")),
        ("心率储备 %HRR", _fmt_num(metrics.get("hr_reserve_pct"), 1, "%")),
        ("参考锚点分", _fmt_num(metrics.get("reference_anchor"), 1)),
        ("Banister TRIMP", _fmt_num(metrics.get("banister_trimp") or metrics.get("training_load"), 1)),
    ]
    ay = _draw_kv_grid(d4, ix, ay, iw, aero_items, cols=4) + 28
    cards.append(_finalize_card(c4, ay))

    # -------------------------------------------------------------------------
    # CARD 5: Power, Running Form & 3-Terrain Pace (when populated)
    # -------------------------------------------------------------------------
    form_items = []
    if metrics.get("avg_cadence") is not None or metrics.get("avg_stride_length_m") is not None:
        form_items.append(("步频 / 步幅", f"{_fmt_num(metrics.get('avg_cadence'), 0)} / {_fmt_num(metrics.get('avg_stride_length_m'), 2, 'm')}"))
    if metrics.get("gct_ms") is not None:
        form_items.append(("触地时间 GCT", _fmt_num(metrics.get("gct_ms"), 0, " ms")))
    if metrics.get("vertical_oscillation_cm") is not None or metrics.get("vertical_ratio_pct") is not None:
        form_items.append(("垂直振幅 / 比", f"{_fmt_num(metrics.get('vertical_oscillation_cm'), 1, 'cm')} / {_fmt_num(metrics.get('vertical_ratio_pct'), 1, '%')}"))
    if metrics.get("avg_power_w") is not None or metrics.get("normalized_power_w") is not None:
        form_items.append(("均功率 / NP", f"{_fmt_num(metrics.get('avg_power_w'), 0, 'W')} / {_fmt_num(metrics.get('normalized_power_w'), 0, 'W')}"))
    if metrics.get("intensity_factor") is not None or metrics.get("variability_index") is not None:
        form_items.append(("强度 IF / 波动 VI", f"{_fmt_num(metrics.get('intensity_factor'), 2)} / {_fmt_num(metrics.get('variability_index'), 2)}"))
    if metrics.get("climbing_vam_m_per_h") is not None or metrics.get("descending_vam_m_per_h") is not None:
        form_items.append(("爬/下坡 VAM", f"{_fmt_num(metrics.get('climbing_vam_m_per_h'), 0)} / {_fmt_num(metrics.get('descending_vam_m_per_h'), 0)}"))
    if metrics.get("pace_cv") is not None or metrics.get("split_ratio") is not None:
        cv_s = f"{metrics['pace_cv'] * 100:.1f}%" if metrics.get("pace_cv") is not None else "—"
        form_items.append(("配速 CV / 负劈", f"{cv_s} / {_fmt_num(metrics.get('split_ratio'), 2)}"))
    if metrics.get("aerobic_training_effect") is not None or metrics.get("anaerobic_training_effect") is not None:
        form_items.append(("有氧 / 无氧 TE", f"{_fmt_num(metrics.get('aerobic_training_effect'), 1)} / {_fmt_num(metrics.get('anaerobic_training_effect'), 1)}"))
    if metrics.get("atl_snapshot") is not None or metrics.get("ctl_snapshot") is not None:
        form_items.append(("ATL / CTL / TSB", f"{_fmt_num(metrics.get('atl_snapshot'), 0)} / {_fmt_num(metrics.get('ctl_snapshot'), 0)} / {_fmt_num(metrics.get('tsb_snapshot'), 0)}"))

    terrain = metrics.get("terrain_pace_s_km") or {}
    has_terrain = any(terrain.get(k) is not None for k in ("uphill", "flat", "downhill"))
    show_trail_dims = discipline_profile == "trail_only" or (discipline_profile != "road_only" and is_trail)
    active_dims = normalize_trail_breakdown(overall.get("trail_breakdown")) if show_trail_dims else overall.get("road_five_dimensions")
    dim_specs = TRAIL_DIMS if show_trail_dims else ROAD_DIMS

    if form_items or has_terrain or isinstance(active_dims, dict):
        c5, d5 = _new_card_surface(900)
        fy = 28
        d5.text((ix, fy), "功率、跑姿动力学与地形", font=_font(29, bold=True), fill=INK)
        dev = metrics.get("device_product")
        if dev:
            f_dev = _font(21, bold=False)
            d_txt = str(dev).upper()
            d5.text((ix + iw - _tw(d5, d_txt, f_dev), fy + 6), d_txt, font=f_dev, fill=INK_SUBTLE)
        fy += 54

        if form_items:
            fy = _draw_kv_grid(d5, ix, fy, iw, form_items, cols=3) + 22

        if has_terrain:
            d5.text((ix, fy), "三地形均配速（坡度分段）", font=_font(23, bold=True), fill=INK_MUTED)
            fy += 36
            t_gap = 16
            t_w = (iw - t_gap * 2) / 3
            terr_specs = (
                ("上坡 (>+3%)", _fmt_pace(terrain.get("uphill")), WARNING, WARNING_SOFT, WARNING_BORDER),
                ("平路 (±3%)", _fmt_pace(terrain.get("flat")), ROAD, ROAD_SOFT, ROAD_BORDER),
                ("下坡 (<-3%)", _fmt_pace(terrain.get("downhill")), TRAIL, TRAIL_SOFT, TRAIL_BORDER),
            )
            f_tl = _font(21, bold=True)
            f_tv = _font(30, bold=True)
            for idx, (tl, tv, tfg, tbg, tbd) in enumerate(terr_specs):
                tx = int(ix + idx * (t_w + t_gap))
                d5.rounded_rectangle((tx, fy, int(tx + t_w), fy + 94), radius=16, fill=tbg, outline=tbd, width=2)
                d5.text((tx + 18, fy + 14), tl, font=f_tl, fill=tfg)
                d5.text((tx + 18, fy + 46), tv, font=f_tv, fill=INK)
            fy += 116

        if isinstance(active_dims, dict):
            d5.line((ix, fy, ix + iw, fy), fill=BORDER_LIGHT, width=2)
            fy += 18
            dim_title = "越野五维快照" if show_trail_dims else "路跑五维快照"
            d5.text((ix, fy), dim_title, font=_font(23, bold=True), fill=INK_MUTED)
            fy += 36
            d_gap = 12
            d_w = (iw - d_gap * 4) / 5
            f_dl = _font(21, bold=False)
            f_dv = _font(30, bold=True)
            for idx, (dk, dlbl) in enumerate(dim_specs):
                dx = int(ix + idx * (d_w + d_gap))
                d5.rounded_rectangle((dx, fy, int(dx + d_w), fy + 86), radius=14, fill=BG_INSET)
                lw = _tw(d5, dlbl, f_dl)
                d5.text((dx + (d_w - lw) / 2, fy + 12), dlbl, font=f_dl, fill=INK_MUTED)
                v_str = f"{float(active_dims.get(dk) or 0):.0f}"
                vw = _tw(d5, v_str, f_dv)
                d5.text((dx + (d_w - vw) / 2, fy + 42), v_str, font=f_dv, fill=INK)
            fy += 104

        fy += 12
        cards.append(_finalize_card(c5, fy))

    return _compose_cards(cards, footer_text="Chasqui · 本地运动生理分析引擎")


def render_periodic_report_png(data: dict) -> bytes:
    """Render a 1080px Retina PNG poster for weekly/monthly periodic reports."""
    stats = data.get("stats") or {}
    report = data.get("report") or {}
    is_monthly = data.get("report_type") == "monthly"
    discipline_profile = stats.get("discipline_profile") or "dual"
    accent = INDIGO if is_monthly else (TRAIL if discipline_profile == "trail_only" else ROAD)
    accent_soft = INDIGO_SOFT if is_monthly else (TRAIL_SOFT if discipline_profile == "trail_only" else ROAD_SOFT)
    rtype_label = "月度训练复盘" if is_monthly else "周度训练复盘"

    ix = CARD_PAD
    iw = CARD_W - CARD_PAD * 2
    cards: list[Image.Image] = []

    # -------------------------------------------------------------------------
    # CARD 1: Header + Volume Hero + Ability/80-20/Load Strip
    # -------------------------------------------------------------------------
    c1, d1 = _new_card_surface(700)
    y = 32
    px = ix
    pw, _ = _draw_pill(d1, px, y, rtype_label, _font(22, bold=True), accent_soft, accent)
    px += pw + 12
    vol_pct = stats.get("volume_change_pct")
    if vol_pct is not None:
        v_fg = WARNING if vol_pct > 25 else (SUCCESS if vol_pct > 0 else INK_MUTED)
        v_bg = WARNING_SOFT if vol_pct > 25 else (SUCCESS_SOFT if vol_pct > 0 else "#F1F5F9")
        pw, _ = _draw_pill(d1, px, y, f"跑量 {vol_pct:+.1f}%", _font(22, bold=True), v_bg, v_fg)
        px += pw + 12

    p_start, p_end = stats.get("period_start") or "", stats.get("period_end") or ""
    date_txt = f"{p_start} 至 {p_end}" if p_start and p_end else str(data.get("period_key") or "")
    if stats.get("is_partial"):
        date_txt += "（截至当前）"
    if date_txt:
        f_dt = _font(22, bold=False)
        d1.text((ix + iw - _tw(d1, date_txt, f_dt), y + 8), date_txt, font=f_dt, fill=INK_MUTED)
    y += 56

    headline = str(report.get("headline") or data.get("title") or rtype_label)
    f_title = _font(40, bold=True)
    d1.text((ix, y), _truncate(d1, headline, f_title, iw), font=f_title, fill=INK)
    y += 62

    # Volume 3-Col Hero Box
    dur_h = float(stats.get("total_duration_s") or 0.0) / 3600.0
    hero_top = y
    hero_h = 152
    d1.rounded_rectangle((ix, hero_top, ix + iw, hero_top + hero_h), radius=18, fill=BG_INSET, outline=BORDER_LIGHT, width=2)
    col_w = iw / 3
    f_hl = _font(23, bold=False)
    f_hv = _font(48, bold=True)
    f_hs = _font(21, bold=False)
    vol_hero = [
        ("有效训练", f"{stats.get('run_count', 0)} 次", f"已评分 {stats.get('scored_count', stats.get('run_count', 0))} 次"),
        ("累计跑量", f"{float(stats.get('total_distance_km') or 0.0):.1f} km", f"环比 {vol_pct:+.1f}%" if vol_pct is not None else None),
        ("累计爬升", f"+{round(stats.get('total_elevation_gain_m') or 0)} m", f"累计 {dur_h:.1f} 小时" if dur_h > 0 else None),
    ]
    for idx, (hl, hv, hs) in enumerate(vol_hero):
        cx = ix + idx * col_w
        if idx > 0:
            d1.line((cx, hero_top + 24, cx, hero_top + hero_h - 24), fill=BORDER_CARD, width=2)
        d1.text((cx + (col_w - _tw(d1, hl, f_hl)) / 2, hero_top + 18), hl, font=f_hl, fill=INK_MUTED)
        d1.text((cx + (col_w - _tw(d1, hv, f_hv)) / 2, hero_top + 52), hv, font=f_hv, fill=accent if idx == 1 else INK)
        if hs:
            d1.text((cx + (col_w - _tw(d1, hs, f_hs)) / 2, hero_top + 112), hs, font=f_hs, fill=INK_SUBTLE)

    y = hero_top + hero_h + 26

    # Secondary 3-Col Strip: Ability / Seiler 80-20 / Load
    end_ab = stats.get("ability_end") or {}
    r_sc, t_sc = end_ab.get("road_ability_score"), end_ab.get("trail_ability_score")
    r_d, t_d = stats.get("road_delta"), stats.get("trail_delta")
    if discipline_profile == "trail_only" and t_sc is not None:
        ab_item = ("越野综合分", f"{t_sc:.1f}", f"本周期 {t_d:+.1f}" if t_d is not None else None)
    elif discipline_profile == "road_only" and r_sc is not None:
        ab_item = ("路跑综合分", f"{r_sc:.1f}", f"本周期 {r_d:+.1f}" if r_d is not None else None)
    elif r_sc is not None and t_sc is not None:
        ab_item = ("路跑 / 越野分", f"{r_sc:.1f} / {t_sc:.1f}", f"路跑 {r_d:+.1f} · 越野 {t_d:+.1f}" if (r_d is not None and t_d is not None) else None)
    elif t_sc is not None:
        ab_item = ("越野综合分", f"{t_sc:.1f}", f"本周期 {t_d:+.1f}" if t_d is not None else None)
    elif r_sc is not None:
        ab_item = ("路跑综合分", f"{r_sc:.1f}", f"本周期 {r_d:+.1f}" if r_d is not None else None)
    else:
        ab_item = ("能力评估", "已归档", None)

    seiler = stats.get("seiler_80_20")
    hr_cov = stats.get("hr_coverage_ratio")
    if seiler:
        seiler_item = ("Seiler 80/20", f"{seiler['low_pct']:.0f}% / {seiler['high_pct']:.0f}%", f"心率覆盖 {hr_cov * 100:.0f}%" if hr_cov is not None else None)
    else:
        seiler_item = ("强度分布", "心率不足", None)

    load_end = stats.get("load_end") or {}
    if load_end.get("tsb") is not None:
        load_item = ("周期末 TSB", f"{float(load_end['tsb']):+.1f}", f"ATL {load_end.get('atl', 0):.0f} / CTL {load_end.get('ctl', 0):.0f}")
    elif stats.get("avg_ef") is not None:
        load_item = ("平均 EF", f"{stats['avg_ef']:.2f}", f"均解耦 {stats['avg_decoupling_pct']:.1f}%" if stats.get("avg_decoupling_pct") is not None else None)
    else:
        load_item = ("平均效率", "—", None)

    f_kl = _font(22, bold=False)
    f_kv = _font(34, bold=True)
    f_ks = _font(21, bold=False)
    for idx, (kl, kv, ks) in enumerate((ab_item, seiler_item, load_item)):
        kx = ix + idx * col_w
        d1.text((kx + 4, y), kl, font=f_kl, fill=INK_MUTED)
        d1.text((kx + 4, y + 32), _truncate(d1, kv, f_kv, col_w - 14), font=f_kv, fill=INK)
        if ks:
            d1.text((kx + 4, y + 76), _truncate(d1, ks, f_ks, col_w - 14), font=f_ks, fill=INK_SUBTLE)
    y += 126
    cards.append(_finalize_card(c1, y, accent_top=accent))

    # -------------------------------------------------------------------------
    # CARD 2: Top Key Runs
    # -------------------------------------------------------------------------
    key_runs = stats.get("key_runs") or []
    if key_runs:
        c2, d2 = _new_card_surface(120 + len(key_runs[:5]) * 78)
        ky = 28
        d2.text((ix, ky), f"重点训练课（Top {min(5, len(key_runs))}）", font=_font(29, bold=True), fill=INK)
        ky += 54
        f_rname = _font(25, bold=True)
        f_rmeta = _font(22, bold=False)
        for idx, kr in enumerate(key_runs[:5]):
            d2.rounded_rectangle((ix, ky, ix + iw, ky + 66), radius=14, fill=BG_INSET if idx % 2 == 0 else "#FFFFFF", outline=BORDER_LIGHT, width=1)
            dt_s = str(kr.get("date") or "")[5:10] or "—"
            pw, _ = _draw_pill(d2, ix + 14, ky + 14, dt_s, _font(21, bold=True), "#EEF2F6", INK_SOFT, pad_x=12, pad_y=6)
            dist_s = f"{float(kr.get('distance_km') or 0):.1f} km"
            if (kr.get("elevation_gain_m") or 0) >= 30:
                dist_s += f" · +{round(kr['elevation_gain_m'])}m"
            ab_s = f"能力 {kr['ability_score']:.0f}" if kr.get("ability_score") is not None else ""
            q_s = f"质量 {kr['quality_score']:.0f}" if kr.get("quality_score") is not None else ""
            score_s = " / ".join(p for p in (ab_s, q_s) if p)

            # Right side distance + score
            sw = _tw(d2, score_s, _font(22, bold=True)) if score_s else 0
            dw = _tw(d2, dist_s, f_rmeta)
            if score_s:
                d2.text((ix + iw - sw - 16, ky + 19), score_s, font=_font(22, bold=True), fill=accent)
            d2.text((ix + iw - sw - dw - (34 if score_s else 16), ky + 20), dist_s, font=f_rmeta, fill=INK_MUTED)
            max_title_w = iw - (14 + pw + 16 + sw + dw + 56)
            d2.text((ix + 14 + pw + 14, ky + 18), _truncate(d2, str(kr.get("title") or "训练"), f_rname, max(160, max_title_w)), font=f_rname, fill=INK)
            ky += 74
        ky += 14
        cards.append(_finalize_card(c2, ky))

    # -------------------------------------------------------------------------
    # CARD 3: Periodic HR Zones Z1-Z5
    # -------------------------------------------------------------------------
    if stats.get("hr_zones_s") or stats.get("hr_zones_pct"):
        c3, d3 = _new_card_surface(420)
        zy = 28
        d3.text((ix, zy), "周期心率区间分布", font=_font(29, bold=True), fill=INK)
        if seiler:
            zh = f"低强度 {seiler['low_pct']:.1f}% · 节奏 {seiler['mid_pct']:.1f}% · 高强度 {seiler['high_pct']:.1f}%"
            f_zh = _font(21, bold=False)
            d3.text((ix + iw - _tw(d3, zh, f_zh), zy + 7), zh, font=f_zh, fill=INK_MUTED)
        zy += 56
        zy = _draw_hr_zones_bars(d3, ix, zy, iw, zones_s=stats.get("hr_zones_s"), zones_pct=stats.get("hr_zones_pct"))
        zy += 16
        cards.append(_finalize_card(c3, zy))

    # -------------------------------------------------------------------------
    # CARD 4: Upcoming Race Goals Live Prediction
    # -------------------------------------------------------------------------
    goals = stats.get("upcoming_goals") or []
    if goals:
        c4, d4 = _new_card_surface(120 + len(goals[:3]) * 124)
        gy = 28
        d4.text((ix, gy), "备赛目标实时预估", font=_font(29, bold=True), fill=INK)
        gy += 54
        for g in goals[:3]:
            d4.rounded_rectangle((ix, gy, ix + iw, gy + 106), radius=16, fill=BG_INSET, outline=BORDER_LIGHT, width=2)
            g_name = str(g.get("name") or "目标赛事")
            d4.text((ix + 20, gy + 16), _truncate(d4, g_name, _font(26, bold=True), iw - 240), font=_font(26, bold=True), fill=INK)
            d_left = g.get("days_to_race")
            if d_left is not None:
                c_txt = f"倒计时 {d_left} 天" if d_left > 0 else "比赛日"
                cw = _tw(d4, c_txt, _font(21, bold=True)) + 32
                _draw_pill(d4, ix + iw - cw - 18, gy + 14, c_txt, _font(21, bold=True), CORAL_SOFT, CORAL)
            pred = g.get("prediction") if isinstance(g.get("prediction"), dict) else None
            tx = ix + 20
            if g.get("target"):
                t_str = f"目标 {g['target']}"
                f_gt = _font(24, bold=True)
                d4.text((tx, gy + 59), t_str, font=f_gt, fill=INK)
                tx += _tw(d4, t_str, f_gt) + 18
            rest_bits = []
            if pred and pred.get("estimated_range"):
                rest_bits.append(f"实时预估 {pred['estimated_range']}")
            if pred and pred.get("target_gap_label_zh"):
                rest_bits.append(pred["target_gap_label_zh"])
            rest_txt = " · ".join(rest_bits) if rest_bits else ("" if g.get("target") else "等待首次评分测算")
            if rest_txt:
                d4.text((tx, gy + 60), _truncate(d4, rest_txt, _font(22), ix + iw - tx - 18), font=_font(22), fill=INK_MUTED)
            gy += 120
        gy += 12
        cards.append(_finalize_card(c4, gy))

    return _compose_cards(cards, footer_text="Chasqui · 周期训练复盘引擎")


def render_test_preview_png(data: dict) -> bytes:
    """Render a realistic sample HD workout poster to test Feishu image upload & mobile clarity."""
    sample = {
        "title": "通道测试 · 奥森 10K 节奏跑样例",
        "run_subtype": "road_run",
        "start_time_local": "2026-12-29T07:15:00",
        "data_quality_grade": "A",
        "calibrated": True,
        "discipline_profile": "dual",
        "distance_m": 10000.0,
        "duration_s": 2920.0,
        "metrics": {
            "avg_pace_s_per_km": 292.0,
            "avg_gap_s_per_km": 288.0,
            "avg_hr": 151.0,
            "max_hr": 168.0,
            "hr_reserve_pct": 75.0,
            "hr_zones_s": [180.0, 1460.0, 820.0, 390.0, 70.0],
            "efficiency_factor": 1.40,
            "aerobic_decoupling_pct": 2.3,
            "effective_vdot": 50.8,
            "reference_anchor": 71.5,
            "banister_trimp": 108.0,
            "elevation_gain_m": 92.0,
            "climbing_vam_m_per_h": 590.0,
            "avg_cadence": 178.0,
            "avg_stride_length_m": 1.15,
            "gct_ms": 240.0,
            "vertical_oscillation_cm": 8.3,
            "vertical_ratio_pct": 7.2,
            "avg_power_w": 264.0,
            "normalized_power_w": 270.0,
            "intensity_factor": 0.90,
            "variability_index": 1.02,
            "pace_cv": 0.028,
            "split_ratio": 0.98,
            "aerobic_training_effect": 3.6,
            "anaerobic_training_effect": 0.8,
            "atl_snapshot": 48.0,
            "ctl_snapshot": 52.0,
            "tsb_snapshot": 4.0,
            "terrain_pace_s_km": {"uphill": 312.0, "flat": 290.0, "downhill": 278.0},
            "splits": [
                {"km": 1, "distance_m": 1000, "time_s": 304, "pace_s_km": 304, "avg_gap_s_km": 300, "avg_hr": 141, "elevation_gain_m": 10, "elevation_loss_m": 6},
                {"km": 2, "distance_m": 1000, "time_s": 296, "pace_s_km": 296, "avg_gap_s_km": 292, "avg_hr": 147, "elevation_gain_m": 12, "elevation_loss_m": 8},
                {"km": 3, "distance_m": 1000, "time_s": 292, "pace_s_km": 292, "avg_gap_s_km": 289, "avg_hr": 150, "elevation_gain_m": 8, "elevation_loss_m": 10},
                {"km": 4, "distance_m": 1000, "time_s": 288, "pace_s_km": 288, "avg_gap_s_km": 284, "avg_hr": 153, "elevation_gain_m": 14, "elevation_loss_m": 11},
                {"km": 5, "distance_m": 1000, "time_s": 282, "pace_s_km": 282, "avg_gap_s_km": 280, "avg_hr": 157, "elevation_gain_m": 6, "elevation_loss_m": 14},
            ],
        },
        "result": {
            "run_type_label_zh": "乳酸阈值跑",
            "single_scores": {"ability_score": 72.4, "quality_score": 90.0},
            "overall_scores_update": {
                "road_ability_score": 71.8,
                "road_delta": 0.5,
                "trail_ability_score": 65.4,
                "trail_delta": 0.2,
                "road_five_dimensions": {"endurance": 71, "speed": 73, "aerobic_efficiency": 72, "running_economy": 70, "consistency": 74},
            },
            "ai_review": {"headline": "高清战报图测试通过", "summary": "图片上传与渲染正常"},
        },
    }
    return render_single_run_png(sample)


def render_card_png(kind: str, data: dict, *, series_points: list[dict] | None = None) -> bytes | None:
    """Dispatch PNG rendering by card kind; returns None for kinds without image posters."""
    if kind == "single_run":
        return render_single_run_png(data, series_points=series_points)
    if kind == "periodic_report":
        return render_periodic_report_png(data)
    if kind == "test" and data.get("sample_preview"):
        return render_test_preview_png(data)
    return None
