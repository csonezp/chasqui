import gzip
import json
import math
import time
from datetime import date, timedelta
from uuid import uuid4

from pydantic import ValidationError

from chasqui.ai.call_log import call_context
from chasqui.ai.local_algo import DEFAULT_PHYSIOLOGY_VARIANT, PRESETS, score_local
from chasqui.ai.physiology import DEFAULT_ITRA_SCORE_MODEL, fit_critical_speed
from chasqui.ai.providers import BASE_PROMPT
from chasqui.ai.schemas import (
    BaselineReportOutput,
    ReviewOnlyOutput,
    SingleEvaluationOutput,
    WindowBatchEvaluationOutput,
    WindowBatchReviewOnlyOutput,
    scores_for_prompt,
)
from chasqui.config import PublicError, atomic_write, dump, effective_scoring_mode, now
from chasqui.db.repositories import enqueue_card
from chasqui.fit.calibration import CALIBRATION_VERSION, calibrate
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.fit.split_cache import refresh_legacy_splits
from chasqui.garmin.dedup import digest

ORDER = "start_time_local,start_time_utc,activity_id"
SERIAL_REPLAY_MODES = {"full_replay", "range_replay"}


class NeedsAI(PublicError):
    pass


def load_history(rows):
    acute = chronic = daily = 0
    previous = None
    result = {}
    for row in rows:
        day = date.fromisoformat(row["start_time_local"][:10])
        if previous and previous != day:
            gap = (day - previous).days
            acute = (acute * math.exp(-1 / 7) + daily * (-math.expm1(-1 / 7))) * math.exp(-(gap - 1) / 7)
            chronic = (chronic * math.exp(-1 / 42) + daily * (-math.expm1(-1 / 42))) * math.exp(-(gap - 1) / 42)
            daily = 0
        load = row["training_load"]
        daily += load or 0
        atl = acute * math.exp(-1 / 7) + daily * (-math.expm1(-1 / 7))
        ctl = chronic * math.exp(-1 / 42) + daily * (-math.expm1(-1 / 42))
        result[row["activity_id"]] = {
            "atl_snapshot": atl if load is not None else None,
            "ctl_snapshot": ctl if load is not None else None,
            "tsb_snapshot": ctl - atl if load is not None else None,
            "load_missing": load is None,
        }
        previous = day
    return result


def persist_loads(store):
    rows = store.rows(f"""SELECT a.activity_id,a.start_time_local,m.calibration_version,
        json_extract(m.metrics_json,'$.training_load') training_load FROM activities a
        JOIN activity_metrics m USING(activity_id) WHERE m.is_current=1 AND a.status NOT IN
        ('ignored_short','conflict','error') ORDER BY {ORDER}""")
    loads = load_history(rows)
    for start in range(0, len(rows), 100):
        with store.write() as conn:
            for row in rows[start : start + 100]:
                item = loads[row["activity_id"]]
                conn.execute(
                    """UPDATE activity_metrics SET metrics_json=json_set(metrics_json,
                    '$.atl_snapshot',?,'$.ctl_snapshot',?,'$.tsb_snapshot',?) WHERE activity_id=? AND calibration_version=?""",
                    (
                        item["atl_snapshot"],
                        item["ctl_snapshot"],
                        item["tsb_snapshot"],
                        row["activity_id"],
                        row["calibration_version"],
                    ),
                )


def _fmt_pace_str(sec_per_km):
    if sec_per_km is None or sec_per_km <= 0:
        return None
    rounded = round(sec_per_km)
    return f"{rounded // 60}:{rounded % 60:02d}/km"


def _pace_from_speed(speed_m_s):
    if type(speed_m_s) not in (int, float) or not math.isfinite(speed_m_s) or speed_m_s <= 0:
        return None
    return _fmt_pace_str(1000 / speed_m_s)


def _metrics_with_paces(metrics):
    result = dict(metrics)
    if steps := metrics.get("workout_steps"):
        result["workout_steps"] = []
        for raw in steps:
            step = dict(raw)
            for speed_key, pace_key in (
                ("custom_target_speed_high", "target_pace_fast_fmt"),
                ("custom_target_speed_low", "target_pace_slow_fmt"),
            ):
                speed = raw.get(speed_key)
                if isinstance(speed, dict) and speed.get("unit") == "m/s":
                    step[pace_key] = _pace_from_speed(speed.get("value"))
            result["workout_steps"].append(step)
    if blocks := metrics.get("workout_blocks"):
        result["workout_blocks"] = [
            {**block, "avg_pace_fmt": _pace_from_speed(block.get("avg_speed_m_s"))} for block in blocks
        ]
    if speeds := metrics.get("mmp_gap_speed_m_s"):
        result["mmp_gap_pace_fmt"] = {duration: _pace_from_speed(speed) for duration, speed in speeds.items()}
    return result


