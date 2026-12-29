"""Feishu Interactive Card 2.0 templates tuned for mobile readability.

Design principles for ~302px Feishu mobile cards:
- Strict Card 2.0 typography hierarchy via `text_size`:
  `heading-2` (20px hero scores) -> `heading` (16px primary KPIs) -> `normal` (14px body/secondary) -> `notation` (12px labels/captions)
- Visual restraint: ONE soft grey Hero Score banner at top; clean white surface for KPI grids and collapsible interiors
- Coach headline takeaway visible above the fold so runners get instant insight before expanding panels
- `flex_mode: "none"` on compact multi-column rows so mobile stays cleanly aligned without unexpected wrapping; NO invalid `padding` on `column`
- Smart mobile-calibrated native `table` columns (`width: "auto"`): flat road runs show 4 clean columns without horizontal scrolling; hilly/trail runs surface GAP and elevation
- Roomy native VChart horizontal bar chart for Z1-Z5 HR zones
"""

from chasqui.ai.schemas import normalize_trail_breakdown

SUBTYPE_LABELS = {
    "road_run": ("路跑", "blue"),
    "trail_run": ("越野跑", "turquoise"),
    "track_run": ("操场跑", "orange"),
    "treadmill_run": ("跑步机", "neutral"),
    "other_run": ("跑步", "neutral"),
}

GRADE_COLORS = {"A": "green", "B": "blue", "C": "orange", "D": "red"}

ZONE_SPECS = (
    ("Z1 恢复", "#94A3B8"),
    ("Z2 有氧", "#3B82F6"),
    ("Z3 节奏", "#10B981"),
    ("Z4 阈值", "#F59E0B"),
    ("Z5 无氧", "#E85D3F"),
)

QUALITY_LABELS = (
    ("heart_rate_control", "心率控制"),
    ("pacing_stability", "配速稳定"),
    ("aerobic_decoupling", "有氧解耦"),
    ("running_form", "跑姿经济"),
    ("training_fit", "训练契合"),
    # Legacy fallbacks for older snapshots/tests
    ("intensity_alignment", "强度匹配"),
    ("late_stage_durability", "后程稳态"),
    ("completion", "完成度"),
)

ROAD_DIM_LABELS = (
    ("endurance", "耐力"),
    ("speed", "速度"),
    ("aerobic_efficiency", "有氧"),
    ("running_economy", "跑姿"),
    ("consistency", "规律"),
)

TRAIL_DIM_LABELS = (
    ("aerobic_base", "底座"),
    ("climbing", "爬坡"),
    ("trail_gap_efficiency", "起伏"),
    ("mountain_endurance", "耐力"),
    ("downhill_control", "下坡"),
)

SEGMENT_LABELS = {
    "warmup": "热身",
    "main": "主体",
    "steady": "稳定",
    "interval": "间歇",
    "tempo": "阈值",
    "cooldown": "放松",
    "climb": "爬坡",
    "descent": "下坡",
}


def _fmt_range(text):
    if not text:
        return "—"
    return str(text).replace(" - ", "–").replace("-", "–") if " - " in str(text) else str(text)


def _short_snippet(text, limit=56):
    raw = " ".join(str(text or "").split())
    if not raw:
        return ""
    for sep in ("。", "！", "!", "；", ";"):
        idx = raw.find(sep)
        if 8 <= idx < limit:
            return raw[: idx + 1]
    return raw if len(raw) <= limit else raw[: limit - 1].rstrip("，,、 ") + "…"


def _fmt_pace(sec_per_km, *, with_unit=True):
    if sec_per_km is None or sec_per_km <= 0:
        return "—"
    rounded = round(sec_per_km)
    base = f"{rounded // 60}:{rounded % 60:02d}"
    return f"{base}/km" if with_unit else base


def _fmt_duration(seconds):
    if seconds is None or seconds < 0:
        return "—"
    total = round(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_num(val, digits=1, suffix=""):
    if val is None:
        return "—"
    return f"{float(val):.{digits}f}{suffix}"


def _fmt_delta_colored(delta):
    if delta is None:
        return None
    val = float(delta)
    if val > 0:
        return f"<font color='green'>{val:+.1f}</font>"
    if val < 0:
        return f"<font color='red'>{val:+.1f}</font>"
    return f"<font color='grey'>{val:+.1f}</font>"


def _fmt_local_dt(raw):
    if not raw or not isinstance(raw, str):
        return ""
    return raw[5:16].replace("T", " ")


def _clean_base_url(dashboard):
    if dashboard and dashboard.startswith(("https://", "http://")):
        return dashboard.rstrip("/")
    return ""


def _md(content, *, size="normal", align="left"):
    el = {
        "tag": "markdown",
        "content": content,
        "text_size": size,
        "text_align": align,
    }
    return el


def _text_tag(content, color="neutral"):
    return {
        "tag": "text_tag",
        "text": {"tag": "plain_text", "content": content},
        "color": color,
    }


def _button_element(label, url):
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": "primary",
        "size": "medium",
        "width": "fill",
        "behaviors": [
            {
                "type": "open_url",
                "default_url": url,
                "pc_url": url,
                "ios_url": url,
                "android_url": url,
            }
        ],
    }


def _img_element(image_key, alt_text):
    return {
        "tag": "img",
        "img_key": image_key,
        "scale_type": "fit_horizontal",
        "preview": True,
        "margin": "0px -12px 0px -12px",
        "alt": {"tag": "plain_text", "content": str(alt_text or "Chasqui 战报")[:100]},
    }


def _metric_col(label, value, sub=None, *, value_size="heading", align="left"):
    """Build a crisp mobile-first vertical KPI column with explicit Card 2.0 text_size hierarchy."""
    elems = [
        _md(f"<font color='grey'>{label}</font>", size="notation", align=align),
        _md(f"**{value}**", size=value_size, align=align),
    ]
    if sub:
        elems.append(_md(f"<font color='grey'>{sub}</font>", size="notation", align=align))
    return {
        "tag": "column",
        "width": "weighted",
        "weight": 1,
        "vertical_align": "top",
        "vertical_spacing": "2px",
        "elements": elems,
    }


def _metric_rows(columns, *, cols=3, background="default", spacing="small"):
    """Chunk columns into cleanly aligned `column_set` rows that stay horizontal on mobile."""
    rows = []
    for idx in range(0, len(columns), cols):
        chunk = list(columns[idx : idx + cols])
        # Keep trailing partial row aligned to the same grid width without stretching a lone tile
        while len(chunk) < cols and len(columns) > cols:
            chunk.append({"tag": "column", "width": "weighted", "weight": 1, "elements": []})
        rows.append(
            {
                "tag": "column_set",
                "flex_mode": "none",
                "background_style": background,
                "horizontal_spacing": spacing,
                "columns": chunk,
            }
        )
    return rows


def _collapsible_panel(title, teaser=None, elements=None, *, expanded=False):
    header_md = f"**{title}**" + (f"  <font color='grey'>{teaser}</font>" if teaser else "")
    return {
        "tag": "collapsible_panel",
        "expanded": expanded,
        "direction": "vertical",
        "vertical_align": "top",
        "vertical_spacing": "8px",
        "padding": "8px 10px",
        "border": {"color": "grey", "corner_radius": "8px"},
        "header": {
            "title": {"tag": "markdown", "content": header_md},
            "vertical_align": "center",
            "padding": "2px 0px 2px 2px",
        },
        "elements": elements or [],
    }


