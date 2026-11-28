"""テスト用の偽物（docs/DESIGN_phase2.md 7章）。OBS・カメラ・OS を使わずに app/ と cli/ を動かす。"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from obs_autocrop.models import CameraInfo, CameraNotFound, ResolvedCamera
from obs_autocrop.obsctl.shader_filter import load_shader
from obs_autocrop.obsctl.ws_client import FilterInfo, SceneItemRef
from obs_autocrop.platforms import Platform
from obs_autocrop.platforms.linux.app_paths import LinuxAppPaths
from obs_autocrop.platforms.linux.v4l2_source import V4L2SourceAdapter
from obs_autocrop.vision.homography import MATRIX_KEYS, matrix_settings, warp_like_shader

CAM = "Video Capture Device (V4L2)"


class FakeObs:
    """ObsWs の偽物。フィルタ・シーンアイテム・出力の状態を持つ。"""

    def __init__(self, source=CAM, size=(3840, 2160), canvas=(3840, 2160), studio=True,
                 perspective_matrix=None, crop=None, frame=None, device_id="/dev/video0"):
        """frame: カメラの映像（BGR）。screenshot は射影補正とクロップを適用した画像を返す。"""
        self.source, self.raw_size, self.canvas, self.studio = source, size, canvas, studio
        self.frame, self.device_id = frame, device_id
        self.transitions = 0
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


    # ---- 2-3: 変更系（FakeObs の状態を変える）

    def get_input_settings(self, source):
        return {"inputSettings": {"device_id": self.device_id}}

    def set_filter_settings(self, source, name, settings, overlay=True):
        f = self._get(name)
        f["settings"] = {**f["settings"], **settings} if overlay else dict(settings)
        self.calls.append(("settings", name))

    def set_filter_enabled(self, source, name, enabled):
        self._get(name)["enabled"] = enabled
        self.calls.append(("enabled", name, enabled))

    def set_crop(self, source, name, rect):
        self.set_filter_settings(source, name, rect.to_filter_settings())

    def create_filter(self, source, name, kind, settings=None):
        self.filters.append(dict(name=name, kind=kind, enabled=True, settings=dict(settings or {})))

    def set_filter_index(self, source, name, index):
        f = self._get(name)
        self.filters.remove(f)
        self.filters.insert(index, f)

    def remove_filter(self, source, name):
        self.filters = [f for f in self.filters if f["name"] != name]

    def set_item_transform(self, ref, transform):
        self.transform.update(transform)

    def trigger_studio_transition(self):
        self.transitions += 1

    def wait_source_size(self, source, timeout=15):
        return self.get_source_size(source)

    def disconnect(self):
        self.calls.append(("disconnect",))

    def render(self) -> np.ndarray:
        """フィルタを適用したソースの映像（BGR）。"""
        img = self.frame
        p = next((f for f in self.filters if f["name"] == "Perspective"), None)
        if p is not None and p["enabled"]:
            m = np.array([p["settings"][k] for k in MATRIX_KEYS], float).reshape(3, 3)
            img, _ = warp_like_shader(img, m)
        c = self._get("Crop/Pad")
        if c["enabled"]:
            x, y = c["settings"].get("left", 0), c["settings"].get("top", 0)
            w, h = self.get_source_size(self.source)
            img = img[y:y + h, x:x + w]
        return img

    def screenshot(self, source, width=None, fmt="png"):
        rgb = cv2.cvtColor(self.render(), cv2.COLOR_BGR2RGB)
        buf = io.BytesIO()
        Image.fromarray(rgb).save(buf, format="PNG")
        return buf.getvalue()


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


class SameNodeAdapter(V4L2SourceAdapter):
    """same_device を文字列の比較にする（テストでは /dev/video0 の実体がない）。"""

    def same_device(self, device_ref, node):
        return device_ref == node


@dataclass
class FakeProcess:
    running: bool = False
    launched: list = field(default_factory=list)

    def is_running(self):
        return self.running

    def launch(self, collection=None, scene=None, extra_args=(), log_path=None):
        self.launched.append((collection, scene, tuple(extra_args), log_path))
        self.running = True
        return object()


def fake_platform(tmp_path: Path, collection: Path | None = None, running: bool = False, frame=None) -> Platform:
    return Platform(camera_locator=FakeLocator(), obs_paths=FakeObsPaths(collection or tmp_path / "scene.json"),
                    obs_process=FakeProcess(running), source_adapter=SameNodeAdapter(),
                    capture_backend=FakeCaptureBackend(frame) if frame is not None else None,
                    camera_controls=FakeControls(),
                    app_paths=LinuxAppPaths(tmp_path / "state"))


CONFIG_TOML = """
[target]
source_name = "Video Capture Device (V4L2)"
[camera]
by_id = "usb-cam-video-index0"
[camera.format]
width = 1920
height = 1080
[camera.controls]
zoom_absolute = 0
[measure]
warmup_frames = 0
measure_frames = 3
min_valid = 1
[perspective]
enabled = true
[layout]
anchor = "top-center"
"""


def write_config(tmp_path: Path, text: str = CONFIG_TOML) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(text)
    return p

class FakeCap:
    def __init__(self, frame, fourcc="MJPG"):
        h, w = frame.shape[:2]
        self.frame = frame
        self.props = {cv2.CAP_PROP_FRAME_WIDTH: w, cv2.CAP_PROP_FRAME_HEIGHT: h,
                      cv2.CAP_PROP_FOURCC: float(cv2.VideoWriter_fourcc(*fourcc))}

    def isOpened(self):
        return True

    def set(self, k, v):
        return True

    def get(self, k):
        return self.props.get(k, 0.0)

    def read(self):
        return True, self.frame.copy()

    def grab(self):
        time.sleep(1 / 30)         # 実機の 30fps 程度（プレビューのループが空回りしないように）
        return True

    def retrieve(self):
        return True, self.frame.copy()

    def release(self):
        self.released = True


@dataclass
class FakeCaptureBackend:
    frame: np.ndarray
    opened: int = 0

    def open(self, node):
        self.opened += 1
        return FakeCap(self.frame)


FRAME_ARGS = {"name": "keystone", "target_mm": (600, 340), "noise": 2.0}


def synthetic_frame(name="keystone", target_mm=(600, 340), noise=2.0):
    """射影で歪ませた対象面とマーカーの合成画像（1920×1080、test_homography と同じ）。"""
    from test_homography import TRAPEZOIDS, make_plane, project
    plane, pc = make_plane(target_mm=target_mm)
    return project(plane, pc, np.array(TRAPEZOIDS[name], float), noise=noise)
