"""Feishu Interactive Card 2.0 templates (single run, periodic report, status, backfill, ops alert)."""


def _fmt_pace(sec_per_km):
    if sec_per_km is None or sec_per_km <= 0:
        return "—"
    rounded = round(sec_per_km)
    return f"{rounded // 60}:{rounded % 60:02d}/km"


def _fmt_duration(seconds):
    if seconds is None or seconds < 0:
        return "—"
    total = round(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _clean_base_url(dashboard):
    if dashboard and dashboard.startswith(("https://", "http://")):
        return dashboard.rstrip("/")
    return ""


def _button_element(label, url):
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": "primary",
        "url": url,
    }


def make_card(kind, data, dashboard=""):
    base_url = _clean_base_url(dashboard)
    elements = []
    template = "blue"
    title = str(data.get("title") or "Chasqui · 跑步训练战报")[:160]

    if kind == "single_run":
        result = data["result"]
        scores = result["single_scores"]
        overall = result["overall_scores_update"]
        review = result["ai_review"]
        metrics = data.get("metrics") or {}
        activity_id = data.get("activity_id")

        q_score = float(scores["quality_score"])
        is_trail = data.get("run_subtype") == "trail_run" or "越野" in str(result.get("run_type_label_zh", ""))
        discipline_profile = data.get("discipline_profile") or "dual"
        template = "turquoise" if is_trail else ("green" if q_score >= 85 else ("blue" if q_score >= 70 else "orange"))
        icon = "⛰️" if is_trail else "🏃"
        dist_km = data.get("distance_m", 0) / 1000.0
        elev_m = metrics.get("elevation_gain_m")
        elev_str = f" · +{round(elev_m)}m" if elev_m and elev_m >= 50 else ""
        title = f"{icon} {result['run_type_label_zh']} | {dist_km:.2f} km{elev_str}"[:160]

        road_line = f"**路跑综合分**：`{overall['road_ability_score']:.1f}` ({overall['road_delta']:+.1f})"
        trail_line = f"**越野综合分**：`{overall['trail_ability_score']:.1f}` ({overall['trail_delta']:+.1f})"
        itra_single = scores.get("itra_score")
        itra_overall = overall.get("itra_index")
        left_lines = [
            f"**单次能力分**：`{scores['ability_score']:.1f}`",
            f"**执行质量分**：`{scores['quality_score']:.1f}`",
        ]
        if is_trail and isinstance(itra_single, dict) and itra_single.get("realized_score") is not None:
            range_txt = (
                f"（{itra_single['range_low']}–{itra_single['range_high']}）"
                if itra_single.get("range_low") is not None and itra_single.get("range_high") is not None
                else "（估算）"
            )
            pot_txt = (
                f" · 潜力 ~{itra_single['potential_score']}"
                if itra_single.get("potential_score")
                else ""
            )
            left_lines.append(f"**本场 ITRA**：`{itra_single['realized_score']}`{range_txt}{pot_txt}")
        if discipline_profile == "road_only" and not is_trail:
            right_kpi = road_line
        elif discipline_profile == "trail_only" and is_trail:
            right_kpi = trail_line
        elif is_trail:
            right_kpi = f"{trail_line}\n{road_line}"
        else:
            right_kpi = f"{road_line}\n{trail_line}"
        if is_trail and isinstance(itra_overall, dict) and itra_overall.get("score") is not None:
            ov_range = (
                f"（{itra_overall['range_low']}–{itra_overall['range_high']}）"
                if itra_overall.get("range_low") is not None and itra_overall.get("range_high") is not None
                else ""
            )
            right_kpi += f"\n**综合 ITRA 预估**：`{itra_overall['score']}`{ov_range}"

        elements.append(
            {
                "tag": "column_set",
                "flex_mode": "bisect",
                "columns": [
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "elements": [
                            {
                                "tag": "markdown",
                                "content": "\n".join(left_lines),
                            }
                        ],
                    },
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "elements": [
                            {
                                "tag": "markdown",
                                "content": right_kpi,
                            }
                        ],
                    },
                ],
            }
        )

        metric_bits = [
            f"距离 **{dist_km:.2f} km**",
            f"耗时 **{_fmt_duration(data.get('duration_s'))}**",
            f"均配速 **{_fmt_pace(metrics.get('avg_pace_s_per_km'))}**",
        ]
        if metrics.get("avg_gap_s_per_km") is not None:
            metric_bits.append(f"GAP **{_fmt_pace(metrics['avg_gap_s_per_km'])}**")
        if metrics.get("avg_hr") is not None:
            hr_part = f"均心率 **{round(metrics['avg_hr'])} bpm**"
            if metrics.get("max_hr") is not None:
                hr_part += f"（最高 {round(metrics['max_hr'])}）"
            metric_bits.append(hr_part)
        if elev_m is not None and elev_m > 0:
            metric_bits.append(f"爬升 **+{round(elev_m)} m**")
        if is_trail or (elev_m is not None and elev_m >= 100):
            itra_eq = metrics.get("itra_eq_km")
            if itra_eq is None and elev_m is not None and elev_m >= 50:
                itra_eq = round(dist_km + elev_m / 100.0, 1)
            if itra_eq is not None:
                metric_bits.append(f"ITRA等强 **{float(itra_eq):.1f} km**")
            if metrics.get("climbing_vam_m_per_h") is not None:
                metric_bits.append(f"爬坡 VAM **{round(metrics['climbing_vam_m_per_h'])} m/h**")
        if metrics.get("avg_cadence") is not None:
            metric_bits.append(f"步频 **{round(metrics['avg_cadence'])} spm**")
        if metrics.get("normalized_power_w") is not None:
            pwr_str = f"功率 NP **{round(metrics['normalized_power_w'])} W**"
            if metrics.get("intensity_factor") is not None:
                pwr_str += f"（IF {metrics['intensity_factor']:.2f}）"
            metric_bits.append(pwr_str)
        if metrics.get("efficiency_factor") is not None:
            metric_bits.append(f"EF **{metrics['efficiency_factor']:.2f}**")
        if metrics.get("aerobic_decoupling_pct") is not None:
            metric_bits.append(f"解耦 **{metrics['aerobic_decoupling_pct']:.1f}%**")

        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": " · ".join(metric_bits)})

        if data.get("calibrated"):
            elements.append({"tag": "markdown", "content": "<font color='grey'>ⓘ 本条记录已自动执行传感器校准清洗</font>"})

        coach_lines = [
            f"**{review['headline']}**",
            review["summary"],
        ]
        if review.get("highlights"):
            coach_lines.append("**亮点**：" + "；".join(review["highlights"][:3]))
        if review.get("issues"):
            coach_lines.append("**待改进**：" + "；".join(review["issues"][:2]))
        if review.get("next_workout_suggestion"):
            coach_lines.append("**下次建议**：" + review["next_workout_suggestion"])
        if review.get("recovery_tip"):
            coach_lines.append("**恢复提示**：" + review["recovery_tip"])
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": "\n".join(coach_lines)[:6000]})

        if base_url:
            target = f"{base_url}/#/activities/{activity_id}" if activity_id else base_url
            elements.append(_button_element("查看 FIT 秒级详情", target))

    elif kind == "periodic_report":
        stats = data.get("stats") or {}
        discipline_profile = stats.get("discipline_profile") or "dual"
        template = (
            "indigo"
            if data.get("report_type") == "monthly"
            else ("turquoise" if discipline_profile == "trail_only" else "blue")
        )
        report = data.get("report") or {}
        report_id = data.get("report_id")

        seiler = stats.get("seiler_80_20")
        hr_cov = stats.get("hr_coverage_ratio")
        kpi_left = (
            f"**有效次数**：{stats.get('run_count', 0)} 次\n"
            f"**累计跑量**：{stats.get('total_distance_km', 0):.1f} km\n"
            f"**累计爬升**：+{round(stats.get('total_elevation_gain_m', 0))} m"
        )
        end_ab = stats.get("ability_end") or {}
        r_delta = stats.get("road_delta")
        t_delta = stats.get("trail_delta")
        kpi_right_lines = []
        if discipline_profile != "trail_only" and end_ab.get("road_ability_score") is not None:
            kpi_right_lines.append(
                f"**路跑综合分**：`{end_ab['road_ability_score']:.1f}`"
                + (f" ({r_delta:+.1f})" if r_delta is not None else "")
            )
        if discipline_profile != "road_only" and end_ab.get("trail_ability_score") is not None:
            kpi_right_lines.append(
                f"**越野综合分**：`{end_ab['trail_ability_score']:.1f}`"
                + (f" ({t_delta:+.1f})" if t_delta is not None else "")
            )
        if seiler:
            cov_s = f"（覆盖 {hr_cov * 100:.0f}%）" if hr_cov is not None else ""
            kpi_right_lines.append(
                f"**80/20**：Z1–Z2 {seiler['low_pct']:.0f}% / Z4–Z5 {seiler['high_pct']:.0f}% {cov_s}"
            )
        elements.append(
            {
                "tag": "column_set",
                "flex_mode": "bisect",
                "columns": [
                    {"tag": "column", "width": "weighted", "weight": 1, "elements": [{"tag": "markdown", "content": kpi_left}]},
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "elements": [{"tag": "markdown", "content": "\n".join(kpi_right_lines) or "周期统计已归档"}],
                    },
                ],
            }
        )

        body_lines = [report.get("summary", "")]
        if report.get("highlights"):
            body_lines.append("**亮点**：" + "；".join(report["highlights"][:3]))
        if report.get("fatigue_and_risk"):
            body_lines.append("**负荷与风险**：" + report["fatigue_and_risk"])
        if report.get("next_period_focus"):
            body_lines.append("**下周期重点**：" + "；".join(report["next_period_focus"][:3]))
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": "\n".join(line for line in body_lines if line)[:6000]})

        if base_url:
            target = f"{base_url}/#/reports/{report_id}" if report_id else f"{base_url}/#/reports"
            elements.append(_button_element("查看完整周期复盘", target))

    elif kind == "status_card":
        template = "blue"
        elements.append({"tag": "markdown", "content": str(data.get("markdown") or data.get("description") or "")[:6000]})
        if base_url:
            elements.append(_button_element("打开能力总览看板", base_url))

    else:
        template = "red" if kind == "ops_alert" else "green"
        lines = []
        discipline_profile = data.get("discipline_profile") or "dual"
        overall = data.get("overall") or {}
        if overall:
            score_bits = []
            if discipline_profile != "trail_only":
                score_bits.append(
                    f"**路跑综合分** `{overall['road_ability_score']:.1f}` ({overall['road_delta']:+.1f})"
                )
            if discipline_profile != "road_only":
                score_bits.append(
                    f"**越野综合分** `{overall['trail_ability_score']:.1f}` ({overall['trail_delta']:+.1f})"
                )
            if score_bits:
                lines.append(" · ".join(score_bits))
        if "count" in data:
            lines.append(f"已评分 **{data['count']}** 条跑步记录")
        if data.get("baseline"):
            report = data["baseline"]
            lines += [f"**{report['headline']}**", report["summary"], *report.get("recommendations", [])]
        if data.get("previous"):
            prev = data["previous"]
            prev_bits = []
            if discipline_profile != "trail_only":
                prev_bits.append(f"路跑 {prev['road_ability_score']}")
            if discipline_profile != "road_only":
                prev_bits.append(f"越野 {prev['trail_ability_score']}")
            if prev_bits:
                lines.append("旧版对比：" + " / ".join(prev_bits))
        if not lines:
            lines.append(data.get("description", "请打开本地同步中心查看。"))
        elements.append({"tag": "markdown", "content": "\n".join(lines)[:6500]})
        if base_url:
            elements.append(_button_element("打开同步中心", f"{base_url}/#/sync"))

    return {
        "schema": "2.0",
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "body": {"elements": elements},
    }