def _hr_zones_chart(zones_s=None, *, zones_pct=None):
    """Build a roomy native VChart horizontal bar chart for Z1-Z5 HR zones (short Y labels for mobile)."""
    values = []
    duration_bits = []
    if isinstance(zones_s, list) and len(zones_s) == 5:
        total = sum(float(v or 0.0) for v in zones_s)
        if total <= 0:
            return None, None
        for idx, (label, _) in enumerate(ZONE_SPECS):
            sec = float(zones_s[idx] or 0.0)
            pct = round((sec / total) * 100.0, 1)
            values.append({"zone": label, "pct": pct})
            duration_bits.append(f"Z{idx + 1} {_fmt_duration(sec)}")
    elif isinstance(zones_pct, list) and len(zones_pct) == 5:
        if sum(float(v or 0.0) for v in zones_pct) <= 0:
            return None, None
        for idx, (label, _) in enumerate(ZONE_SPECS):
            pct = round(float(zones_pct[idx] or 0.0), 1)
            values.append({"zone": label, "pct": pct})
    else:
        return None, None

    max_pct = max((item["pct"] for item in values), default=100.0)
    axis_max = 100 if max_pct >= 70 else max(30, int((max_pct // 10 + 2) * 10))
    chart = {
        "tag": "chart",
        "aspect_ratio": "16:9",
        "color_theme": "brand",
        "preview": True,
        "chart_spec": {
            "type": "bar",
            "direction": "horizontal",
            "data": {"values": values},
            "xField": "pct",
            "yField": "zone",
            "seriesField": "zone",
            "color": [color for _, color in ZONE_SPECS],
            "legends": {"visible": False},
            "label": {"visible": True, "position": "right"},
            "axes": [
                {"orient": "left", "type": "band"},
                {"orient": "bottom", "type": "linear", "min": 0, "max": axis_max},
            ],
        },
    }
    return chart, (" · ".join(duration_bits) if duration_bits else None)


def _aggregate_splits(splits):
    """Aggregate ultra-long split lists so Card JSON stays compact (< 30 KB) and scannable on mobile."""
    n = len(splits)
    if n <= 25:
        bucket_size = 1
    elif n <= 50:
        bucket_size = 2
    elif n <= 100:
        bucket_size = 5
    else:
        bucket_size = 10

    if bucket_size == 1:
        rows = []
        for s in splits:
            dist = float(s.get("distance_m") or 0.0)
            rows.append(
                {
                    "label": f"{s.get('km', len(rows) + 1)}K",
                    "distance_m": dist,
                    "pace_s_km": s.get("pace_s_km"),
                    "avg_gap_s_km": s.get("avg_gap_s_km"),
                    "avg_hr": s.get("avg_hr"),
                    "avg_cadence": s.get("avg_cadence"),
                    "avg_power_w": s.get("avg_power_w"),
                    "elevation_gain_m": s.get("elevation_gain_m"),
                    "elevation_loss_m": s.get("elevation_loss_m"),
                    "is_partial": bool(s.get("is_partial") or (dist > 0 and dist < 980.0)),
                }
            )
        return rows, 1

    rows = []
    for idx in range(0, n, bucket_size):
        chunk = splits[idx : idx + bucket_size]
        first_km = chunk[0].get("km", idx + 1)
        last_km = chunk[-1].get("km", idx + len(chunk))
        label = f"{first_km}K" if first_km == last_km else f"{first_km}–{last_km}K"
        dist = sum(float(s.get("distance_m") or 0.0) for s in chunk)
        time_s = sum(float(s.get("time_s") or 0.0) for s in chunk)
        pace_s = (time_s * 1000.0 / dist) if dist > 0 and time_s > 0 else None

        gap_dist = 0.0
        gap_time = 0.0
        for s in chunk:
            g = s.get("avg_gap_s_km")
            d = float(s.get("distance_m") or 0.0)
            if g and g > 0 and d > 0:
                gap_dist += d
                gap_time += (d / 1000.0) * float(g)
        avg_gap = (gap_time * 1000.0 / gap_dist) if gap_dist > 0 else None

        def _tw_avg(key, items=chunk):
            num = 0.0
            den = 0.0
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
                "label": label,
                "distance_m": dist,
                "pace_s_km": pace_s,
                "avg_gap_s_km": avg_gap,
                "avg_hr": _tw_avg("avg_hr"),
                "avg_cadence": _tw_avg("avg_cadence"),
                "avg_power_w": _tw_avg("avg_power_w"),
                "elevation_gain_m": round(sum(gains), 1) if gains else None,
                "elevation_loss_m": round(sum(losses), 1) if losses else None,
                "is_partial": dist < bucket_size * 980.0 and (idx + bucket_size >= n),
            }
        )
    return rows, bucket_size


def _build_splits_section(splits, *, is_trail=False, total_elev_gain_m=None):
    """Build mobile-calibrated splits heading + native Card 2.0 `table`."""
    if not isinstance(splits, list) or not splits:
        return []
    rows_data, bucket_size = _aggregate_splits(splits)
    if not rows_data:
        return []

    full_paces = [r["pace_s_km"] for r in rows_data if not r["is_partial"] and r.get("pace_s_km")]
    fastest = min(full_paces) if len(full_paces) >= 2 else None
    slowest = max(full_paces) if len(full_paces) >= 2 else None
    if fastest is not None and slowest is not None and abs(slowest - fastest) < 2.0:
        fastest = slowest = None

    max_split_elev = max(
        (
            max(float(r.get("elevation_gain_m") or 0.0), float(r.get("elevation_loss_m") or 0.0))
            for r in rows_data
        ),
        default=0.0,
    )
    max_gap_diff = max(
        (
            abs(float(r["pace_s_km"]) - float(r["avg_gap_s_km"]))
            for r in rows_data
            if r.get("pace_s_km") and r.get("avg_gap_s_km")
        ),
        default=0.0,
    )
    meaningful_terrain = bool(
        is_trail
        or (total_elev_gain_m is not None and float(total_elev_gain_m) >= 60.0)
        or max_split_elev >= 15.0
        or max_gap_diff >= 4.0
    )

    has_gap = meaningful_terrain and any(r.get("avg_gap_s_km") is not None for r in rows_data)
    has_hr = any(r.get("avg_hr") is not None for r in rows_data)
    has_elev = meaningful_terrain and any(
        (r.get("elevation_gain_m") or 0) >= 1.0 or (r.get("elevation_loss_m") or 0) >= 1.0
        for r in rows_data
    )
    has_cad = any(r.get("avg_cadence") is not None for r in rows_data)
    has_pwr = any(r.get("avg_power_w") is not None for r in rows_data)

    # Feishu fixed table columns require widths of 80–600 px; compact mobile
    # columns use content-based auto widths so flat runs fit cleanly without overflow.
    columns = [
        {
            "name": "km",
            "display_name": "分段",
            "width": "auto",
            "data_type": "lark_md",
            "horizontal_align": "left",
        },
        {
            "name": "pace",
            "display_name": "配速",
            "width": "auto",
            "data_type": "text",
            "horizontal_align": "right",
        },
    ]
    if has_gap:
        columns.append(
            {
                "name": "gap",
                "display_name": "GAP",
                "width": "auto",
                "data_type": "text",
                "horizontal_align": "right",
            }
        )
    if has_hr:
        columns.append(
            {
                "name": "hr",
                "display_name": "心率",
                "width": "auto",
                "data_type": "text",
                "horizontal_align": "right",
            }
        )
    if has_elev:
        columns.append(
            {
                "name": "elev",
                "display_name": "爬/降",
                "width": "auto",
                "data_type": "text",
                "horizontal_align": "right",
            }
        )
    if has_cad:
        columns.append(
            {
                "name": "cad",
                "display_name": "步频",
                "width": "auto",
                "data_type": "text",
                "horizontal_align": "right",
            }
        )
    if has_pwr:
        columns.append(
            {
                "name": "pwr",
                "display_name": "功率",
                "width": "auto",
                "data_type": "text",
                "horizontal_align": "right",
            }
        )

    table_rows = []
    for r in rows_data:
        km_cell = f"**{r['label']}**"
        if r["is_partial"]:
            km_cell += f" <text_tag color='neutral'>{r['distance_m'] / 1000.0:.2f}</text_tag>"
        elif fastest is not None and r.get("pace_s_km") == fastest:
            km_cell += " <text_tag color='green'>快</text_tag>"
        elif slowest is not None and r.get("pace_s_km") == slowest:
            km_cell += " <text_tag color='orange'>慢</text_tag>"

        row_obj = {
            "km": km_cell,
            "pace": _fmt_pace(r.get("pace_s_km"), with_unit=False),
        }
        if has_gap:
            row_obj["gap"] = _fmt_pace(r.get("avg_gap_s_km"), with_unit=False)
        if has_hr:
            row_obj["hr"] = f"{round(r['avg_hr'])}" if r.get("avg_hr") is not None else "—"
        if has_elev:
            g_m = round(r.get("elevation_gain_m") or 0)
            l_m = round(r.get("elevation_loss_m") or 0)
            row_obj["elev"] = f"+{g_m}/-{l_m}" if (g_m > 0 or l_m > 0) else "—"
        if has_cad:
            row_obj["cad"] = f"{round(r['avg_cadence'])}" if r.get("avg_cadence") is not None else "—"
        if has_pwr:
            row_obj["pwr"] = f"{round(r['avg_power_w'])}W" if r.get("avg_power_w") is not None else "—"
        table_rows.append(row_obj)

    sub_hint = None
    if bucket_size > 1:
        sub_hint = f"共 {len(splits)} km，按每 {bucket_size} km 聚合（{len(table_rows)} 行）· 逐公里明细见网页"
    elif fastest is not None and slowest is not None:
        sub_hint = f"共 {len(splits)} 段 · 最快 {_fmt_pace(fastest)} · 最慢 {_fmt_pace(slowest)}"
    else:
        sub_hint = f"共 {len(splits)} 段"

    return [
        {
            "tag": "column_set",
            "flex_mode": "none",
            "background_style": "default",
            "horizontal_spacing": "small",
            "columns": [
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "vertical_spacing": "2px",
                    "elements": [
                        _md("**每公里分段**", size="normal"),
                        _md(f"<font color='grey'>{sub_hint}</font>", size="notation"),
                    ],
                }
            ],
        },
        {
            "tag": "table",
            "page_size": min(8, len(table_rows)),
            "row_height": "low",
            "freeze_first_column": True,
            "header_style": {
                "text_align": "left",
                "text_size": "normal",
                "background_style": "grey",
                "bold": True,
                "lines": 1,
            },
            "columns": columns,
            "rows": table_rows,
        },
    ]


