from pathlib import Path

import pytest

from obs_autocrop.app.errors import ConfigError
from obs_autocrop.app.settings import AppConfig, CropMode

MINIMAL = {
    "target": {"source_name": "Cam"},
    "camera": {"by_id": "usb-cam-video-index0"},
}


def cfg(**sections):
    d = {k: dict(v) for k, v in MINIMAL.items()}
    for k, v in sections.items():
        d[k] = {**d.get(k, {}), **v} if isinstance(v, dict) else v
    return d


def test_minimal_defaults():
    c = AppConfig.from_dict(cfg())
    assert c.mode == CropMode.BBOX
    assert c.target.filter_name == "Crop/Pad"
    assert c.camera.identity.kind == "by-id"
    assert c.camera.format.as_dict() == {"width": 3840, "height": 2160, "fourcc": "MJPG", "fps": 30.0}
    assert c.obs.websocket.port == 4455 and c.obs.launch_cmd == ("obs",)
    assert c.markers.ids == (0, 1, 2, 3)
    assert c.measure.adaptive_win_max == 103
    assert c.perspective.aspect_source == "markers" and c.perspective.shader_path is None
    assert c.layout.enabled and c.layout.anchor == "top-left"
    assert (c.verify.tol, c.verify.scale_tol) == (1.0, 0.005)
    assert c.warnings == ()


def test_repo_config_example_loads_after_filling_camera(tmp_path):
    text = (Path(__file__).parent.parent / "config.example.toml").read_text()
    text = text.replace('by_id = ""', 'by_id = "usb-cam-video-index0"', 1)
    p = tmp_path / "config.toml"
    p.write_text(text)
    c = AppConfig.load(p)
    assert c.warnings == ()  # 例のキーはすべて知っている
    assert c.perspective.shader_path == tmp_path / "shaders/perspective.shader"  # 設定ファイルの場所が基準


def test_perspective_mode_and_target_mm():
    c = AppConfig.from_dict(cfg(perspective={"enabled": True, "target_mm": [250, 174], "outside": "black"}))
    assert c.mode == CropMode.PERSPECTIVE
    assert c.perspective.target_mm == (250.0, 174.0)
    assert c.perspective.outside_black


def test_controls_keep_order():
    c = AppConfig.from_dict(cfg(camera={"by_id": "x", "controls": {"focus_automatic_continuous": 0,
                                                                   "focus_absolute": 400}}))
    assert c.camera.controls == (("focus_automatic_continuous", 0), ("focus_absolute", 400))
    assert c.camera.controls_dict == {"focus_automatic_continuous": 0, "focus_absolute": 400}


def test_password_not_in_repr():
    c = AppConfig.from_dict(cfg(obs={"websocket": {"password": "secret"}}))
    assert "secret" not in repr(c.obs.websocket)
    assert c.obs.websocket.password == "secret"


def test_unknown_keys_are_warnings():
    c = AppConfig.from_dict(cfg(layout={"anchr": "top-left"}, extra={"x": 1}))
    assert any("anchr" in w for w in c.warnings)
    assert any("[extra]" in w for w in c.warnings)


@pytest.mark.parametrize("sections, match", [
    ({"target": {"source_name": ""}}, r"\[target\]"),
    ({"camera": {"by_id": ""}}, r"\[camera\]"),
    ({"layout": {"anchor": "middle"}}, r"\[layout\] anchor"),
    ({"perspective": {"aspect_source": "target_mm"}}, "target_mm を指定"),
    ({"perspective": {"target_mm": [250]}}, r"target_mm"),
    ({"perspective": {"enabled": "yes"}}, r"\[perspective\] enabled"),
    ({"markers": {"ids": [0, 1, 2, 2]}}, r"\[markers\] ids"),
    ({"measure": {"min_valid": 20, "measure_frames": 10}}, "min_valid"),
    ({"obs": {"websocket": {"port": True}}}, r"\[obs.websocket\] port"),
    ({"camera": {"by_id": "x", "format": {"fourcc": "MJPEG"}}}, "fourcc"),
    ({"camera": {"by_id": "x", "device_id_mode": "auto"}}, "device_id_mode"),
    ({"verify": {"tol": -1}}, r"\[verify\] tol"),
])
def test_errors_name_the_key(sections, match):
    with pytest.raises(ConfigError, match=match):
        AppConfig.from_dict(cfg(**sections))


def test_load_missing_file_and_bad_toml(tmp_path):
    with pytest.raises(ConfigError, match="ありません"):
        AppConfig.load(tmp_path / "nope.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("[target\nsource_name = 1")
    with pytest.raises(ConfigError, match="TOML"):
        AppConfig.load(bad)


def test_float_accepts_int_but_int_rejects_bool():
    c = AppConfig.from_dict(cfg(verify={"tol": 2}))
    assert c.verify.tol == 2.0 and isinstance(c.verify.tol, float)
