import json

import cv2
import numpy as np
import pytest

from turret.config import DEFAULT_CONFIG, ConfigError, Settings, deep_merge
from turret.repeatability import Sample, locate_marker, make_reference, summarize


def cfg():
    return deep_merge(DEFAULT_CONFIG, {"axes": {"pan": {"min_deg": -90, "max_deg": 90},
                                                "tilt": {"min_deg": -30, "max_deg": 45}}})


def test_center_outside_limit_keeps_previous(tmp_path):
    s = Settings(tmp_path, cfg())
    s.set_center(10, 5)
    with pytest.raises(ConfigError) as e:
        s.set_center(10, 80)
    assert "tilt" in str(e.value)
    assert s.center() == (10.0, 5.0)


def test_presets_route_rename_delete(tmp_path):
    s = Settings(tmp_path, cfg())
    a = s.add_preset("Doorway", -20, 0)
    b = s.add_preset("Couch", 40, 0)
    c = s.add_preset("Ceiling", 0, 30)
    s.set_route([{"preset_id": a["id"], "dwell_s": 3}, {"preset_id": b["id"], "dwell_s": 8}])
    with pytest.raises(ConfigError):
        s.set_route([{"preset_id": a["id"], "dwell_s": 3}, {"preset_id": c["id"], "dwell_s": 3}])
    assert len(s.route_stops()) == 2                     # last valid route kept
    s.rename_preset(a["id"], "Front door")
    s2 = Settings(tmp_path, cfg())                       # restart
    stops = s2.route_stops()
    assert [x["name"] for x in stops] == ["Front door", "Couch"]
    assert [x["dwell_s"] for x in stops] == [3, 8]
    with pytest.raises(ConfigError):
        s2.delete_preset(b["id"])
    with pytest.raises(ConfigError):
        s2.add_preset("couch", 0, 0)                     # unique names


def test_legacy_route_migration(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps(
        {"sweep": {"tilt": 5, "stops": [{"pan": -30, "dwell_s": 4}, {"pan": 30, "dwell_s": 6}]}}))
    s = Settings(tmp_path, cfg())
    st = s.route_stops()
    assert [(x["pan"], x["tilt"], x["dwell_s"]) for x in st] == [(-30, 5, 4), (30, 5, 6)]


def test_reference_change_flags_presets(tmp_path):
    c = cfg()
    s = Settings(tmp_path, c)
    s.add_preset("A", 0, 0)
    c2 = cfg()
    c2["axes"]["pan"]["homing"]["search_dir"] = -1
    s2 = Settings(tmp_path, c2)
    assert s2.revalidation_flagged and s2.presets()[0]["needs_revalidation"]


def _scene(dx=0, dy=0, obscure=False):
    rng = np.random.default_rng(1)
    img = (rng.integers(0, 40, (480, 640, 3))).astype(np.uint8)
    x, y = 300 + dx, 200 + dy
    cv2.rectangle(img, (x, y), (x + 40, y + 40), (255, 255, 255), -1)
    cv2.circle(img, (x + 20, y + 20), 10, (0, 0, 0), -1)
    if obscure:
        cv2.rectangle(img, (x - 10, y - 10), (x + 60, y + 60), (20, 20, 20), -1)
    return img


def test_marker_offsets_and_summary():
    ref = make_reference(_scene(), (290, 190, 350, 250), 0, False, (0, 0))
    samples = []
    offsets = {"left": [(3, -1), (2, 0)], "right": [(-2, 1), None]}
    cyc = 1
    for i in range(2):
        for side in ("left", "right"):
            o = offsets[side][i]
            img = _scene(*o) if o else _scene(obscure=True)
            ok, off, reason, _ = locate_marker(ref, img)
            if o:
                assert ok and off == pytest.approx(o, abs=0.6)
                samples.append(Sample(cyc, side, "valid", off[0], off[1]))
            else:
                assert not ok
                samples.append(Sample(cyc, side, "invalid", reason=reason))
            cyc += 1
    sm = summarize(samples, 2, tolerance_px=10)
    assert sm["sides"]["left"]["mean_dx"] == pytest.approx(2.5, abs=0.6)
    assert sm["sides"]["right"]["n"] == 1
    assert sm["counts"]["invalid"] == 1
    assert sm["verdict"].startswith("incomplete")