def _build_single_run_card(data, base_url, *, image_key=None):
    result = data["result"]
    scores = result["single_scores"]
    overall = result["overall_scores_update"]
    review = result["ai_review"]
    metrics = data.get("metrics") or {}
    activity_id = data.get("activity_id")

    q_score = float(scores["quality_score"])
    subtype = data.get("run_subtype") or "road_run"
    is_trail = subtype == "trail_run" or "越野" in str(result.get("run_type_label_zh", ""))
    discipline_profile = data.get("discipline_profile") or "dual"
    template = "turquoise" if is_trail else ("green" if q_score >= 85 else ("blue" if q_score >= 70 else "orange"))

    dist_km = float(data.get("distance_m") or 0.0) / 1000.0
    duration_s = data.get("duration_s")
    elev_m = metrics.get("elevation_gain_m")
    elev_str = f" · +{round(elev_m)}m" if elev_m and elev_m >= 50 else ""
    title = f"{result['run_type_label_zh']} · {dist_km:.2f} km{elev_str}"[:160]

    dt_str = _fmt_local_dt(data.get("start_time_local"))
    act_title = str(data.get("title") or "").strip()
    subtitle = " · ".join(part for part in (dt_str, act_title) if part)[:120]

    sub_label, sub_color = SUBTYPE_LABELS.get(subtype, ("跑步", "neutral"))
    header_tags = [_text_tag(sub_label, sub_color)]
    itra_single = scores.get("itra_score")
    grade = str(data.get("data_quality_grade") or "").upper()
    if is_trail and isinstance(itra_single, dict) and itra_single.get("realized_score") is not None:
        cat = itra_single.get("category")
        itra_tag = f"{cat}组 · ITRA {itra_single['realized_score']}" if cat else f"ITRA {itra_single['realized_score']}"
        header_tags.append(_text_tag(itra_tag, "turquoise"))
    elif grade in {"C", "D"}:
        header_tags.append(_text_tag(f"数据 {grade}", GRADE_COLORS.get(grade, "orange")))
    elif data.get("calibrated"):
        header_tags.append(_text_tag("已校准", "wathet"))

    def _coach_panel():
        coach_elems = []
        if review.get("headline"):
            coach_elems.append(_md(f"**{review['headline']}**", size="heading"))
        coach_lines = []
        if review.get("summary"):
            coach_lines.append(review["summary"])
        if overall.get("update_reasoning"):
            coach_lines.append(f"<font color='grey'>{overall['update_reasoning']}</font>")
        if review.get("highlights"):
            coach_lines.append("<text_tag color='green'>亮点</text_tag> " + "；".join(review["highlights"][:3]))
        if review.get("issues"):
            coach_lines.append("<text_tag color='orange'>待改进</text_tag> " + "；".join(review["issues"][:2]))
        if review.get("next_workout_suggestion"):
            coach_lines.append("**下次建议**：" + review["next_workout_suggestion"])
        if review.get("recovery_tip"):
            coach_lines.append("**恢复提示**：" + review["recovery_tip"])
        if coach_lines:
            coach_elems.append(_md("\n\n".join(coach_lines)[:6000], size="normal"))
        next_teaser = _short_snippet(review.get("next_workout_suggestion"), limit=20)
        return _collapsible_panel(
            "私教复盘与建议",
            f"下次：{next_teaser}" if next_teaser else "亮点 · 改进 · 恢复建议",
            coach_elems,
            expanded=False,
        )

    header = {
        "title": {"tag": "plain_text", "content": title},
        "template": template,
    }
    if subtitle:
        header["subtitle"] = {"tag": "plain_text", "content": subtitle}
    if header_tags:
        header["text_tag_list"] = header_tags[:3]

    if image_key:
        img_elements = [_img_element(image_key, title), _coach_panel()]
        if base_url:
            target = f"{base_url}/#/activities/{activity_id}" if activity_id else base_url
            img_elements.append(_button_element("查看轨迹与配速曲线", target))
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": header,
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 14px 12px",
                "vertical_spacing": "10px",
                "elements": img_elements,
            },
        }

    elements = []

    # --- [Default Visible] 1. Unified Soft-Grey Hero Score Banner (3 symmetrical centered columns) ---
    if discipline_profile == "trail_only" or (discipline_profile != "road_only" and is_trail):
        primary_label = "越野综合分"
        primary_score = f"{overall['trail_ability_score']:.1f}"
        primary_delta = _fmt_delta_colored(overall.get("trail_delta"))
    else:
        primary_label = "路跑综合分"
        primary_score = f"{overall['road_ability_score']:.1f}"
        primary_delta = _fmt_delta_colored(overall.get("road_delta"))

    hero_cols = [
        _metric_col("单次能力", f"{scores['ability_score']:.1f}", value_size="heading-2", align="center"),
        _metric_col("执行质量", f"{scores['quality_score']:.1f}", value_size="heading-2", align="center"),
        _metric_col(primary_label, primary_score, primary_delta, value_size="heading-2", align="center"),
    ]
    elements.extend(_metric_rows(hero_cols, cols=3, background="grey"))

    # Optional sleek 1-line secondary discipline & ITRA caption (keeps hero columns equal height!)
    meta_strip_bits = []
    if discipline_profile == "dual":
        if is_trail:
            meta_strip_bits.append(
                f"路跑综合分 {overall['road_ability_score']:.1f} ({overall.get('road_delta', 0):+.1f})"
            )
        else:
            meta_strip_bits.append(
                f"越野综合分 {overall['trail_ability_score']:.1f} ({overall.get('trail_delta', 0):+.1f})"
            )
    itra_overall = overall.get("itra_index")
    if is_trail and isinstance(itra_single, dict) and itra_single.get("realized_score") is not None:
        r_lo, r_hi = itra_single.get("range_low"), itra_single.get("range_high")
        r_txt = f" ({r_lo}–{r_hi})" if r_lo is not None and r_hi is not None else ""
        pot_txt = f" · 潜力~{itra_single['potential_score']}" if itra_single.get("potential_score") else ""
        meta_strip_bits.append(f"本场 ITRA **{itra_single['realized_score']}**{r_txt}{pot_txt}")
    if is_trail and isinstance(itra_overall, dict) and itra_overall.get("score") is not None:
        ov_lo, ov_hi = itra_overall.get("range_low"), itra_overall.get("range_high")
        ov_rng = f" ({ov_lo}–{ov_hi})" if ov_lo is not None and ov_hi is not None else ""
        meta_strip_bits.append(f"综合 ITRA 预估 **{itra_overall['score']}**{ov_rng}")
    if meta_strip_bits:
        elements.append(_md(f"<font color='grey'>{' · '.join(meta_strip_bits)}</font>", size="notation", align="center"))

    # --- [Default Visible] 2. Clean White 3x2 Core Workout KPI Grid (12px label / 16px bold value) ---
    avg_pace_s = metrics.get("avg_pace_s_per_km") or (
        (float(duration_s) * 1000.0 / float(data["distance_m"]))
        if duration_s and data.get("distance_m")
        else None
    )
    avg_gap_s = metrics.get("avg_gap_s_per_km")
    itra_eq = metrics.get("itra_eq_km")
    if itra_eq is None and elev_m is not None and elev_m >= 50:
        itra_eq = round(dist_km + float(elev_m) / 100.0, 1)
    dist_sub = f"ITRA等强 {float(itra_eq):.1f}km" if (is_trail or (elev_m and elev_m >= 100)) and itra_eq else None

    if is_trail and avg_gap_s is not None:
        pace_label, pace_val, pace_sub = "均 GAP", _fmt_pace(avg_gap_s), f"实测 {_fmt_pace(avg_pace_s, with_unit=False)}"
    else:
        pace_label = "均配速"
        pace_val = _fmt_pace(avg_pace_s)
        pace_sub = f"GAP {_fmt_pace(avg_gap_s, with_unit=False)}" if avg_gap_s is not None else None

    hr_val = f"{round(metrics['avg_hr'])} bpm" if metrics.get("avg_hr") is not None else "—"
    hr_sub = f"最高 {round(metrics['max_hr'])}" if metrics.get("max_hr") is not None else None

    elev_val = f"+{round(elev_m)} m" if elev_m is not None and elev_m > 0 else "0 m"
    elev_sub = (
        f"爬坡 VAM {round(metrics['climbing_vam_m_per_h'])}"
        if metrics.get("climbing_vam_m_per_h") is not None
        else None
    )

    dec_val = metrics.get("aerobic_decoupling_pct")
    if metrics.get("efficiency_factor") is not None:
        sixth_col = _metric_col(
            "效率 EF",
            _fmt_num(metrics.get("efficiency_factor"), 2),
            f"解耦 {dec_val:.1f}%" if dec_val is not None else None,
        )
    elif metrics.get("avg_cadence") is not None:
        sixth_col = _metric_col(
            "平均步频",
            f"{round(metrics['avg_cadence'])} spm",
            f"NP {round(metrics['normalized_power_w'])}W" if metrics.get("normalized_power_w") else None,
        )
    else:
        sixth_col = _metric_col(
            "训练负荷",
            _fmt_num(metrics.get("banister_trimp") or metrics.get("training_load"), 1),
        )

    kpi_cols = [
        _metric_col("距离", f"{dist_km:.2f} km", dist_sub),
        _metric_col(pace_label, pace_val, pace_sub),
        _metric_col("移动时长", _fmt_duration(duration_s)),
        _metric_col("均心率", hr_val, hr_sub),
        _metric_col("累计爬升", elev_val, elev_sub),
        sixth_col,
    ]
    elements.extend(_metric_rows(kpi_cols, cols=3, background="default"))

    # --- [Default Visible] 2.5 Instant Coach Takeaway (Above the fold!) ---
    headline_txt = str(review.get("headline") or "").strip()
    summary_snip = _short_snippet(review.get("summary"), limit=64)
    if headline_txt:
        takeaway_md = f"**{headline_txt}**"
        if summary_snip and summary_snip != headline_txt:
            takeaway_md += f"\n<font color='grey'>{summary_snip}</font>"
        elements.append(_md(takeaway_md, size="normal"))

    # --- [Default Visible] 3. Per-km Splits Table ---
    splits_els = _build_splits_section(
        metrics.get("splits"),
        is_trail=is_trail,
        total_elev_gain_m=elev_m,
    )
    if splits_els:
        elements.append({"tag": "hr"})
        elements.extend(splits_els)

    elements.append({"tag": "hr"})

    # --- [Collapsible 1] Aerobic Efficiency & HR Zones (Native VChart Horizontal Bar) ---
    zones_s = metrics.get("hr_zones_s")
    aerobic_elems = []
    aero_teaser_bits = []
    hr_chart, dur_legend = _hr_zones_chart(zones_s=zones_s)
    if hr_chart:
        total_z = sum(float(v or 0.0) for v in zones_s)
        low_pct = (float(zones_s[0] or 0) + float(zones_s[1] or 0)) * 100.0 / total_z
        mid_pct = float(zones_s[2] or 0) * 100.0 / total_z
        high_pct = (float(zones_s[3] or 0) + float(zones_s[4] or 0)) * 100.0 / total_z
        aero_teaser_bits.append(f"Z1–Z2 {low_pct:.0f}%")
        aerobic_elems.append(hr_chart)
        aerobic_elems.append(
            _md(
                f"<font color='grey'>区间占比（%）· 低强度 **{low_pct:.0f}%** · 节奏 **{mid_pct:.0f}%** · 高强度 **{high_pct:.0f}%**（有效 {_fmt_duration(total_z)}）</font>",
                size="notation",
            )
        )
        if dur_legend:
            aerobic_elems.append(_md(f"<font color='grey'>{dur_legend}</font>", size="notation"))
    else:
        aerobic_elems.append(_md("<font color='grey'>本次跑步未记录有效心率数据。</font>", size="notation"))

    if metrics.get("efficiency_factor") is not None:
        aero_teaser_bits.append(f"EF {metrics['efficiency_factor']:.2f}")
    elif dec_val is not None:
        aero_teaser_bits.append(f"解耦 {dec_val:.1f}%")

    aero_cols = []
    if avg_gap_s is not None:
        aero_cols.append(_metric_col("等强配速 GAP", _fmt_pace(avg_gap_s), value_size="normal"))
    if metrics.get("efficiency_factor") is not None:
        aero_cols.append(_metric_col("效率因子 EF", _fmt_num(metrics.get("efficiency_factor"), 2), value_size="normal"))
    if dec_val is not None:
        aero_cols.append(_metric_col("有氧解耦 Pw:Hr", _fmt_num(dec_val, 1, "%"), value_size="normal"))
    eff_vdot = metrics.get("effective_vdot") or metrics.get("estimated_vdot")
    if eff_vdot is not None:
        aero_cols.append(_metric_col("有效跑力 VDOT", _fmt_num(eff_vdot, 1), value_size="normal"))
    if metrics.get("max_hr") is not None:
        aero_cols.append(_metric_col("最大心率", _fmt_num(metrics.get("max_hr"), 0, " bpm"), value_size="normal"))
    if metrics.get("hr_reserve_pct") is not None:
        aero_cols.append(_metric_col("心率储备 %HRR", _fmt_num(metrics.get("hr_reserve_pct"), 1, "%"), value_size="normal"))
    trimp_val = metrics.get("banister_trimp") or metrics.get("training_load")
    if trimp_val is not None:
        aero_cols.append(_metric_col("训练负荷 TRIMP", _fmt_num(trimp_val, 1), value_size="normal"))
    if metrics.get("late_fade_pct") is not None:
        aero_cols.append(_metric_col("后半程衰减", _fmt_num(metrics.get("late_fade_pct"), 1, "%"), value_size="normal"))
    if aero_cols:
        aerobic_elems.extend(_metric_rows(aero_cols, cols=2, background="default"))
    elements.append(
        _collapsible_panel(
            "有氧效率与心率区间",
            " · ".join(aero_teaser_bits[:2]) or None,
            aerobic_elems,
            expanded=False,
        )
    )

    # --- [Collapsible 2] Power, Running Form, Terrain & Load ---
    form_cols = []
    form_teaser = []
    if metrics.get("avg_cadence") is not None or metrics.get("avg_stride_length_m") is not None:
        form_cols.append(
            _metric_col(
                "步频 / 步幅",
                f"{_fmt_num(metrics.get('avg_cadence'), 0)} / {_fmt_num(metrics.get('avg_stride_length_m'), 2, 'm')}",
                value_size="normal",
            )
        )
        if metrics.get("avg_cadence") is not None:
            form_teaser.append(f"步频 {round(metrics['avg_cadence'])}")
    if metrics.get("gct_ms") is not None:
        form_cols.append(_metric_col("触地时间 GCT", _fmt_num(metrics.get("gct_ms"), 0, " ms"), value_size="normal"))
    if metrics.get("vertical_oscillation_cm") is not None or metrics.get("vertical_ratio_pct") is not None:
        form_cols.append(
            _metric_col(
                "垂直振幅 / 比",
                f"{_fmt_num(metrics.get('vertical_oscillation_cm'), 1, 'cm')} / {_fmt_num(metrics.get('vertical_ratio_pct'), 1, '%')}",
                value_size="normal",
            )
        )
    if metrics.get("avg_power_w") is not None or metrics.get("normalized_power_w") is not None:
        form_cols.append(
            _metric_col(
                "均功率 / NP",
                f"{_fmt_num(metrics.get('avg_power_w'), 0, 'W')} / {_fmt_num(metrics.get('normalized_power_w'), 0, 'W')}",
                value_size="normal",
            )
        )
        if metrics.get("normalized_power_w") is not None:
            form_teaser.append(f"NP {round(metrics['normalized_power_w'])}W")
    if metrics.get("intensity_factor") is not None or metrics.get("variability_index") is not None:
        form_cols.append(
            _metric_col(
                "强度 IF / 波动 VI",
                f"{_fmt_num(metrics.get('intensity_factor'), 2)} / {_fmt_num(metrics.get('variability_index'), 2)}",
                value_size="normal",
            )
        )
    if metrics.get("climbing_vam_m_per_h") is not None or metrics.get("descending_vam_m_per_h") is not None:
        form_cols.append(
            _metric_col(
                "爬坡 / 下坡 VAM",
                f"{_fmt_num(metrics.get('climbing_vam_m_per_h'), 0)} / {_fmt_num(metrics.get('descending_vam_m_per_h'), 0)} m/h",
                value_size="normal",
            )
        )
        if metrics.get("climbing_vam_m_per_h") is not None and len(form_teaser) < 2:
            form_teaser.append(f"VAM {round(metrics['climbing_vam_m_per_h'])}")
    if metrics.get("climb_density_m_km") is not None or itra_eq is not None:
        form_cols.append(
            _metric_col(
                "爬升密度 / 等强",
                f"{_fmt_num(metrics.get('climb_density_m_km'), 1, ' m/km')} / {_fmt_num(itra_eq, 1, 'km')}",
                value_size="normal",
            )
        )
    if metrics.get("pace_cv") is not None or metrics.get("split_ratio") is not None:
        cv_s = f"{metrics['pace_cv'] * 100:.1f}%" if metrics.get("pace_cv") is not None else "—"
        form_cols.append(_metric_col("配速 CV / 负劈比", f"{cv_s} / {_fmt_num(metrics.get('split_ratio'), 2)}", value_size="normal"))
    if metrics.get("aerobic_training_effect") is not None or metrics.get("anaerobic_training_effect") is not None:
        form_cols.append(
            _metric_col(
                "有氧 / 无氧 TE",
                f"{_fmt_num(metrics.get('aerobic_training_effect'), 1)} / {_fmt_num(metrics.get('anaerobic_training_effect'), 1)}",
                value_size="normal",
            )
        )
    if metrics.get("avg_respiration_rate") is not None:
        form_cols.append(
            _metric_col(
                "呼吸率（均/大）",
                f"{_fmt_num(metrics.get('avg_respiration_rate'), 1)} / {_fmt_num(metrics.get('max_respiration_rate'), 1)}",
                value_size="normal",
            )
        )
    if metrics.get("atl_snapshot") is not None or metrics.get("ctl_snapshot") is not None:
        form_cols.append(
            _metric_col(
                "ATL / CTL / TSB",
                f"{_fmt_num(metrics.get('atl_snapshot'), 0)} / {_fmt_num(metrics.get('ctl_snapshot'), 0)} / {_fmt_num(metrics.get('tsb_snapshot'), 0)}",
                value_size="normal",
            )
        )
        if metrics.get("tsb_snapshot") is not None and len(form_teaser) < 2:
            form_teaser.append(f"TSB {float(metrics['tsb_snapshot']):+.0f}")

    terrain = metrics.get("terrain_pace_s_km") or {}
    has_terrain = any(terrain.get(k) is not None for k in ("uphill", "flat", "downhill"))
    segments = metrics.get("segments") or []

    if form_cols or has_terrain or segments:
        form_elems = []
        if form_cols:
            form_elems.extend(_metric_rows(form_cols, cols=2, background="default"))
        if has_terrain:
            form_elems.append(_md("<font color='grey'>三地形均配速（坡度分段）</font>", size="notation"))
            form_elems.extend(
                _metric_rows(
                    [
                        _metric_col("上坡 >+3%", _fmt_pace(terrain.get("uphill"), with_unit=False), value_size="normal", align="center"),
                        _metric_col("平路 ±3%", _fmt_pace(terrain.get("flat"), with_unit=False), value_size="normal", align="center"),
                        _metric_col("下坡 <-3%", _fmt_pace(terrain.get("downhill"), with_unit=False), value_size="normal", align="center"),
                    ],
                    cols=3,
                    background="grey",
                )
            )
        if segments:
            seg_chips = [
                f"<text_tag color='neutral'>{SEGMENT_LABELS.get(s.get('type'), s.get('type') or '阶段')} {_fmt_duration(s.get('duration_s'))}</text_tag>"
                for s in segments[:8]
            ]
            form_elems.append(_md(" ".join(seg_chips), size="notation"))
        elements.append(
            _collapsible_panel(
                "跑姿、功率与地形",
                " · ".join(form_teaser[:2]) or None,
                form_elems,
                expanded=False,
            )
        )

    # --- [Collapsible 3] Quality Breakdown & 5D Snapshot + Race Predictions ---
    qb = scores.get("quality_breakdown") or {}
    road_dims = overall.get("road_five_dimensions")
    trail_dims = normalize_trail_breakdown(overall.get("trail_breakdown"))
    show_trail_dims = discipline_profile == "trail_only" or (discipline_profile != "road_only" and is_trail)
    active_dims = trail_dims if show_trail_dims else road_dims
    dim_specs = TRAIL_DIM_LABELS if show_trail_dims else ROAD_DIM_LABELS
    est_map = overall.get("estimated_trail_times") if show_trail_dims else overall.get("estimated_race_times")

    if qb or active_dims or est_map:
        snap_elems = []
        snap_teaser = None
        if qb:
            qb_bits = [f"{lbl} **{float(qb[k]):.0f}**" for k, lbl in QUALITY_LABELS if qb.get(k) is not None]
            if qb_bits:
                snap_elems.append(_md("<font color='grey'>执行质量拆解</font>\n" + " · ".join(qb_bits), size="notation"))
        if isinstance(active_dims, dict):
            dim_bits = [
                f"{lbl} **{float(active_dims[k]):.0f}**"
                for k, lbl in dim_specs
                if active_dims.get(k) is not None
            ]
            if dim_bits:
                snap_label = "越野五维能力" if show_trail_dims else "路跑五维能力"
                snap_elems.append(_md(f"<font color='grey'>{snap_label}</font>\n" + " · ".join(dim_bits), size="notation"))
        if isinstance(est_map, dict):
            pairs = (
                (("20K/+1k", "20k"), ("30K/+1.5k", "30k"), ("50K/+2.5k", "50k"), ("100K/+5k", "100k"))
                if show_trail_dims
                else (("5K", "5k"), ("10K", "10k"), ("半马", "half_marathon"), ("全马", "marathon"))
            )
            est_cols = [
                _metric_col(lbl, _fmt_range(est_map[k]), value_size="normal")
                for lbl, k in pairs
                if est_map.get(k)
            ]
            if est_cols:
                snap_elems.append(_md("<font color='grey'>当前完赛预估</font>", size="notation"))
                snap_elems.extend(_metric_rows(est_cols, cols=2, background="default"))
                if show_trail_dims and est_map.get("50k"):
                    snap_teaser = f"50K {_fmt_range(est_map['50k'])}"
                elif not show_trail_dims and est_map.get("half_marathon"):
                    snap_teaser = f"半马 {_fmt_range(est_map['half_marathon'])}"
        if snap_elems:
            elements.append(
                _collapsible_panel(
                    "评分拆解与完赛预估",
                    snap_teaser or "五维与预估",
                    snap_elems,
                    expanded=False,
                )
            )

    # --- [Collapsible 4] Coach Review & Suggestions ---
    elements.append(_coach_panel())

    if base_url:
        target = f"{base_url}/#/activities/{activity_id}" if activity_id else base_url
        elements.append(_button_element("查看轨迹与配速曲线", target))

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": header,
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 14px 12px",
            "vertical_spacing": "10px",
            "elements": elements,
        },
    }