def _fmt_dur_str(seconds):
    if seconds is None or seconds < 0:
        return None
    total = round(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _build_precomputed_facts(item, metrics, prior_same_type):
    dist_km = round((item["calibrated_distance_m"] or 0.0) / 1000.0, 2)
    avg_pace = metrics.get("avg_pace_s_per_km")
    if avg_pace is None and dist_km > 0 and item["moving_duration_s"]:
        avg_pace = item["moving_duration_s"] / dist_km
    avg_gap = metrics.get("avg_gap_s_per_km")
    zones = metrics.get("hr_zones_s")
    hr_zones_pct = None
    if isinstance(zones, list) and len(zones) == 5 and sum(zones) > 0:
        total_z = sum(zones)
        hr_zones_pct = [round(z * 100.0 / total_z, 1) for z in zones]

    recent5 = prior_same_type[-5:]
    vs_recent = None
    if recent5:
        paces = [e["avg_pace_s_per_km"] for e in recent5 if e.get("avg_pace_s_per_km")]
        hrs = [e["avg_hr"] for e in recent5 if e.get("avg_hr")]
        efs = [e["efficiency_factor"] for e in recent5 if e.get("efficiency_factor")]
        dists = [(e["calibrated_distance_m"] or 0.0) / 1000.0 for e in recent5]
        mean_pace = sum(paces) / len(paces) if paces else None
        mean_hr = sum(hrs) / len(hrs) if hrs else None
        mean_ef = sum(efs) / len(efs) if efs else None
        cur_hr = metrics.get("avg_hr")
        cur_ef = metrics.get("efficiency_factor")
        vs_recent = {
            "sample_count": len(recent5),
            "avg_distance_recent_km": round(sum(dists) / len(dists), 2),
            "avg_pace_recent_fmt": _fmt_pace_str(mean_pace),
            "pace_diff_s_per_km": round(avg_pace - mean_pace, 1) if avg_pace and mean_pace else None,
            "avg_hr_recent": round(mean_hr, 1) if mean_hr else None,
            "hr_diff_bpm": round(cur_hr - mean_hr, 1) if cur_hr and mean_hr else None,
            "avg_ef_recent": round(mean_ef, 2) if mean_ef else None,
            "ef_diff_pct": round(((cur_ef - mean_ef) / mean_ef) * 100.0, 1)
            if cur_ef and mean_ef and mean_ef > 0
            else None,
        }

    return {
        "date": item["start_time_local"][:10],
        "distance_km": dist_km,
        "moving_duration_fmt": _fmt_dur_str(item["moving_duration_s"]),
        "avg_pace_fmt": _fmt_pace_str(avg_pace),
        "avg_gap_fmt": _fmt_pace_str(avg_gap),
        "elevation_gain_m": round(item["elevation_gain_m"] or 0.0, 1),
        "itra_eq_km": round(dist_km + (item["elevation_gain_m"] or 0.0) / 100.0, 1),
        "climbing_vam_m_per_h": round(metrics["climbing_vam_m_per_h"], 0)
        if metrics.get("climbing_vam_m_per_h")
        else None,
        "descending_vam_m_per_h": round(metrics["descending_vam_m_per_h"], 0)
        if metrics.get("descending_vam_m_per_h")
        else None,
        "hr_zones_pct": hr_zones_pct,
        "missing_sensor_fields": sorted((metrics.get("missing_fields") or {}).keys()),
        "vs_recent_5_same_type": vs_recent,
    }


def _baseline_brief(base_out: dict, preset: str, locked: bool) -> dict:
    return {
        "preset": preset,
        "locked_scores": locked,
        "run_type_inferred": base_out["run_type_inferred"],
        "run_type_label_zh": base_out["run_type_label_zh"],
        "single_scores": base_out["single_scores"],
        "overall_scores_update": base_out["overall_scores_update"],
    }


def guard(
    output,
    previous,
    trail_count,
    algo_baseline=None,
    collaboration_mode="algo_anchored",
    road_weights=None,
    trail_weights=None,
    road_count=None,
):
    result = output.model_dump(by_alias=True) if hasattr(output, "model_dump") else output
    overall, scores = result["overall_scores_update"], result["single_scores"]
    for key in ("road_ability_score", "trail_ability_score", "road_delta", "trail_delta"):
        overall[key] = round(overall[key], 1)
    for group in (overall["road_five_dimensions"], overall["trail_breakdown"], scores["quality_breakdown"]):
        for key in group:
            group[key] = round(group[key], 1)
    for key in ("ability_score", "ability_score_road_equiv", "quality_score"):
        scores[key] = round(scores[key], 1)
    critical = result["run_type_inferred"] in {"race", "test", "time_trial", "trail_race", "long_trail"}
    lower, upper = (-2, 3) if critical else (-1.5, 1.5)
    for axis in ("road", "trail"):
        total, delta = axis + "_ability_score", axis + "_delta"
        diff = round(overall[total] - previous[total], 1) if previous else 0
        if abs(diff - overall[delta]) > 0.051 or not lower <= diff <= upper:
            raise ValueError(f"{axis}_delta 与前一快照或变化幅度不符")
    dims = overall["road_five_dimensions"]
    rw = road_weights or PRESETS["balanced_v1"]["road_weights"]
    weighted_road = sum(rw[k] * dims[k] for k in rw)
    if abs(weighted_road - overall["road_ability_score"]) > 2.5:
        raise ValueError("路跑五维加权分与 road_ability_score 偏差过大")
    t_dims = overall["trail_breakdown"]
    tw = trail_weights or PRESETS["balanced_v1"]["trail_weights"]
    if all(k in t_dims for k in tw):
        weighted_trail = sum(tw[k] * t_dims[k] for k in tw)
        if abs(weighted_trail - overall["trail_ability_score"]) > 2.5:
            raise ValueError("越野五维加权分与 trail_ability_score 偏差过大")
    if (
        result["run_type_inferred"] in {"recovery", "recovery_run", "easy", "easy_run"}
        and scores["quality_score"] >= 75
        and (overall["road_delta"] < 0 or overall["trail_delta"] < 0)
    ):
        raise ValueError("优质恢复跑不得因慢配速降低长期能力总分")
    if trail_count < 2:
        overall["trail_confidence"] = "low"
    if road_count is not None and road_count < 2:
        overall["road_confidence"] = "low"
    # Anchor ITRA PI strictly to deterministic physiology in anchored/review modes, then validate bounds
    if algo_baseline and collaboration_mode in {"algo_anchored", "algo_score_ai_review"}:
        base_s = algo_baseline["single_scores"]
        base_o = algo_baseline["overall_scores_update"]
        # Always inject deterministic ITRA PI objects so LLMs never hallucinate or drift ITRA indices
        scores["itra_score"] = base_s.get("itra_score")
        overall["itra_index"] = base_o.get("itra_index")
    itra_s = scores.get("itra_score")
    if isinstance(itra_s, dict):
        if not (0 <= int(itra_s["realized_score"]) <= 1000):
            raise ValueError("单场 ITRA 表现分超出 0-1000 合法范围")
        if (
            itra_s.get("range_low") is not None
            and itra_s.get("range_high") is not None
            and not (0 <= int(itra_s["range_low"]) <= int(itra_s["realized_score"]) <= int(itra_s["range_high"]) <= 1000)
        ):
            raise ValueError("单场 ITRA 表现分盲估区间不合法")
    itra_o = overall.get("itra_index")
    if isinstance(itra_o, dict) and not (
        0 <= int(itra_o["range_low"]) <= int(itra_o["score"]) <= int(itra_o["range_high"]) <= 1000
    ):
        raise ValueError("综合 ITRA 表现分区间不合法")
    if algo_baseline and collaboration_mode == "algo_anchored":
        base_s = algo_baseline["single_scores"]
        base_o = algo_baseline["overall_scores_update"]
        if abs(scores["ability_score"] - base_s["ability_score"]) > 8.0:
            raise ValueError("单次能力分偏离本地算法基线超过 ±8.0 分")
        if abs(scores["quality_score"] - base_s["quality_score"]) > 12.0:
            raise ValueError("单次执行质量分偏离本地算法基线超过 ±12.0 分")
        if previous is None:
            if abs(overall["road_ability_score"] - base_o["road_ability_score"]) > 8.0:
                raise ValueError("冷启动路跑总分偏离本地算法基线超过 ±8.0 分")
            if abs(overall["trail_ability_score"] - base_o["trail_ability_score"]) > 8.0:
                raise ValueError("冷启动越野总分偏离本地算法基线超过 ±8.0 分")
        else:
            if abs(overall["road_delta"] - base_o["road_delta"]) > 2.0:
                raise ValueError("路跑单次变化幅度偏离本地算法基线超过 ±2.0 分")
            if abs(overall["trail_delta"] - base_o["trail_delta"]) > 2.0:
                raise ValueError("越野单次变化幅度偏离本地算法基线超过 ±2.0 分")
    return result


class Engine:
    def __init__(self, store, executor):
        self.store, self.executor = store, executor

    def _load_history_rows(self):
        rows = self.store.rows(f"""SELECT a.*,
            json_extract(m.metrics_json,'$.training_load') training_load,
            json_extract(m.metrics_json,'$.avg_pace_s_per_km') avg_pace_s_per_km,
            json_extract(m.metrics_json,'$.avg_hr') avg_hr,
            json_extract(m.metrics_json,'$.hr_reserve_pct') hr_reserve_pct,
            json_extract(m.metrics_json,'$.efficiency_factor') efficiency_factor,
            json_extract(m.metrics_json,'$.aerobic_decoupling_pct') aerobic_decoupling_pct,
            json_extract(m.metrics_json,'$.best_mmp_vdot') best_mmp_vdot,
            json_extract(m.metrics_json,'$.mmp_gap_speed_m_s') mmp_gap_speed_m_s,
            e.output_json previous_output FROM activities a JOIN activity_metrics m USING(activity_id)
            LEFT JOIN activity_evaluations e ON e.activity_id=a.activity_id AND e.is_current=1
            WHERE m.is_current=1 AND a.status NOT IN ('ignored_short','conflict','error') ORDER BY {ORDER}""")
        frozen = []
        for row in rows:
            item = {
                key: row[key]
                for key in (
                    "activity_id",
                    "start_time_local",
                    "start_time_utc",
                    "run_subtype",
                    "title",
                    "calibrated_distance_m",
                    "moving_duration_s",
                    "elapsed_duration_s",
                    "elevation_gain_m",
                    "elevation_loss_m",
                    "calibration_version",
                    "raw_fit_path",
                    "summary_json",
                    "training_load",
                    "avg_pace_s_per_km",
                    "avg_hr",
                    "hr_reserve_pct",
                    "efficiency_factor",
                    "aerobic_decoupling_pct",
                    "best_mmp_vdot",
                )
            }
            item["mmp_gap_speed_m_s"] = (
                json.loads(row["mmp_gap_speed_m_s"])
                if isinstance(row["mmp_gap_speed_m_s"], str)
                else row["mmp_gap_speed_m_s"]
            )
            item["previous_output"] = json.loads(row["previous_output"]) if row["previous_output"] else None
            frozen.append(item)
        return frozen

    def _build_config(
        self,
        ai,
        profile,
        params,
        *,
        force_local=False,
        async_ai_target=None,
        override_provider=None,
        override_collab_mode=None,
    ):
        eff_mode = override_collab_mode or effective_scoring_mode(ai)
        local_model = (ai["providers"].get("local_algo") or {}).get("model") or "balanced_v1"
        itra_score_model = ai.get("itra_score_model") or DEFAULT_ITRA_SCORE_MODEL
        itra_version = {"legacy": "itra_v1", "wr_v2": "itra_v2"}.get(itra_score_model, itra_score_model)
        if force_local or eff_mode == "local_only":
            provider = "local_algo"
            provider_config = ai["providers"]["local_algo"]
            collab_mode = "local_algo"
        else:
            provider = override_provider or ai["active"]
            provider_config = ai["providers"][provider]
            collab_mode = eff_mode
        config = {
            "provider": provider,
            "provider_config": provider_config,
            "collaboration_mode": collab_mode,
            "local_algo_model": local_model,
            "itra_score_model": itra_score_model,
            "profile": profile,
            "coach": ai["coach"],
            "prompt": ai["prompt"],
            "recalibrate": params.get("recalibrate_fit", False),
            "prompt_hash": digest(
                [BASE_PROMPT, ai["prompt"], ai["coach"], collab_mode, local_model, DEFAULT_PHYSIOLOGY_VARIANT, itra_version]
            ),
            "version": CALIBRATION_VERSION,
            "window_size": params.get("window_size", 5),
        }
        if async_ai_target:
            config["async_ai_target"] = async_ai_target
        return config

    def freeze(self, ctx, mode, ids, params):
        old = self.store.one("SELECT scoring_run_id FROM background_tasks WHERE task_id=?", (ctx.task_id,))
        if old["scoring_run_id"]:
            return old["scoring_run_id"]
        frozen = self._load_history_rows()
        wanted = set(ids or [])
        ai, profile = self.store.settings("ai"), self.store.settings("profile")
        eff_mode = effective_scoring_mode(ai)
        will_async_ai = mode not in SERIAL_REPLAY_MODES and eff_mode in {"algo_anchored", "algo_score_ai_review"}
        async_ai_target = (
            {"provider": ai["active"], "collaboration_mode": eff_mode} if will_async_ai else None
        )
        config = self._build_config(
            ai,
            profile,
            params,
            force_local=(eff_mode == "local_only" or will_async_ai),
            async_ai_target=async_ai_target,
        )
        if frozen and frozen[-1]["previous_output"]:
            config["previous_latest"] = frozen[-1]["previous_output"]["overall_scores_update"]
        selected = [row["activity_id"] for row in frozen if ids is None or row["activity_id"] in wanted]
        run_id = uuid4().hex
        with self.store.write() as conn:
            conn.execute(
                """INSERT INTO scoring_runs(scoring_run_id,run_mode,granularity,frozen_activity_ids_json,
                frozen_config_json,frozen_inputs_json,status,started_at) VALUES(?,?,?,?,?,?,'running',?)""",
                (
                    run_id,
                    mode,
                    params.get("granularity", "per_item"),
                    dump(selected),
                    dump(config),
                    dump(frozen),
                    now(),
                ),
            )
            conn.execute(
                "UPDATE background_tasks SET scoring_run_id=?,total_items=?,processed_items=0 WHERE task_id=?",
                (run_id, len(selected), ctx.task_id),
            )
        return run_id

    def metrics(self, run_id, item, config):
        identity = item["activity_id"]
        if config["recalibrate"]:
            stage = self.store.one(
                "SELECT * FROM scoring_calibrations WHERE scoring_run_id=? AND activity_id=?",
                (run_id, identity),
            )
            if not stage:
                parsed = read_fit(self.store.files.root / item["raw_fit_path"])
                result = calibrate(parsed, json.loads(item["summary_json"]), config["profile"])
                revision = (
                    CALIBRATION_VERSION
                    + ":"
                    + digest([item["calibration_version"], config["profile"], run_id])[:20]
                )
                rev_slug = revision.split(":")[1]
                series = f"parsed_series/{identity}-{rev_slug}.json"
                full_series = f"parsed_series/{identity}-{rev_slug}.full.json.gz"
                atomic_write(self.store.files.root / series, dump(result.pop("series")).encode())
                atomic_write(
                    self.store.files.root / full_series,
                    gzip.compress(dump(result.pop("full_series")).encode(), compresslevel=5),
                )
                metrics = result.pop("metrics")
                result.update(
                    series=series,
                    full_series=full_series,
                    gain=metrics["elevation_gain_m"],
                    loss=metrics["elevation_loss_m"],
                )
                with self.store.write() as conn:
                    conn.execute(
                        "INSERT INTO activity_metrics VALUES(?,?,?,0)", (identity, revision, dump(metrics))
                    )
                    conn.execute(
                        "INSERT INTO scoring_calibrations VALUES(?,?,?,?)",
                        (run_id, identity, revision, dump(result)),
                    )
                return metrics
            version = stage["revision"]
        else:
            version = item["calibration_version"]
        metrics = json.loads(
            self.store.one(
                "SELECT metrics_json FROM activity_metrics WHERE activity_id=? AND calibration_version=?",
                (identity, version),
            )["metrics_json"]
        )
        if not refresh_legacy_splits(self.store, identity, version, metrics):
            # Unrecoverable old samples can understate pace; don't use them as coaching evidence.
            metrics["splits"] = []
        if "workout_steps" not in metrics:
            # Older metric revisions predate workout-step storage. Keep their original calibration.
            try:
                parsed = read_fit(self.store.files.root / item["raw_fit_path"])
            except (NotRunning, PublicError, OSError):
                metrics["workout_steps"] = None
            else:
                metrics["workout_steps"] = parsed["workout_steps"]
                if not metrics.get("workout_name"):
                    metrics["workout_name"] = parsed["session_meta"].get("workout_name")
        return metrics

    def ask(self, config, payload, schema, validate, ctx, *, mode, run_id, activity_ids, direct_local=False):
        hint = ""
        provider = config["provider_config"]
        if config["provider"] == "local_algo":
            provider = {**provider, "itra_score_model": config.get("itra_score_model") or DEFAULT_ITRA_SCORE_MODEL}
        for attempt in range(provider["retries"] + 1):
            ctx.check()
            started = time.monotonic()
            context = call_context(mode, task_id=ctx.task_id, scoring_run_id=run_id,
                                   activity_ids=activity_ids, attempt=attempt + 1)
            prompt_json = dump(
                {
                    "coach": config["coach"],
                    "instructions": config["prompt"],
                    "data": payload,
                    "correction": hint,
                }
            )
            try:
                if direct_local and config["provider"] == "local_algo":
                    result = score_local(prompt_json, provider, schema)
                else:
                    result = self.executor.call(
                        config["provider"],
                        provider,
                        prompt_json,
                        schema,
                        context=context,
                    )
                checked = validate(result)
                self.store.files.ai_audit(config["provider"], "valid", time.monotonic() - started, attempt + 1,
                                          context=context)
                return checked
            except (ValueError, ValidationError) as exc:
                hint = (
                    "检查 JSON 字段：" + ", ".join(".".join(map(str, err["loc"])) for err in exc.errors()[:8])
                    if isinstance(exc, ValidationError)
                    else f"请修正评分护栏校验错误：{exc}"
                )
                self.store.files.ai_audit(config["provider"], "invalid_output", time.monotonic() - started,
                                          attempt + 1, context=context, detail=hint)
            except Exception as exc:
                self.store.files.ai_audit(
                    config["provider"], "provider_error", time.monotonic() - started, attempt + 1,
                    context=context, detail=type(exc).__name__,
                )
                hint = "请按指定 Schema 返回完整 JSON"
            if attempt < provider["retries"]:
                ctx.sleep(provider["cooldown_s"])
        raise NeedsAI("评分未通过：请检查 Provider 配置、配额或返回格式；本轮已保留断点")

    def pre_run_suggestion(self, previous_activity, started_at):
        # Only a review with locked scores may see optional advice from a published version.
        row = self.store.one(
            """SELECT e.activity_id, e.created_at AS generated_at, r.published_at,
            json_extract(e.output_json,'$.ai_review.next_workout_suggestion') AS next_workout_suggestion
            FROM activity_evaluations e JOIN scoring_runs r USING(scoring_run_id)
            WHERE e.activity_id=? AND r.status='published' AND r.published_at < ?
            AND e.created_at < ? ORDER BY r.published_at DESC, e.rowid DESC LIMIT 1""",
            (previous_activity["activity_id"], started_at, started_at),
        )
        if row and row["next_workout_suggestion"]:
            return {**row, "activity_started_at": previous_activity["start_time_utc"],
                    "reference_weight": "very_low", "scoring_weight": 0, "user_confirmed": False}
        return None

    def _prepare_chunk_inputs(self, run_id, chunk, history, positions, loads, config, review_only):
        inputs = []
        for identity in chunk:
            pos = positions[identity]
            item = history[pos]
            metrics = self.metrics(run_id, item, config)
            if config["recalibrate"]:
                item["training_load"] = metrics["training_load"]
                item["hr_reserve_pct"] = metrics.get("hr_reserve_pct")
                item["best_mmp_vdot"] = metrics.get("best_mmp_vdot")
                item["mmp_gap_speed_m_s"] = metrics.get("mmp_gap_speed_m_s")
                if metrics.get("elevation_gain_m") is not None:
                    item["elevation_gain_m"] = metrics["elevation_gain_m"]
                if metrics.get("elevation_loss_m") is not None:
                    item["elevation_loss_m"] = metrics["elevation_loss_m"]
                loads = load_history(history)
            day = date.fromisoformat(item["start_time_local"][:10])
            prior = history[:pos]
            previous = next(
                (
                    entry["previous_output"]["overall_scores_update"]
                    for entry in reversed(prior)
                    if entry["previous_output"]
                ),
                None,
            )
            prev_day = date.fromisoformat(prior[-1]["start_time_local"][:10]) if prior else None
            days_since_last = max(0, (day - prev_day).days) if prev_day else 0
            since = (day - timedelta(days=89)).isoformat()
            window_90d = [entry for entry in history[: pos + 1] if entry["start_time_local"][:10] >= since]
            count = sum(entry["run_subtype"] == "trail_run" for entry in window_90d)
            road_count_90d = sum(entry["run_subtype"] != "trail_run" for entry in window_90d)
            road_runs_prior = sum(entry["run_subtype"] != "trail_run" for entry in prior)
            trail_runs_prior = sum(entry["run_subtype"] == "trail_run" for entry in prior)
            mmp_90d_vals = [
                float(entry["best_mmp_vdot"])
                for entry in window_90d
                if entry["run_subtype"] != "trail_run" and entry.get("best_mmp_vdot")
            ]
            rolling_90d_mmp: dict[str, float] = {}
            for entry in window_90d:
                if entry["run_subtype"] == "trail_run":
                    continue
                raw_mmp = entry.get("mmp_gap_speed_m_s")
                if isinstance(raw_mmp, str):
                    try:
                        raw_mmp = json.loads(raw_mmp)
                    except ValueError:
                        raw_mmp = None
                if isinstance(raw_mmp, dict):
                    for dur_k, spd_v in raw_mmp.items():
                        if spd_v is None:
                            continue
                        fval = float(spd_v)
                        if dur_k not in rolling_90d_mmp or fval > rolling_90d_mmp[dur_k]:
                            rolling_90d_mmp[dur_k] = fval
            cs_fit_90d = fit_critical_speed(rolling_90d_mmp) if rolling_90d_mmp else None
            since_6w = (day - timedelta(days=41)).isoformat()
            window_6w = [
                entry for entry in history[: pos + 1] if entry["start_time_local"][:10] >= since_6w
            ]
            active_weeks = {
                date.fromisoformat(entry["start_time_local"][:10]).isocalendar()[:2]
                for entry in window_6w
            }
            # Foster 14-day training monotony (mean daily load / SD daily load)
            since_14d = (day - timedelta(days=13)).isoformat()
            daily_loads_14d = {}
            for entry in window_6w:
                ed = entry["start_time_local"][:10]
                if ed >= since_14d and entry.get("training_load") is not None:
                    daily_loads_14d[ed] = daily_loads_14d.get(ed, 0.0) + float(entry["training_load"])
            monotony_14d = None
            if len(daily_loads_14d) >= 3:
                vals_14 = [
                    daily_loads_14d.get((day - timedelta(days=off)).isoformat(), 0.0) for off in range(14)
                ]
                mean_14 = sum(vals_14) / 14.0
                sd_14 = math.sqrt(sum((v - mean_14) ** 2 for v in vals_14) / 14.0)
                if sd_14 > 1e-3:
                    monotony_14d = round(mean_14 / sd_14, 2)
            atl_v = loads[identity].get("atl_snapshot")
            ctl_v = loads[identity].get("ctl_snapshot")
            recent_history_summary = {
                "runs_6w": len(window_6w),
                "prior_run_count": len(prior),
                "road_runs_prior": road_runs_prior,
                "trail_runs_prior": trail_runs_prior,
                "days_since_last_run": days_since_last,
                "weekly_km_6w": round(
                    sum(entry["calibrated_distance_m"] for entry in window_6w) / 6000.0, 1
                ),
                "longest_run_km_6w": round(
                    max((entry["calibrated_distance_m"] for entry in window_6w), default=0.0) / 1000.0, 1
                ),
                "weekly_climb_6w": round(
                    sum((entry.get("elevation_gain_m") or 0) for entry in window_6w) / 6.0, 1
                ),
                "longest_itra_eq_km_6w": round(
                    max(
                        (
                            (entry["calibrated_distance_m"] or 0.0) / 1000.0
                            + (entry.get("elevation_gain_m") or 0.0) / 100.0
                            for entry in window_6w
                        ),
                        default=0.0,
                    ),
                    1,
                ),
                "active_weeks_ratio_6w": round(min(1.0, len(active_weeks) / 6.0), 2),
                "rolling_90d_best_mmp_vdot": round(max(mmp_90d_vals), 2) if mmp_90d_vals else None,
                "rolling_90d_mmp_gap_speed_m_s": rolling_90d_mmp or None,
                "cs_vdot_90d": cs_fit_90d["cs_vdot"] if cs_fit_90d else None,
                "cs_m_s_90d": cs_fit_90d["cs_m_s"] if cs_fit_90d else None,
                "d_prime_m_90d": cs_fit_90d["d_prime_m"] if cs_fit_90d else None,
                "training_monotony_14d": monotony_14d,
                "acwr": round(atl_v / ctl_v, 2)
                if atl_v is not None and ctl_v is not None and ctl_v >= 5
                else None,
            }

            since_36m = (day - timedelta(days=1095)).isoformat()
            trail_history_36m = []
            for entry in history[: pos + 1]:
                if entry["run_subtype"] != "trail_run":
                    continue
                ed_iso = entry["start_time_local"][:10]
                if ed_iso < since_36m:
                    continue
                dist_m_e = float(entry["calibrated_distance_m"] or 0.0)
                elev_m_e = float(entry.get("elevation_gain_m") or 0.0)
                if dist_m_e < 5000.0 or (dist_m_e / 1000.0 + elev_m_e / 100.0) < 15.0:
                    continue
                prev_e = entry.get("previous_output") or {}
                trail_history_36m.append(
                    {
                        "date": ed_iso,
                        "distance_m": dist_m_e,
                        "elevation_gain_m": elev_m_e,
                        "elevation_loss_m": entry.get("elevation_loss_m"),
                        "moving_duration_s": float(entry["moving_duration_s"] or 0.0),
                        "elapsed_duration_s": entry.get("elapsed_duration_s"),
                        "hr_reserve_pct": entry.get("hr_reserve_pct"),
                        "run_type": prev_e.get("run_type_inferred"),
                        "is_race": prev_e.get("run_type_inferred") == "trail_race",
                    }
                )
            recent_history_summary["trail_history_36m"] = trail_history_36m

            def excerpt(entry):
                prev_out = entry["previous_output"]
                dist_m = entry["calibrated_distance_m"] or 0.0
                pace_s = entry.get("avg_pace_s_per_km")
                if pace_s is None and dist_m > 0 and entry["moving_duration_s"]:
                    pace_s = entry["moving_duration_s"] * 1000.0 / dist_m
                return {
                    "activity_id": entry["activity_id"],
                    "date": entry["start_time_local"][:10],
                    "title": entry["title"],
                    "run_subtype": entry["run_subtype"],
                    "distance_km": round(dist_m / 1000.0, 2),
                    "calibrated_distance_m": entry["calibrated_distance_m"],
                    "moving_duration_s": entry["moving_duration_s"],
                    "pace_fmt": _fmt_pace_str(pace_s),
                    "avg_hr": round(entry["avg_hr"], 1) if entry.get("avg_hr") else None,
                    "ef": round(entry["efficiency_factor"], 2) if entry.get("efficiency_factor") else None,
                    "decoupling_pct": round(entry["aerobic_decoupling_pct"], 1)
                    if entry.get("aerobic_decoupling_pct") is not None
                    else None,
                    "run_type_label_zh": (prev_out or {}).get("run_type_label_zh"),
                    "single_scores": prev_out["single_scores"] if prev_out else None,
                }

            prior_same_type = [entry for entry in prior if entry["run_subtype"] == item["run_subtype"]]

            packet = {
                "activity_id": identity,
                "title": item["title"],
                "start_time_utc": item["start_time_utc"],
                "start_time_local": item["start_time_local"],
                "subtype": item["run_subtype"],
                "distance_m": item["calibrated_distance_m"],
                "duration_s": item["moving_duration_s"],
                "elapsed_duration_s": item.get("elapsed_duration_s"),
                "precomputed_facts": _build_precomputed_facts(item, metrics, prior_same_type),
                "metrics": {**_metrics_with_paces(metrics), **loads[identity]},
                "prior": scores_for_prompt(previous),
                "road_count_90d": road_count_90d,
                "trail_count_90d": count,
                "recent_history_summary": recent_history_summary,
                "last_coach_suggestion": self.pre_run_suggestion(prior[-1], item["start_time_utc"])
                if review_only and prior else None,
                "recent": [excerpt(entry) for entry in prior_same_type][-5:],
                "earlier_today": [
                    excerpt(entry) for entry in prior if entry["start_time_local"][:10] == day.isoformat()
                ],
            }
            for key in ("segments", "splits"):
                values = packet["metrics"][key]
                if len(values) > 40:
                    packet["metrics"][key] = values[:20] + values[-20:]
                    packet["metrics"][key + "_total"] = len(values)
            if config["profile"]["share_profile"]:
                packet["profile"] = {
                    **config["profile"],
                    "goals": [
                        {**goal, "days_to_race": (date.fromisoformat(goal["date"]) - day).days}
                        for goal in config["profile"]["goals"]
                    ],
                }
            inputs.append(packet)

        for index in range(1, len(inputs)):
            if positions[chunk[index]] == positions[chunk[index - 1]] + 1:
                inputs[index]["prior"] = None
                inputs[index]["carry_from"] = chunk[index - 1]

        collab_mode = config.get("collaboration_mode", "algo_anchored")
        local_preset = config.get("local_algo_model") or "balanced_v1"
        use_baseline = config["provider"] != "local_algo" and collab_mode in {
            "algo_anchored",
            "algo_score_ai_review",
        }
        algo_baselines: list[dict | None] = [None] * len(inputs)
        if use_baseline:
            local_cfg = {
                "model": local_preset,
                "itra_score_model": config.get("itra_score_model") or DEFAULT_ITRA_SCORE_MODEL,
            }
            carried_prior = None
            for idx, pkt in enumerate(inputs):
                base_pkt = {**pkt}
                if pkt.get("carry_from") and carried_prior is not None:
                    base_pkt["prior"] = carried_prior
                base_res = score_local(dump({"data": base_pkt}), local_cfg, SingleEvaluationOutput)
                base_dict = base_res.model_dump(by_alias=True)
                algo_baselines[idx] = base_dict
                carried_prior = base_dict["overall_scores_update"]
                pkt["algo_baseline"] = _baseline_brief(
                    base_dict, local_preset, locked=(collab_mode == "algo_score_ai_review")
                )

        active_preset = (
            (config["provider_config"].get("model") or "balanced_v1")
            if config["provider"] == "local_algo"
            else local_preset
        )
        preset_obj = PRESETS.get(active_preset) or PRESETS["balanced_v1"]
        guard_weights = preset_obj["road_weights"]
        guard_trail_weights = preset_obj["trail_weights"]
        return inputs, algo_baselines, loads, guard_weights, guard_trail_weights

    @staticmethod
    def _build_validator(
        chunk,
        inputs,
        algo_baselines,
        collab_mode,
        review_only,
        batch_size,
        guard_weights,
        guard_trail_weights,
    ):
        def validate(output):
            if review_only:
                if batch_size == 1:
                    rev_pairs = [(chunk[0], output.ai_review)]
                else:
                    rev_pairs = [(entry.activity_id, entry.ai_review) for entry in output.items]
                if [identity for identity, _ in rev_pairs] != chunk:
                    raise ValueError("窗口活动 ID 或顺序不符")
                guarded = []
                for index, (_, review_obj) in enumerate(rev_pairs):
                    base_copy = json.loads(dump(algo_baselines[index]))
                    base_copy["ai_review"] = review_obj.model_dump()
                    previous = (
                        guarded[-1]["overall_scores_update"]
                        if inputs[index].get("carry_from")
                        else inputs[index]["prior"]
                    )
                    guarded.append(
                        guard(
                            SingleEvaluationOutput.model_validate(base_copy),
                            previous,
                            inputs[index]["trail_count_90d"],
                            algo_baseline=algo_baselines[index],
                            collaboration_mode="algo_score_ai_review",
                            road_weights=guard_weights,
                            trail_weights=guard_trail_weights,
                            road_count=inputs[index]["road_count_90d"],
                        )
                    )
                return guarded

            if batch_size == 1:
                pairs = [(chunk[0], output)]
            else:
                pairs = [(entry.activity_id, entry.evaluation) for entry in output.items]
            if [identity for identity, _ in pairs] != chunk:
                raise ValueError("窗口活动 ID 或顺序不符")
            guarded = []
            for index, (_, evaluation) in enumerate(pairs):
                previous = (
                    guarded[-1]["overall_scores_update"]
                    if inputs[index].get("carry_from")
                    else inputs[index]["prior"]
                )
                guarded.append(
                    guard(
                        evaluation,
                        previous,
                        inputs[index]["trail_count_90d"],
                        algo_baseline=algo_baselines[index],
                        collaboration_mode=collab_mode,
                        road_weights=guard_weights,
                        trail_weights=guard_trail_weights,
                        road_count=inputs[index]["road_count_90d"],
                    )
                )
            return guarded

        return validate

    @staticmethod
    def _discipline_profile(conn):
        counts_row = conn.execute(
            """SELECT sum(run_subtype != 'trail_run') AS road_n, sum(run_subtype = 'trail_run') AS trail_n
            FROM activities WHERE status NOT IN ('ignored_short','conflict','error')"""
        ).fetchone()
        rn, tn = int(counts_row["road_n"] or 0), int(counts_row["trail_n"] or 0)
        return "dual" if (rn > 0 and tn > 0) else ("trail_only" if tn > 0 else "road_only")

    @staticmethod
    def _enqueue_single_run_card(conn, identity, run_id, result, disc_profile, channel):
        row = conn.execute(
            """SELECT title,run_subtype,calibrated_distance_m,moving_duration_s,
            elevation_gain_m,calibration_log_json FROM activities WHERE activity_id=?""",
            (identity,),
        ).fetchone()
        metrics = conn.execute(
            "SELECT metrics_json FROM activity_metrics WHERE activity_id=? AND is_current=1",
            (identity,),
        ).fetchone()
        if not row or not metrics:
            return
        enqueue_card(
            conn,
            f"single:{identity}:{run_id}",
            "single_run",
            channel,
            {
                "activity_id": identity,
                "title": row["title"],
                "run_subtype": row["run_subtype"],
                "discipline_profile": disc_profile,
                "result": result,
                "distance_m": row["calibrated_distance_m"],
                "duration_s": row["moving_duration_s"],
                "metrics": json.loads(metrics[0]),
                "calibrated": any(
                    step["applied"] for step in json.loads(row["calibration_log_json"])[:3]
                ),
            },
            identity,
        )

    @staticmethod
    def _cancel_superseded_ai_tasks(conn, covered_ids):
        if not covered_ids:
            return
        covered = set(covered_ids)
        rows = conn.execute(
            """SELECT task_id, params_json, scoring_run_id FROM background_tasks
               WHERE task_type='ai_refine' AND status IN ('queued','paused','interrupted')"""
        ).fetchall()
        ts = now()
        for row in rows:
            p = json.loads(row["params_json"])
            task_aids = set(p.get("activity_ids") or [])
            if task_aids and task_aids <= covered:
                conn.execute(
                    """UPDATE background_tasks SET status='cancelled',
                    current_message='已被更新的重评任务覆盖',pause_requested=0,finished_at=?
                    WHERE task_id=?""",
                    (ts, row["task_id"]),
                )
                if row["scoring_run_id"]:
                    conn.execute(
                        "UPDATE scoring_runs SET status='cancelled' WHERE scoring_run_id=? AND status!='published'",
                        (row["scoring_run_id"],),
                    )

    def score(self, ctx, mode, ids, params):
        run_id = self.freeze(ctx, mode, ids, params)
        run = self.store.one("SELECT * FROM scoring_runs WHERE scoring_run_id=?", (run_id,))
        if run["status"] == "published":
            return {"deferred_ai": False}
        config = json.loads(run["frozen_config_json"])
        defer_ai = bool(config.get("async_ai_target"))
        review_only = config["provider"] != "local_algo" and config.get("collaboration_mode") == "algo_score_ai_review"
        selected = json.loads(run["frozen_activity_ids_json"])
        history = json.loads(run["frozen_inputs_json"])
        positions = {item["activity_id"]: idx for idx, item in enumerate(history)}
        staged = {
            row["activity_id"]: json.loads(row["output_json"])
            for row in self.store.rows(
                "SELECT activity_id,output_json FROM activity_evaluations WHERE scoring_run_id=?", (run_id,)
            )
        }
        for identity, output in staged.items():
            history[positions[identity]]["previous_output"] = output
        if config["recalibrate"]:
            for row in self.store.rows(
                """SELECT c.activity_id,json_extract(m.metrics_json,'$.training_load') training_load
                FROM scoring_calibrations c JOIN activity_metrics m ON m.activity_id=c.activity_id AND
                m.calibration_version=c.revision WHERE c.scoring_run_id=?""",
                (run_id,),
            ):
                history[positions[row["activity_id"]]]["training_load"] = row["training_load"]
        loads = load_history(history)
        batch_size = config["window_size"] if run["granularity"] == "window_batch" else 1
        remaining = [identity for identity in selected if identity not in staged]
        ctx.event("scoring", f"已评分 {len(staged)}/{len(selected)}", len(staged), len(selected))
        collab_mode = config.get("collaboration_mode", "algo_anchored")
        for start in range(0, len(remaining), batch_size):
            ctx.check()
            chunk = remaining[start : start + batch_size]
            inputs, algo_baselines, loads, guard_weights, guard_trail_weights = self._prepare_chunk_inputs(
                run_id, chunk, history, positions, loads, config, review_only
            )
            validate = self._build_validator(
                chunk,
                inputs,
                algo_baselines,
                collab_mode,
                review_only,
                batch_size,
                guard_weights,
                guard_trail_weights,
            )

            if review_only:
                target_schema = ReviewOnlyOutput if batch_size == 1 else WindowBatchReviewOnlyOutput
            else:
                target_schema = SingleEvaluationOutput if batch_size == 1 else WindowBatchEvaluationOutput

            try:
                results = self.ask(
                    config,
                    inputs[0] if batch_size == 1 else {"ordered_activities": inputs, "carry_forward": True},
                    target_schema,
                    validate,
                    ctx,
                    mode=mode,
                    run_id=run_id,
                    activity_ids=chunk,
                    direct_local=defer_ai,
                )
            except NeedsAI:
                with self.store.write() as conn:
                    conn.execute("UPDATE activities SET status='pending_ai' WHERE activity_id=?", (chunk[0],))
                raise
            scoring_ver = f"1.0+{collab_mode}" if collab_mode else "1.0"
            with self.store.write() as conn:
                for identity, result in zip(chunk, results):
                    overall, scores = result["overall_scores_update"], result["single_scores"]
                    conn.execute(
                        """INSERT INTO activity_evaluations VALUES(?,?,?,?,?,?,?,?,?,0,?)""",
                        (
                            run_id,
                            identity,
                            config["provider"],
                            config["provider_config"]["model"],
                            scoring_ver,
                            config["prompt_hash"],
                            scores["ability_score"],
                            scores["quality_score"],
                            dump(result),
                            now(),
                        ),
                    )
                    conn.execute(
                        "INSERT INTO ability_snapshots VALUES(?,?,?,?,?,0)",
                        (
                            run_id,
                            identity,
                            overall["road_ability_score"],
                            overall["trail_ability_score"],
                            dump(overall),
                        ),
                    )
                    history[positions[identity]]["previous_output"] = result
                    staged[identity] = result
                conn.execute(
                    "UPDATE background_tasks SET processed_items=?,checkpoint_activity_id=? WHERE task_id=?",
                    (len(staged), chunk[-1], ctx.task_id),
                )
            ctx.event("scoring", f"已评分 {len(staged)}/{len(selected)}", len(staged), len(selected))
            if start + batch_size < len(remaining) and config["provider_config"]["cooldown_s"] > 0:
                ctx.sleep(config["provider_config"]["cooldown_s"])
        baseline = None
        if selected and mode in {"full_sync", "zip"}:
            last = staged[selected[-1]]["overall_scores_update"]
            has_road = any(entry["run_subtype"] != "trail_run" for entry in history)
            has_trail = any(entry["run_subtype"] == "trail_run" for entry in history)
            disc_profile = "dual" if (has_road and has_trail) else ("trail_only" if has_trail else "road_only")
            baseline = self.ask(
                config,
                {
                    "task": "历史初始化基线报告",
                    "count": len(selected),
                    "discipline_profile": disc_profile,
                    "latest": scores_for_prompt(last),
                    "from": history[positions[selected[0]]]["start_time_local"],
                    "to": history[positions[selected[-1]]]["start_time_local"],
                },
                BaselineReportOutput,
                lambda output: output.model_dump(),
                ctx,
                mode="baseline",
                run_id=run_id,
                activity_ids=selected,
                direct_local=defer_ai,
            )
        ctx.check()
        self.publish(
            ctx,
            run_id,
            mode,
            selected,
            staged,
            baseline,
            params,
            config.get("previous_latest"),
            defer_ai=defer_ai,
        )
        if defer_ai and selected:
            ai_target = config["async_ai_target"]
            ctx.manager.submit(
                "ai_refine",
                {
                    "activity_ids": selected,
                    "base_run_ids": {aid: run_id for aid in selected},
                    "base_baseline_run_id": run_id if baseline else None,
                    "source_mode": mode,
                    "provider": ai_target["provider"],
                    "collaboration_mode": ai_target["collaboration_mode"],
                    "granularity": params.get("granularity", "per_item"),
                    "window_size": config.get("window_size", 5),
                    "silent": params.get("silent", []),
                    "previous_latest": config.get("previous_latest"),
                },
            )
        return {"deferred_ai": bool(defer_ai and selected)}

    def publish(self, ctx, run_id, mode, selected, staged, baseline, params, previous, *, defer_ai=False):
        channel = self.store.settings("feishu")["mode"]
        target_status = "ai_evaluating" if defer_ai else "ready"
        with self.store.write() as conn:
            for table in ("activity_evaluations", "ability_snapshots"):
                conn.execute(
                    f"""UPDATE {table} SET is_current=0 WHERE is_current=1 AND activity_id IN
                    (SELECT activity_id FROM activity_evaluations WHERE scoring_run_id=?)""",
                    (run_id,),
                )
                conn.execute(f"UPDATE {table} SET is_current=1 WHERE scoring_run_id=?", (run_id,))
            for stage in conn.execute("SELECT * FROM scoring_calibrations WHERE scoring_run_id=?", (run_id,)):
                change = json.loads(stage["result_json"])
                conn.execute(
                    "UPDATE activity_metrics SET is_current=(calibration_version=?) WHERE activity_id=?",
                    (stage["revision"], stage["activity_id"]),
                )
                conn.execute(
                    """UPDATE activities SET calibration_version=?,calibration_log_json=?,data_quality_grade=?,
                    parsed_series_path=?,full_series_path=?,series_precision='raw_1s',calibrated_distance_m=?,
                    elevation_gain_m=?,elevation_loss_m=? WHERE activity_id=?""",
                    (
                        stage["revision"],
                        dump(change["logs"]),
                        change["grade"],
                        change["series"],
                        change.get("full_series"),
                        change["distance"],
                        change["gain"],
                        change["loss"],
                        stage["activity_id"],
                    ),
                )
            conn.execute(
                """UPDATE activities SET status=? WHERE activity_id IN
                (SELECT activity_id FROM activity_evaluations WHERE scoring_run_id=?)""",
                (target_status, run_id),
            )
            conn.execute(
                "UPDATE scoring_runs SET status='published',published_at=?,baseline_json=? WHERE scoring_run_id=?",
                (now(), dump(baseline) if baseline else None, run_id),
            )
            if not defer_ai and mode in SERIAL_REPLAY_MODES:
                self._cancel_superseded_ai_tasks(conn, selected)
            if selected and not defer_ai:
                latest = staged[selected[-1]]["overall_scores_update"]
                disc_profile = self._discipline_profile(conn)
                if mode in {"zip", "full_sync", "full_replay", "range_replay"}:
                    kind = "backfill_summary" if mode in {"zip", "full_sync"} else "recalc_summary"
                    enqueue_card(
                        conn,
                        f"{kind}:{ctx.task_id}",
                        kind,
                        channel,
                        {
                            "title": "历史基线" if baseline else "重新评分完成",
                            "count": len(selected),
                            "discipline_profile": disc_profile,
                            "overall": latest,
                            "baseline": baseline,
                            "previous": previous,
                        },
                    )
                elif mode in {"incremental", "retry_pending"}:
                    for identity in selected:
                        if identity in params.get("silent", []):
                            continue
                        self._enqueue_single_run_card(
                            conn, identity, run_id, staged[identity], disc_profile, channel
                        )
        if selected:
            persist_loads(self.store)

    def refine_with_ai(self, ctx, params):
        """Asynchronous AI commentary & score refinement pass running serially in background AI lane."""
        old = self.store.one("SELECT scoring_run_id FROM background_tasks WHERE task_id=?", (ctx.task_id,))
        if old["scoring_run_id"]:
            run_id = old["scoring_run_id"]
            run = self.store.one("SELECT * FROM scoring_runs WHERE scoring_run_id=?", (run_id,))
            config = json.loads(run["frozen_config_json"])
            selected = json.loads(run["frozen_activity_ids_json"])
        else:
            ai, profile = self.store.settings("ai"), self.store.settings("profile")
            provider = params.get("provider") or ai["active"]
            collab_mode = params.get("collaboration_mode") or effective_scoring_mode(ai)
            requested = set(params.get("activity_ids") or [])
            if collab_mode == "local_only" or provider == "local_algo":
                if requested:
                    with self.store.write() as conn:
                        for aid in requested:
                            conn.execute(
                                """UPDATE activities SET status='ready'
                                WHERE activity_id=? AND status IN ('ai_evaluating','ai_failed')
                                AND EXISTS (SELECT 1 FROM activity_evaluations e WHERE e.activity_id=activities.activity_id AND e.is_current=1)""",
                                (aid,),
                            )
                return "纯本地模式无需 AI 评价"
            history_init = self._load_history_rows()
            selected = [row["activity_id"] for row in history_init if row["activity_id"] in requested]
            if not selected:
                return "没有需要 AI 评价的活动"
            config = self._build_config(
                ai,
                profile,
                {**params, "recalibrate_fit": False},
                force_local=False,
                override_provider=provider,
                override_collab_mode=collab_mode,
            )
            config["source_mode"] = params.get("source_mode") or "single"
            config["base_run_ids"] = params.get("base_run_ids") or {}
            config["base_baseline_run_id"] = params.get("base_baseline_run_id")
            config["silent"] = list(params.get("silent") or [])
            if "previous_latest" in params:
                config["previous_latest"] = params["previous_latest"]
            run_id = uuid4().hex
            with self.store.write() as conn:
                conn.execute(
                    """INSERT INTO scoring_runs(scoring_run_id,run_mode,granularity,frozen_activity_ids_json,
                    frozen_config_json,frozen_inputs_json,status,started_at) VALUES(?,?,?,?,?,?,'running',?)""",
                    (
                        run_id,
                        "ai_refine",
                        params.get("granularity", "per_item"),
                        dump(selected),
                        dump(config),
                        "[]",
                        now(),
                    ),
                )
                conn.execute(
                    "UPDATE background_tasks SET scoring_run_id=?,total_items=?,processed_items=0 WHERE task_id=?",
                    (run_id, len(selected), ctx.task_id),
                )
            run = self.store.one("SELECT * FROM scoring_runs WHERE scoring_run_id=?", (run_id,))

        completed = {
            row["activity_id"]: json.loads(row["output_json"])
            for row in self.store.rows(
                "SELECT activity_id,output_json FROM activity_evaluations WHERE scoring_run_id=?", (run_id,)
            )
        }
        base_run_ids = config.get("base_run_ids") or {}
        remaining = [aid for aid in selected if aid not in completed]

        def _is_still_current_base(aid):
            expected = base_run_ids.get(aid)
            if not expected:
                return True
            cur = self.store.one(
                "SELECT scoring_run_id FROM activity_evaluations WHERE activity_id=? AND is_current=1",
                (aid,),
            )
            return bool(cur and cur["scoring_run_id"] == expected)

        remaining = [aid for aid in remaining if _is_still_current_base(aid)]
        if remaining:
            with self.store.write() as conn:
                for aid in remaining:
                    conn.execute(
                        "UPDATE activities SET status='ai_evaluating' WHERE activity_id=? AND status IN ('ai_failed','ai_evaluating')",
                        (aid,),
                    )

        collab_mode = config["collaboration_mode"]
        review_only = collab_mode == "algo_score_ai_review"
        batch_size = config["window_size"] if run["granularity"] == "window_batch" else 1
        source_mode = config.get("source_mode") or "single"
        silent = set(config.get("silent") or [])

        ctx.event("ai_refine", f"AI 已评价 {len(completed)}/{len(selected)}", len(completed), len(selected))

        for start in range(0, len(remaining), batch_size):
            ctx.check()
            raw_chunk = remaining[start : start + batch_size]
            chunk = [aid for aid in raw_chunk if _is_still_current_base(aid)]
            if not chunk:
                continue

            history = self._load_history_rows()
            positions = {item["activity_id"]: idx for idx, item in enumerate(history)}
            chunk = [aid for aid in chunk if aid in positions]
            if not chunk:
                continue
            loads = load_history(history)
            inputs, algo_baselines, loads, guard_weights, guard_trail_weights = self._prepare_chunk_inputs(
                run_id, chunk, history, positions, loads, config, review_only
            )
            validate = self._build_validator(
                chunk,
                inputs,
                algo_baselines,
                collab_mode,
                review_only,
                batch_size,
                guard_weights,
                guard_trail_weights,
            )
            if review_only:
                target_schema = ReviewOnlyOutput if batch_size == 1 else WindowBatchReviewOnlyOutput
            else:
                target_schema = SingleEvaluationOutput if batch_size == 1 else WindowBatchEvaluationOutput

            try:
                results = self.ask(
                    config,
                    inputs[0] if batch_size == 1 else {"ordered_activities": inputs, "carry_forward": True},
                    target_schema,
                    validate,
                    ctx,
                    mode=source_mode,
                    run_id=run_id,
                    activity_ids=chunk,
                )
            except NeedsAI:
                with self.store.write() as conn:
                    for pending_aid in remaining[start:]:
                        expected = base_run_ids.get(pending_aid)
                        if expected:
                            cur = conn.execute(
                                "SELECT scoring_run_id FROM activity_evaluations WHERE activity_id=? AND is_current=1",
                                (pending_aid,),
                            ).fetchone()
                            if not cur or cur["scoring_run_id"] != expected:
                                continue
                        conn.execute(
                            "UPDATE activities SET status='ai_failed' WHERE activity_id=? AND status='ai_evaluating'",
                            (pending_aid,),
                        )
                raise NeedsAI(
                    "AI 评价未通过：本地算法评分已保留；请检查 AI Provider 配置、配额或返回格式，本轮已保留断点"
                ) from None

            scoring_ver = f"1.0+{collab_mode}"
            channel = self.store.settings("feishu")["mode"]
            with self.store.write() as conn:
                disc_profile = self._discipline_profile(conn)
                published_any = False
                for identity, result in zip(chunk, results):
                    expected = base_run_ids.get(identity)
                    if expected:
                        cur = conn.execute(
                            "SELECT scoring_run_id FROM activity_evaluations WHERE activity_id=? AND is_current=1",
                            (identity,),
                        ).fetchone()
                        if not cur or cur["scoring_run_id"] != expected:
                            continue
                    overall, scores = result["overall_scores_update"], result["single_scores"]
                    for table in ("activity_evaluations", "ability_snapshots"):
                        conn.execute(
                            f"UPDATE {table} SET is_current=0 WHERE is_current=1 AND activity_id=?",
                            (identity,),
                        )
                    conn.execute(
                        """INSERT INTO activity_evaluations VALUES(?,?,?,?,?,?,?,?,?,1,?)""",
                        (
                            run_id,
                            identity,
                            config["provider"],
                            config["provider_config"]["model"],
                            scoring_ver,
                            config["prompt_hash"],
                            scores["ability_score"],
                            scores["quality_score"],
                            dump(result),
                            now(),
                        ),
                    )
                    conn.execute(
                        "INSERT INTO ability_snapshots VALUES(?,?,?,?,?,1)",
                        (
                            run_id,
                            identity,
                            overall["road_ability_score"],
                            overall["trail_ability_score"],
                            dump(overall),
                        ),
                    )
                    conn.execute("UPDATE activities SET status='ready' WHERE activity_id=?", (identity,))
                    completed[identity] = result
                    published_any = True
                    if source_mode in {"incremental", "retry_pending"} and identity not in silent:
                        self._enqueue_single_run_card(
                            conn, identity, run_id, result, disc_profile, channel
                        )
                if published_any:
                    conn.execute(
                        "UPDATE scoring_runs SET status='published',published_at=coalesce(published_at,?) WHERE scoring_run_id=?",
                        (now(), run_id),
                    )
                conn.execute(
                    "UPDATE background_tasks SET processed_items=?,checkpoint_activity_id=? WHERE task_id=?",
                    (len(completed), chunk[-1], ctx.task_id),
                )
            ctx.event("ai_refine", f"AI 已评价 {len(completed)}/{len(selected)}", len(completed), len(selected))
            if start + batch_size < len(remaining) and config["provider_config"]["cooldown_s"] > 0:
                ctx.sleep(config["provider_config"]["cooldown_s"])

        ctx.check()
        baseline = None
        if selected and source_mode in {"zip", "full_sync"} and completed and not run["baseline_json"]:
            history_final = self._load_history_rows()
            pos_final = {item["activity_id"]: idx for idx, item in enumerate(history_final)}
            ordered_done = [aid for aid in selected if aid in completed and aid in pos_final]
            if ordered_done:
                last = completed[ordered_done[-1]]["overall_scores_update"]
                has_road = any(entry["run_subtype"] != "trail_run" for entry in history_final)
                has_trail = any(entry["run_subtype"] == "trail_run" for entry in history_final)
                disc_profile = "dual" if (has_road and has_trail) else ("trail_only" if has_trail else "road_only")
                baseline = self.ask(
                    config,
                    {
                        "task": "历史初始化基线报告",
                        "count": len(ordered_done),
                        "discipline_profile": disc_profile,
                        "latest": scores_for_prompt(last),
                        "from": history_final[pos_final[ordered_done[0]]]["start_time_local"],
                        "to": history_final[pos_final[ordered_done[-1]]]["start_time_local"],
                    },
                    BaselineReportOutput,
                    lambda output: output.model_dump(),
                    ctx,
                    mode="baseline",
                    run_id=run_id,
                    activity_ids=selected,
                )

        channel = self.store.settings("feishu")["mode"]
        with self.store.write() as conn:
            if baseline:
                conn.execute(
                    "UPDATE scoring_runs SET status='published',published_at=?,baseline_json=? WHERE scoring_run_id=?",
                    (now(), dump(baseline), run_id),
                )
                if config.get("base_baseline_run_id"):
                    conn.execute(
                        "UPDATE scoring_runs SET baseline_json=NULL WHERE scoring_run_id=?",
                        (config["base_baseline_run_id"],),
                    )
                ordered_done = [aid for aid in selected if aid in completed]
                latest = completed[ordered_done[-1]]["overall_scores_update"]
                disc_profile = self._discipline_profile(conn)
                enqueue_card(
                    conn,
                    f"backfill_summary:{ctx.task_id}",
                    "backfill_summary",
                    channel,
                    {
                        "title": "历史基线",
                        "count": len(ordered_done),
                        "discipline_profile": disc_profile,
                        "overall": latest,
                        "baseline": baseline,
                        "previous": config.get("previous_latest"),
                    },
                )
            elif completed:
                conn.execute(
                    "UPDATE scoring_runs SET status='published',published_at=coalesce(published_at,?) WHERE scoring_run_id=?",
                    (now(), run_id),
                )
        if completed:
            persist_loads(self.store)
        return "AI 异步评价与修正已完成" if completed else "已被更新的评分版本覆盖，无需重复 AI 评价"
