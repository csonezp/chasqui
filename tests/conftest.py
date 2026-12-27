import io
import json
import struct
import zipfile
from datetime import UTC, datetime

import pytest
from fitdecode.utils import compute_crc

from chasqui.ai.schemas import BaselineReportOutput, SingleEvaluationOutput, WindowBatchEvaluationOutput
from chasqui.config import Files, dump
from chasqui.db.repositories import Store
from chasqui.garmin.dedup import ingest

START = int(datetime(2025, 6, 1, 1, tzinfo=UTC).timestamp())
FIT_EPOCH = 631065600


def make_fit(start=START, distance=10000, duration=3600, hr=142, sport=1, variant=0, workout=False):
    raw = bytearray()

    def definition(local, message, fields):
        raw.extend(struct.pack("<BBBHB", 0x40 + local, 0, 0, message, len(fields)))
        for field in fields:
            raw.extend(bytes(field))

    def record(local, fmt, *values):
        raw.extend(bytes([local]) + struct.pack("<" + fmt, *values))

    stamp = start - FIT_EPOCH
    definition(0, 0, [(0, 1, 0), (4, 4, 0x86)])
    record(0, "BI", 4, stamp)
    definition(1, 20, [(253, 4, 0x86), (5, 4, 0x86), (6, 2, 0x84), (3, 1, 2), (4, 1, 2), (2, 2, 0x84)])
    for sec in range(0, duration + 1, 10):
        record(
            1,
            "IIHBBH",
            stamp + sec,
            round(distance * 100 * sec / duration),
            round(distance / duration * 1000),
            hr if hr is not None else 255,
            82 + variant,
            2500 + int(sec / 150),
        )
    definition(2, 18, [(2, 4, 0x86), (5, 1, 0), (6, 1, 0), (7, 4, 0x86), (8, 4, 0x86), (9, 4, 0x86)])
    record(2, "IBBIII", stamp, sport, 0, duration * 1000, duration * 1000, distance * 100)
    if workout:
        definition(3, 26, [(8, 16, 7)])  # workout.wkt_name
        record(3, "16s", b"Threshold")
        definition(4, 27, [(1, 1, 0), (2, 4, 0x86), (3, 1, 0), (4, 4, 0x86)])
        record(4, "BIBI", 0, 600000, 1, 4)  # 600 seconds, HR zone 4
    header = struct.pack("<BBHI4s", 12, 0x10, 2100, len(raw), b".FIT")
    return bytes(header + raw + struct.pack("<H", compute_crc(header + raw)))


def make_zip(contents):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in contents.items():
            archive.writestr(name, value)
    return buf.getvalue()


def export_zip():
    summary = {
        "activityId": 123456,
        "name": "六月晨跑",
        "startTimeGmt": START * 1000,
        "sportType": "running",
        "distance": 1020000,
        "duration": 3600000,
    }
    return make_zip(
        {
            "DI_CONNECT/DI-Connect-Fitness/summarizedActivities_1.json": dump(
                [{"summarizedActivitiesExport": [summary]}]
            ),
            "UploadedFiles_0.zip": make_zip(
                {"123456_ACTIVITY.fit": make_fit(), "cycling.fit": make_fit(sport=2)}
            ),
        }
    )


def evaluation(prior=None):
    overall = {
        "road_ability_score": 60.0,
        "trail_ability_score": 54.0,
        "road_delta": 0.0,
        "trail_delta": 0.0,
        "road_confidence": "low",
        "road_five_dimensions": dict.fromkeys(
            ["endurance", "speed", "aerobic_efficiency", "running_economy", "consistency"], 60
        ),
        "estimated_race_times": dict.fromkeys(["5k", "10k", "half_marathon", "marathon"], "估算区间"),
        "trail_confidence": "low",
        "trail_breakdown": dict.fromkeys(
            ["aerobic_base", "climbing", "trail_gap_efficiency", "mountain_endurance", "downhill_control"],
            54,
        ),
        "estimated_trail_times": dict.fromkeys(["20k", "30k", "50k", "100k"], "估算区间"),
        "update_reasoning": "固定样例",
    }
    if prior is not None:
        for axis in ("road", "trail"):
            overall[axis + "_delta"] = 0.5
            overall[axis + "_ability_score"] = prior[axis + "_ability_score"] + 0.5
        overall["road_five_dimensions"] = dict.fromkeys(
            ["endurance", "speed", "aerobic_efficiency", "running_economy", "consistency"],
            overall["road_ability_score"],
        )
        overall["trail_breakdown"] = dict.fromkeys(
            ["aerobic_base", "climbing", "trail_gap_efficiency", "mountain_endurance", "downhill_control"],
            overall["trail_ability_score"],
        )
    return {
        "schema_version": "1.0",
        "run_type_inferred": "easy_run",
        "run_type_label_zh": "轻松跑",
        "single_scores": {
            "ability_score": 60,
            "ability_score_road_equiv": 60,
            "quality_score": 85,
            "quality_breakdown": dict.fromkeys(
                [
                    "heart_rate_control",
                    "pacing_stability",
                    "aerobic_decoupling",
                    "running_form",
                    "training_fit",
                ],
                85,
            ),
        },
        "overall_scores_update": overall,
        "ai_review": {
            "headline": "节奏均匀",
            "summary": "固定样例",
            "highlights": ["稳定"],
            "issues": [],
            "next_workout_suggestion": "轻松跑",
            "recovery_tip": "休息",
        },
    }


class FakeExecutor:
    def __init__(self):
        self.calls = []
        self.fail_at = None

    def call(self, name, config, prompt, schema, *, context=None):
        data = json.loads(prompt)["data"]
        if schema is BaselineReportOutput:
            return schema(headline="基线", summary="完成初始化", recommendations=["保持规律"])
        batch = schema is WindowBatchEvaluationOutput
        packets = data["ordered_activities"] if batch else [data]
        prior = packets[0]["prior"]
        items = []
        for item in packets:
            identity = item["activity_id"]
            self.calls.append((name, identity))
            if identity == self.fail_at:
                raise ValueError("模拟失败")
            result = evaluation(prior)
            # Stay within algo_anchored single-score guardrail when a baseline is supplied
            if base := item.get("algo_baseline"):
                base_abil = base["single_scores"]["ability_score"]
                if abs(result["single_scores"]["ability_score"] - base_abil) > 7.5:
                    result["single_scores"]["ability_score"] = base_abil
                    result["single_scores"]["ability_score_road_equiv"] = base_abil
            items.append({"activity_id": identity, "evaluation": result})
            prior = result["overall_scores_update"]
        return (
            schema.model_validate({"items": items}) if batch else SingleEvaluationOutput.model_validate(result)
        )


@pytest.fixture
def store(tmp_path):
    storage = Store(Files(tmp_path / "data"))
    storage.update("ai", {"providers": {"llm_api": {"model": "test", "retries": 0, "cooldown_s": 0}}})
    return storage


def seed(store, path, count=1):
    ids = []
    for index in range(count):
        stamp = START + index * 7200
        fit = path / f"run-{index}.fit"
        fit.write_bytes(make_fit(start=stamp))
        identity, _ = ingest(
            store,
            fit,
            {
                "activityId": 100000 + index,
                "activityName": "测试",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": datetime.fromtimestamp(stamp, UTC).isoformat(),
                "distance": 10000,
                "duration": 3600,
            },
            "garmin_personal_api",
        )
        ids.append(identity)
    return ids