def _build_periodic_report_card(data, base_url, *, image_key=None):
    stats = data.get("stats") or {}
    report = data.get("report") or {}
    report_id = data.get("report_id")
    is_monthly = data.get("report_type") == "monthly"
    discipline_profile = stats.get("discipline_profile") or "dual"
    template = "indigo" if is_monthly else ("turquoise" if discipline_profile == "trail_only" else "blue")

    rtype_label = "月度复盘" if is_monthly else "周度复盘"
    raw_title = str(data.get("title") or report.get("headline") or f"Chasqui · {rtype_label}")
    title = raw_title[:160]

    p_start = stats.get("period_start") or ""
    p_end = stats.get("period_end") or ""
    partial_tag = "（截至当前）" if stats.get("is_partial") else ""
    subtitle = (
        f"{p_start} 至 {p_end}{partial_tag}" if p_start and p_end else str(data.get("period_key") or "")
    )

    header_tags = [_text_tag(rtype_label, "indigo" if is_monthly else "blue")]
    vol_pct = stats.get("volume_change_pct")
    if vol_pct is not None:
        vol_color = "orange" if vol_pct > 25 else ("green" if vol_pct > 0 else "neutral")
        header_tags.append(_text_tag(f"跑量 {vol_pct:+.1f}%", vol_color))

    def _review_panel():
        body_elems = []
        if report.get("headline"):
            body_elems.append(_md(f"**{report['headline']}**", size="heading"))
        body_lines = []
        if report.get("summary"):
            body_lines.append(report["summary"])
        if report.get("highlights"):
            body_lines.append("<text_tag color='green'>亮点</text_tag> " + "；".join(report["highlights"][:3]))
        if report.get("fatigue_and_risk"):
            body_lines.append("<text_tag color='orange'>负荷与风险</text_tag> " + report["fatigue_and_risk"])
        if report.get("next_period_focus"):
            body_lines.append("**下周期重点**：\n" + "\n".join(f"- {item}" for item in report["next_period_focus"][:4]))
        if body_lines:
            body_elems.append(_md("\n\n".join(body_lines)[:6000], size="normal"))
        if not body_elems:
            return None
        return _collapsible_panel("周期复盘总结与下周期重点", "亮点 · 负荷 · 下周期重点", body_elems, expanded=False)

    header = {
        "title": {"tag": "plain_text", "content": title},
        "template": template,
        "text_tag_list": header_tags[:3],
    }
    if subtitle:
        header["subtitle"] = {"tag": "plain_text", "content": subtitle}

    if image_key:
        img_elements = [_img_element(image_key, title)]
        rev_panel = _review_panel()
        if rev_panel:
            img_elements.append(rev_panel)
        if base_url:
            target = f"{base_url}/#/reports/{report_id}" if report_id else f"{base_url}/#/reports"
            img_elements.append(_button_element("查看完整周期复盘", target))
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": header,
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 14px 12px",
                "vertical_spacing": "10px",
                "elements": img_elements,
            },
        }

    elements = []

    # --- [Default Visible] 1. Unified Soft-Grey Volume Hero Banner ---
    dur_h = float(stats.get("total_duration_s") or 0.0) / 3600.0
    vol_sub = f"环比 {vol_pct:+.1f}%" if vol_pct is not None else (f"{dur_h:.1f} 小时" if dur_h > 0 else None)
    elev_sub = f"{dur_h:.1f} h" if dur_h > 0 and vol_pct is not None else None

    hero_cols = [
        _metric_col("有效训练", f"{stats.get('run_count', 0)} 次", value_size="heading-2", align="center"),
        _metric_col(
            "累计跑量",
            f"{float(stats.get('total_distance_km') or 0.0):.1f} km",
            vol_sub,
            value_size="heading-2",
            align="center",
        ),
        _metric_col(
            "累计爬升",
            f"+{round(stats.get('total_elevation_gain_m') or 0)} m",
            elev_sub,
            value_size="heading-2",
            align="center",
        ),
    ]
    elements.extend(_metric_rows(hero_cols, cols=3, background="grey"))

    # --- [Default Visible] 2. Secondary White KPI Strip (Ability / Seiler / Load) ---
    end_ab = stats.get("ability_end") or {}
    r_delta = stats.get("road_delta")
    t_delta = stats.get("trail_delta")
    road_sc = end_ab.get("road_ability_score")
    trail_sc = end_ab.get("trail_ability_score")

    secondary_ab_note = None
    if discipline_profile == "trail_only" and trail_sc is not None:
        ab_col = _metric_col("越野综合分", f"{trail_sc:.1f}", _fmt_delta_colored(t_delta))
    elif discipline_profile == "road_only" and road_sc is not None:
        ab_col = _metric_col("路跑综合分", f"{road_sc:.1f}", _fmt_delta_colored(r_delta))
    elif road_sc is not None and trail_sc is not None:
        ab_col = _metric_col("路跑综合分", f"{road_sc:.1f}", _fmt_delta_colored(r_delta))
        secondary_ab_note = f"越野综合分 {trail_sc:.1f}" + (f" ({t_delta:+.1f})" if t_delta is not None else "")
    elif trail_sc is not None:
        ab_col = _metric_col("越野综合分", f"{trail_sc:.1f}", _fmt_delta_colored(t_delta))
    elif road_sc is not None:
        ab_col = _metric_col("路跑综合分", f"{road_sc:.1f}", _fmt_delta_colored(r_delta))
    else:
        ab_col = _metric_col("能力评估", "已归档")

    seiler = stats.get("seiler_80_20")
    hr_cov = stats.get("hr_coverage_ratio")
    if seiler:
        cov_s = f"覆盖 {hr_cov * 100:.0f}%" if hr_cov is not None else None
        seiler_col = _metric_col("80/20 分布", f"{seiler['low_pct']:.0f}/{seiler['high_pct']:.0f}%", cov_s)
    else:
        seiler_col = _metric_col("心率分布", "样本不足")

    load_end = stats.get("load_end") or {}
    if load_end.get("tsb") is not None:
        load_col = _metric_col(
            "周期末 TSB",
            f"{float(load_end['tsb']):+.1f}",
            f"CTL {load_end.get('ctl', 0):.0f}",
        )
    elif stats.get("avg_ef") is not None:
        load_col = _metric_col(
            "平均 EF",
            f"{stats['avg_ef']:.2f}",
            f"解耦 {stats['avg_decoupling_pct']:.1f}%" if stats.get("avg_decoupling_pct") is not None else None,
        )
    else:
        load_col = _metric_col("有效评分", f"{stats.get('scored_count', stats.get('run_count', 0))} 次")

    elements.extend(_metric_rows([ab_col, seiler_col, load_col], cols=3, background="default"))
    if secondary_ab_note:
        elements.append(_md(f"<font color='grey'>{secondary_ab_note}</font>", size="notation"))

    # --- [Default Visible] 2.5 Period Headline Takeaway ---
    rep_headline = str(report.get("headline") or "").strip()
    rep_snip = _short_snippet(report.get("summary"), limit=68)
    if rep_headline or rep_snip:
        rep_takeaway = f"**{rep_headline}**" if rep_headline else ""
        if rep_snip and rep_snip != rep_headline:
            rep_takeaway = (rep_takeaway + "\n" if rep_takeaway else "") + f"<font color='grey'>{rep_snip}</font>"
        elements.append(_md(rep_takeaway, size="normal"))

    # --- [Default Visible] 3. Key Runs Native Table ---
    key_runs = stats.get("key_runs") or []
    if key_runs:
        elements.append({"tag": "hr"})
        elements.append(_md(f"**重点训练课**  <font color='grey'>Top {len(key_runs)}</font>", size="normal"))
        run_rows = []
        for kr in key_runs[:6]:
            elev_txt = f" +{round(kr['elevation_gain_m'])}m" if (kr.get("elevation_gain_m") or 0) >= 30 else ""
            ab_s = f"{kr['ability_score']:.0f}" if kr.get("ability_score") is not None else "—"
            q_s = f"{kr['quality_score']:.0f}" if kr.get("quality_score") is not None else "—"
            run_rows.append(
                {
                    "date": str(kr.get("date") or "")[5:10] or "—",
                    "name": str(kr.get("title") or "训练")[:14],
                    "dist": f"{float(kr.get('distance_km') or 0):.1f}k{elev_txt}",
                    "score": f"{ab_s}/{q_s}",
                }
            )
        elements.append(
            {
                "tag": "table",
                "page_size": min(8, len(run_rows)),
                "row_height": "low",
                "freeze_first_column": True,
                "header_style": {
                    "text_align": "left",
                    "text_size": "normal",
                    "background_style": "grey",
                    "bold": True,
                    "lines": 1,
                },
                "columns": [
                    {"name": "date", "display_name": "日期", "width": "auto", "data_type": "text", "horizontal_align": "left"},
                    {"name": "name", "display_name": "训练课", "width": "auto", "data_type": "text", "horizontal_align": "left"},
                    {"name": "dist", "display_name": "距离", "width": "auto", "data_type": "text", "horizontal_align": "right"},
                    {"name": "score", "display_name": "能/质", "width": "auto", "data_type": "text", "horizontal_align": "right"},
                ],
                "rows": run_rows,
            }
        )

    elements.append({"tag": "hr"})

    # --- [Collapsible 1] Periodic HR Zones Native VChart Bar ---
    p_chart, p_dur_legend = _hr_zones_chart(
        zones_s=stats.get("hr_zones_s"),
        zones_pct=stats.get("hr_zones_pct"),
    )
    if p_chart:
        chart_elems = [p_chart]
        if seiler:
            cov_txt = f"（覆盖 {hr_cov * 100:.0f}%）" if hr_cov is not None else ""
            chart_elems.append(
                _md(
                    f"<font color='grey'>低强度 **{seiler['low_pct']:.1f}%** · 节奏 **{seiler['mid_pct']:.1f}%** · 高强度 **{seiler['high_pct']:.1f}%**{cov_txt}</font>",
                    size="notation",
                )
            )
        if p_dur_legend:
            chart_elems.append(_md(f"<font color='grey'>{p_dur_legend}</font>", size="notation"))
        teaser = f"Z1–Z2 {seiler['low_pct']:.0f}%" if seiler else "Z1–Z5 分布"
        elements.append(_collapsible_panel("心率区间与强度分布", teaser, chart_elems, expanded=False))

    # --- [Collapsible 2] Upcoming Race Goals Live Prediction ---
    upcoming_goals = stats.get("upcoming_goals") or []
    if upcoming_goals:
        goal_lines = []
        for g in upcoming_goals[:3]:
            g_name = g.get("name") or "目标赛事"
            d_left = g.get("days_to_race")
            pred = g.get("prediction") if isinstance(g.get("prediction"), dict) else None
            header_line = f"**{g_name}**" + (f" · 倒计时 {d_left} 天" if d_left is not None else "")
            detail_bits = []
            if g.get("target"):
                detail_bits.append(f"目标 **{g['target']}**")
            if pred and pred.get("estimated_range"):
                detail_bits.append(f"预估 {_fmt_range(pred['estimated_range'])}")
            if pred and pred.get("target_gap_label_zh"):
                detail_bits.append(f"<font color='grey'>{pred['target_gap_label_zh']}</font>")
            goal_lines.append(header_line + ("\n" + " · ".join(detail_bits) if detail_bits else ""))
        elements.append(
            _collapsible_panel(
                "备赛目标实时追踪",
                f"{upcoming_goals[0].get('name') or '备赛'} {upcoming_goals[0].get('days_to_race')} 天",
                [_md("\n\n".join(goal_lines), size="normal")],
                expanded=False,
            )
        )

    # --- [Collapsible 3] Period Review & Next Focus ---
    rev_panel = _review_panel()
    if rev_panel:
        elements.append(rev_panel)

    if base_url:
        target = f"{base_url}/#/reports/{report_id}" if report_id else f"{base_url}/#/reports"
        elements.append(_button_element("查看完整周期复盘", target))

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": header,
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 14px 12px",
            "vertical_spacing": "10px",
            "elements": elements,
        },
    }


