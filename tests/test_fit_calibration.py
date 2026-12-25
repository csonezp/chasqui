import copy
import hashlib

import pytest
from conftest import make_fit

from chasqui.config import Profile
from chasqui.fit.calibration import calibrate, clean_heart
from chasqui.fit.features import efficiency, gap_speed, time_halves
from chasqui.fit.parser import NotRunning, read_fit
from chasqui.scoring.engine import load_history


def test_fit_distance_and_missing(tmp_path):
    path = tmp_path / "record.fit"
    raw = make_fit(hr=None)
    path.write_bytes(raw)
    parsed = read_fit(path)
    result = calibrate(parsed, {"distance_m": 10200}, Profile().model_dump())
    assert result["distance"] == 10200 and len(result["logs"]) == 6
    assert result["metrics"]["avg_hr"] is result["metrics"]["efficiency_factor"] is None
    assert "avg_hr" in result["metrics"]["missing_fields"]
    assert result["metrics"]["avg_cadence"] == 164
    assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(raw).digest()
    path.write_bytes(make_fit(sport=2))
    with pytest.raises(NotRunning):
        read_fit(path)


def test_lock_and_geometry(tmp_path):
    points = [{"time": sec, "dt": 1, "hr": 160 + sec % 15, "spm": 160 + sec % 15} for sec in range(100)]
    points[0]["hr"] = 250
    assert clean_heart(points, 190) > 92
    assert points[0]["hr"] is None
    path = tmp_path / "hill.fit"
    path.write_bytes(make_fit())
    parsed = read_fit(path)
    for index, point in enumerate(parsed["samples"]):
        point.update(lat=35, lon=139 + index * 0.00002, alt=index * 1.5)
    parsed["samples"][100]["lat"] = 42
    before = copy.deepcopy(parsed)
    result = calibrate(parsed, {}, Profile().model_dump())
    assert parsed == before
    assert result["logs"][2]["applied"] and result["logs"][4]["detail"] == "suspected_trail_run"
    assert (
        result["metrics"]["climbing_vam_m_per_h"] > 0
        and result["metrics"]["aerobic_decoupling_pct"] is not None
    )


def test_weighted_metrics_and_load():
    assert gap_speed(3, 0) == 3 and gap_speed(3, 0.15) > 3
    points = [{"dt": 12, "gap": 3, "hr": 120}, {"dt": 18, "gap": 4, "hr": 180}]
    assert efficiency(points) == pytest.approx(3.6 * 60 / 156)
    early, late = time_halves(points)
    assert sum(pt["dt"] for pt in early) == sum(pt["dt"] for pt in late) == 15
    history = load_history(
        [
            {"activity_id": "first", "start_time_local": "2025-01-01", "training_load": 80},
            {"activity_id": "second", "start_time_local": "2025-01-03", "training_load": 10},
        ]
    )
    assert history["first"]["atl_snapshot"] > history["first"]["ctl_snapshot"]
    assert (
        history["second"]["tsb_snapshot"]
        == history["second"]["ctl_snapshot"] - history["second"]["atl_snapshot"]
    )
