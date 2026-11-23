import json

import numpy as np
import pytest

from obs_autocrop.app.errors import ConfigError, ConsistencyError, ExitCode, exit_code
from obs_autocrop.app.interaction import AutoInteraction
from obs_autocrop.app.settings import CropMode
from obs_autocrop.app.store import MeasurementRecord, Snapshot, StateStore, StoreError
from obs_autocrop.models import CropRect, ObsRunning
from obs_autocrop.platforms.linux.app_paths import LinuxAppPaths


def record(perspective=True, label="t1") -> MeasurementRecord:
    persp = {"frame_size": [3840, 2160], "aspect": 0.7725, "aspect_source": "markers",
             "rect": {"x": 760, "y": 64, "w": 2110, "h": 1630},
             "matrix": [[0.89, -0.078, 0.059], [0.010, 0.76, 0.017], [0.015, -0.158, 1.0]],
             "quad": [[896.0, 90.0], [2754.6, 101.5], [2869.8, 1520.1], [759.6, 1520.3]],
             "skew_deg": [0.4, 4.6, 0.0, 5.4], "estimate": None, "warnings": []} if perspective else None
    return MeasurementRecord(
        timestamp="2026-11-23T10:00:00",
        camera={"identity": {"kind": "by-id", "value": "usb-cam"}, "node": "/dev/video0"},
        format={"width": 3840, "height": 2160, "fourcc": "MJPG", "fps": 30.0},
        markers={"ids": [0, 1, 2, 3], "positions": {"top-left": 2, "top-right": 3, "bottom-right": 1,
                                                     "bottom-left": 0}},
        bbox=CropRect(759, 89, 2112, 1432), perspective=persp, label=label, warnings=["w1"])


def test_record_roundtrip_and_crop_for():
    r = record()
    r2 = MeasurementRecord.from_dict(json.loads(json.dumps(r.to_dict())))
    assert r2 == r
    assert r2.frame_size == (3840, 2160)
    assert r2.crop_for(CropMode.BBOX) == CropRect(759, 89, 2112, 1432)
    assert r2.crop_for(CropMode.PERSPECTIVE) == CropRect(760, 64, 2110, 1630)
    assert r2.perspective_matrix.shape == (3, 3) and r2.perspective_matrix[2, 2] == 1.0


def test_crop_for_perspective_missing():
    r = record(perspective=False)
    assert r.perspective_rect is None and r.perspective_matrix is None
    with pytest.raises(StoreError, match="台形補正"):
        r.crop_for(CropMode.PERSPECTIVE)


def test_record_schema_and_format_errors():
    d = record().to_dict()
    with pytest.raises(StoreError, match="版"):
        MeasurementRecord.from_dict({**d, "schema": 99})
    d.pop("bbox")
    with pytest.raises(StoreError, match="形式"):
        MeasurementRecord.from_dict(d)


def test_store_measurement_last_and_history(tmp_path):
    st = StateStore(tmp_path / "state")
    with pytest.raises(StoreError, match="measure"):
        st.load_measurement()
    h1 = st.save_measurement(record(label="a"))
    h2 = st.save_measurement(record(label="b"))
    assert h1 != h2 and st.history() == [h2, h1]
    assert st.load_measurement().label == "b"                 # 最新
    assert st.load_measurement(h1).label == "a"               # 履歴から
    assert not list((tmp_path / "state").rglob(".*"))          # 一時ファイルが残っていない


def test_store_snapshot_and_log(tmp_path):
    st = StateStore(tmp_path)
    snap = Snapshot("2026-11-23T10:00:00", "Cam", {"name": "Crop/Pad", "enabled": True, "settings": {"left": 1}},
                    {"name": "Perspective", "enabled": True, "matrix": np.eye(3).tolist()},
                    {"scene": "Scene", "item_id": 1, "transform": {"positionX": 1.0}})
    p = st.save_snapshot(snap)
    assert st.load_snapshot(p) == snap and st.snapshots() == [p]
    st.log({"cmd": "apply", "ok": True})
    st.log({"cmd": "verify"})
    lines = (tmp_path / "log.jsonl").read_text().splitlines()
    assert [json.loads(x)["cmd"] for x in lines] == ["apply", "verify"]
    with pytest.raises(StoreError, match="ありません"):
        st.load_snapshot(tmp_path / "missing.json")


def test_app_paths_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert LinuxAppPaths().state_dir() == tmp_path / "obs-autocrop"
    assert LinuxAppPaths().log_dir() == tmp_path / "obs-autocrop" / "logs"
    monkeypatch.delenv("XDG_STATE_HOME")
    assert LinuxAppPaths().state_dir().parts[-3:] == (".local", "state", "obs-autocrop")
    assert LinuxAppPaths(tmp_path / "x").state_dir() == tmp_path / "x"


@pytest.mark.parametrize("exc, code", [
    (ConfigError("x"), ExitCode.CONFIG),
    (ConsistencyError(["a", "b"]), ExitCode.CONSISTENCY),
    (ObsRunning("x"), ExitCode.OBS_STATE),
    (TimeoutError(), ExitCode.OBS_STATE),
    (KeyboardInterrupt(), ExitCode.CANCELLED),
    (StoreError("x"), ExitCode.FAILED),
    (ValueError("x"), ExitCode.FAILED),
])
def test_exit_codes(exc, code):
    assert exit_code(exc) == code


def test_exit_codes_for_existing_exceptions():
    from obs_autocrop.obsctl.shader_filter import ShaderFilterError
    from obs_autocrop.vision.detect import MeasurementFailed
    from obs_autocrop.vision.homography import PerspectiveError
    assert exit_code(MeasurementFailed("x")) == ExitCode.MEASUREMENT
    assert exit_code(PerspectiveError("x")) == ExitCode.MEASUREMENT
    assert exit_code(ShaderFilterError("x")) == ExitCode.CONSISTENCY
    assert ConsistencyError(["a", "b"]).problems == ["a", "b"]


def test_auto_interaction():
    ui = AutoInteraction(answers=[False])
    assert ui.confirm("q1") is False and ui.confirm("q2") is True   # 尽きたら default_answer
    ui.info("hello")
    ui.step(1, 3, "measure")
    calls = iter([False, False, True])
    assert ui.wait_for("wait obs", lambda: next(calls), timeout=1)
    assert not AutoInteraction().wait_for("never", lambda: False, timeout=0)
    assert ui.messages("info") == ["hello"] and ui.messages("step") == ["1/3 measure"]