def _build_test_preview_card(data, base_url, *, image_key=None):
    """Mobile-calibrated Card 2.0 sample preview (HD PNG when image_key provided, else text layout)."""
    title = str(data.get("title") or "Chasqui · 测试卡")[:160]
    desc = str(data.get("description") or "飞书投递通道已收到测试消息。")

    if image_key:
        img_elements = [
            _img_element(image_key, title),
            _md("<font color='grey'>飞书自建应用通道与高清战报图上传已验证通过，点击图片可全屏缩放或长按保存。</font>", size="notation"),
        ]
        if base_url:
            img_elements.append(_button_element("打开 Chasqui", base_url))
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "subtitle": {"tag": "plain_text", "content": "高清战报图推送预览"},
                "template": "green",
                "text_tag_list": [_text_tag("通道正常", "green"), _text_tag("高清战报图", "blue")],
            },
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 14px 12px",
                "vertical_spacing": "10px",
                "elements": img_elements,
            },
        }

    elements = [_md(f"<font color='grey'>{desc}</font>", size="notation")]

    if data.get("sample_preview"):
        elements.extend(
            _metric_rows(
                [
                    _metric_col("单次能力", "72.4", value_size="heading-2", align="center"),
                    _metric_col("执行质量", "89.0", value_size="heading-2", align="center"),
                    _metric_col("路跑综合分", "71.8", "<font color='green'>+0.5</font>", value_size="heading-2", align="center"),
                ],
                cols=3,
                background="grey",
            )
        )
        elements.extend(
            _metric_rows(
                [
                    _metric_col("距离", "10.00 km"),
                    _metric_col("均配速", "4:52/km", "GAP 4:48"),
                    _metric_col("均心率", "151 bpm", "最高 168"),
                ],
                cols=3,
                background="default",
            )
        )
        sample_splits = [
            {"km": 1, "distance_m": 1000, "time_s": 302, "pace_s_km": 302, "avg_gap_s_km": 298, "avg_hr": 142, "avg_cadence": 176},
            {"km": 2, "distance_m": 1000, "time_s": 286, "pace_s_km": 286, "avg_gap_s_km": 284, "avg_hr": 153, "avg_cadence": 180},
            {"km": 3, "distance_m": 1000, "time_s": 295, "pace_s_km": 295, "avg_gap_s_km": 292, "avg_hr": 151, "avg_cadence": 178},
        ]
        elements.append({"tag": "hr"})
        elements.extend(_build_splits_section(sample_splits))
        chart, dur_legend = _hr_zones_chart(zones_s=[240, 1380, 620, 280, 60])
        if chart:
            panel_elems = [chart]
            if dur_legend:
                panel_elems.append(_md(f"<font color='grey'>{dur_legend}</font>", size="notation"))
            elements.append(_collapsible_panel("有氧效率与心率区间（样例）", "Z1–Z2 63%", panel_elems, expanded=False))
    if base_url:
        elements.append(_button_element("打开 Chasqui", base_url))

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "subtitle": {"tag": "plain_text", "content": "跑步战报推送预览"},
            "template": "green",
            "text_tag_list": [_text_tag("通道正常", "green"), _text_tag("样例预览", "blue")],
        },
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 14px 12px",
            "vertical_spacing": "10px",
            "elements": elements,
        },
    }


