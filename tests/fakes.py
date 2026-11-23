"""テスト用の偽物（docs/DESIGN_phase2.md 7章）。OBS・カメラ・OS を使わずに app/ と cli/ を動かす。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from obs_autocrop.models import CameraInfo, CameraNotFound, ResolvedCamera
from obs_autocrop.obsctl.shader_filter import load_shader
from obs_autocrop.obsctl.ws_client import FilterInfo, SceneItemRef
from obs_autocrop.platforms import Platform
from obs_autocrop.platforms.linux.app_paths import LinuxAppPaths
from obs_autocrop.platforms.linux.v4l2_source import V4L2SourceAdapter
from obs_autocrop.vision.homography import matrix_settings

CAM = "Video Capture Device (V4L2)"


class FakeObs:
    """ObsWs の偽物。フィルタ・シーンアイテム・出力の状態を持つ。"""

    def __init__(self, source=CAM, size=(3840, 2160), canvas=(3840, 2160), studio=True,
                 perspective_matrix=None, crop=None):
        self.source, self.raw_size, self.canvas, self.studio = source, size, canvas, studio
        self.filters: list[dict] = []
        if perspective_matrix is not None:
            self.filters.append(dict(name="Perspective", kind="shader_filter", enabled=True,
                                     settings={"shader_text": load_shader(),
                                               **matrix_settings(np.asarray(perspective_matrix, float))}))
        self.filters.append(dict(name="Crop/Pad", kind="crop_filter", enabled=True,
                                 settings=crop or {"relative": False, "left": 760, "top": 64, "cx": 2110, "cy": 1630}))
        self.filters.append(dict(name="Color Correction", kind="color_filter_v2", enabled=True, settings={}))
        self.transform = {"alignment": 5, "positionX": 3318.0, "positionY": 2160.0,
                          "scaleX": -1.3251185, "scaleY": -1.3251533, "rotation": 0.0,
                          "boundsType": "OBS_BOUNDS_NONE", "cropLeft": 0, "cropRight": 0, "cropTop": 0,
                          "cropBottom": 0}
        self.recording = self.streaming = False
        self.calls: list[tuple] = []

    # context manager（ObsWs と同じ）
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append(("disconnect",))

    def _get(self, name):
        return next(f for f in self.filters if f["name"] == name)

    def version(self):
        return {"obsVersion": "32.2.0", "obsWebSocketVersion": "5.7.4"}

    def studio_mode(self):
        return self.studio

    def canvas_size(self):
        return self.canvas

    def list_filters(self, source):
        return [FilterInfo(i, f["name"], f["kind"], f["enabled"], dict(f["settings"]))
                for i, f in enumerate(self.filters)]

    def get_filter(self, source, name):
        i, f = next((i, f) for i, f in enumerate(self.filters) if f["name"] == name)
        return FilterInfo(i, name, f["kind"], f["enabled"], dict(f["settings"]))

    def get_source_size(self, source):
        w, h = self.raw_size
        crop = self._get("Crop/Pad")
        if crop["enabled"]:
            c = crop["settings"]
            if c.get("relative", True):
                return (w - c.get("left", 0) - c.get("right", 0), h - c.get("top", 0) - c.get("bottom", 0))
            return (c["cx"], c["cy"])
        return (w, h)

    def find_scene_item(self, source):
        return SceneItemRef("Scene", 1)

    def get_item_transform(self, ref):
        w, h = self.get_source_size(self.source)
        return {**self.transform, "sourceWidth": float(w), "sourceHeight": float(h)}

    def output_stats(self):
        return {"rec_active": self.recording, "stream_active": self.streaming}


@dataclass
class FakeLocator:
    cameras: list[CameraInfo] = field(default_factory=lambda: [CameraInfo(
        node="/dev/video0", name="Webcam AC410", vendor_id="f326", product_id="1306", serial="SN1",
        by_id=("/dev/v4l/by-id/usb-cam-video-index0",),
        by_path=("/dev/v4l/by-path/pci-0000:09:00.3-usb-0:2:1.0-video-index0",))])

    def list_cameras(self):
        return list(self.cameras)

    def resolve(self, identity):
        for c in self.cameras:
            if identity.kind == "by-id" and any(l.endswith(identity.value) for l in c.by_id):
                return ResolvedCamera(c.node, c.by_id[0], c)
        raise CameraNotFound(identity, self.cameras)

    def config_snippet(self, camera):
        return f"[camera]\nby_id = \"{camera.by_id[0].rsplit('/', 1)[-1]}\""


@dataclass
class FakeControls:
    values: dict = field(default_factory=lambda: {
        "zoom_absolute": {"type": "int", "min": 0, "max": 100, "default": 0, "value": 0, "inactive": False},
        "focus_automatic_continuous": {"type": "bool", "default": 1, "value": 1, "inactive": False},
    })

    def list_controls(self, node):
        return self.values

    def get(self, node, names):
        return {n: self.values[n]["value"] for n in names if n in self.values}

    def set(self, node, values):
        for k, v in values.items():
            self.values[k]["value"] = v


@dataclass
class FakeObsPaths:
    collection: Path
    config_root: Path = Path("/nonexistent")

    def websocket_config(self):
        return {"enabled": True, "port": 4455, "auth_required": True, "password": "pw"}

    def scenes_dir(self):
        return self.collection.parent

    def current_collection(self):
        return ("Untitled", self.collection.name)

    def collection_path(self, name=None):
        return self.collection


@dataclass
class FakeProcess:
    running: bool = False

    def is_running(self):
        return self.running


def fake_platform(tmp_path: Path, collection: Path | None = None, running: bool = False) -> Platform:
    return Platform(camera_locator=FakeLocator(), obs_paths=FakeObsPaths(collection or tmp_path / "scene.json"),
                    obs_process=FakeProcess(running), source_adapter=V4L2SourceAdapter(),
                    capture_backend=None, camera_controls=FakeControls(),
                    app_paths=LinuxAppPaths(tmp_path / "state"))


CONFIG_TOML = """
[target]
source_name = "Video Capture Device (V4L2)"
[camera]
by_id = "usb-cam-video-index0"
[camera.controls]
zoom_absolute = 0
[perspective]
enabled = true
"""


def write_config(tmp_path: Path, text: str = CONFIG_TOML) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(text)
    return p