def make_card(kind, data, dashboard="", *, image_key=None):
    base_url = _clean_base_url(dashboard)

    if kind == "single_run":
        return _build_single_run_card(data, base_url, image_key=image_key)

    if kind == "periodic_report":
        return _build_periodic_report_card(data, base_url, image_key=image_key)

    if kind == "test":
        return _build_test_preview_card(data, base_url, image_key=image_key)

    elements = []
    template = "blue"
    title = str(data.get("title") or "Chasqui · 跑步训练战报")[:160]

    if kind == "status_card":
        template = "blue"
        elements.append(_md(str(data.get("markdown") or data.get("description") or "")[:6000], size="normal"))
        if base_url:
            elements.append(_button_element("打开能力总览看板", base_url))
    else:
        template = "red" if kind == "ops_alert" else "green"
        discipline_profile = data.get("discipline_profile") or "dual"
        overall = data.get("overall") or {}
        summary_cols = []
        if overall:
            if discipline_profile != "trail_only" and overall.get("road_ability_score") is not None:
                summary_cols.append(
                    _metric_col(
                        "路跑综合分",
                        f"{overall['road_ability_score']:.1f}",
                        _fmt_delta_colored(overall.get("road_delta")),
                        value_size="heading-2",
                        align="center",
                    )
                )
            if discipline_profile != "road_only" and overall.get("trail_ability_score") is not None:
                summary_cols.append(
                    _metric_col(
                        "越野综合分",
                        f"{overall['trail_ability_score']:.1f}",
                        _fmt_delta_colored(overall.get("trail_delta")),
                        value_size="heading-2",
                        align="center",
                    )
                )
        if "count" in data:
            summary_cols.append(_metric_col("已评分记录", f"{data['count']} 条", value_size="heading-2", align="center"))
        if summary_cols:
            elements.extend(_metric_rows(summary_cols, cols=min(3, len(summary_cols)), background="grey"))

        lines = []
        if data.get("baseline"):
            report = data["baseline"]
            elements.append(_md(f"**{report['headline']}**", size="heading"))
            lines.append(report["summary"])
            if report.get("recommendations"):
                lines.append("\n".join(f"- {rec}" for rec in report["recommendations"]))
        if data.get("previous"):
            prev = data["previous"]
            prev_bits = []
            if discipline_profile != "trail_only" and prev.get("road_ability_score") is not None:
                prev_bits.append(f"路跑 {prev['road_ability_score']}")
            if discipline_profile != "road_only" and prev.get("trail_ability_score") is not None:
                prev_bits.append(f"越野 {prev['trail_ability_score']}")
            if prev_bits:
                lines.append("<font color='grey'>调整前：" + " / ".join(prev_bits) + "</font>")
        if not lines and not summary_cols:
            lines.append(data.get("description", "请打开 Chasqui 查看详情。"))
        if lines:
            elements.append(_md("\n\n".join(lines)[:6500], size="normal"))
        if base_url:
            elements.append(_button_element("打开同步中心", f"{base_url}/#/sync"))

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 14px 12px",
            "vertical_spacing": "10px",
            "elements": elements,
        },
    }
