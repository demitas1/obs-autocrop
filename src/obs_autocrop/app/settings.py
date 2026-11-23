"""config.toml を型付きで読む（docs/DESIGN_phase2.md 3.1、PLAN.md 付録B）。

- AppConfig.load(path) が唯一の入口。各サービスは辞書を直接読まず AppConfig を受け取る。
- 未指定の項目は既定値。型や値の誤りは ConfigError（どのセクションのどのキーかを示す）。
- 知らないキーは warnings に入れる（打ち間違いの検出）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from obs_autocrop.app.errors import ConfigError
from obs_autocrop.config import DEFAULT_CONFIG_PATH, camera_identities, load_config
from obs_autocrop.models import CameraIdentity
from obs_autocrop.obsctl.layout import ANCHORS


class CropMode(str, Enum):
    BBOX = "bbox"                # 補正なし: マーカーの外接矩形でクロップ
    PERSPECTIVE = "perspective"  # 台形補正: 射影補正のあと R でクロップ


DEVICE_ID_MODES = ("resolved", "link", "none")
ASPECT_SOURCES = ("markers", "target_mm")
OUTSIDE = ("transparent", "black")


# ---------------------------------------------------------------- 読み取りの補助

class _Section:
    """1 つのセクションの値を型を確かめながら取り出す。使ったキーを記録し、残りを未知のキーとする。"""

    def __init__(self, name: str, data: Any):
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ConfigError(f"[{name}] はテーブルにしてください")
        self.name, self.data, self.used = name, data, set()

    def _err(self, key: str, msg: str) -> ConfigError:
        return ConfigError(f"[{self.name}] {key}: {msg}")

    def get(self, key: str, default, types: type | tuple, *, choices=None, min_value=None):
        self.used.add(key)
        if key not in self.data:
            return default
        v = self.data[key]
        if types is float and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if isinstance(v, bool) and types in (int, float):
            raise self._err(key, f"数値を指定してください（{v!r}）")
        if not isinstance(v, types):
            names = types.__name__ if isinstance(types, type) else "/".join(t.__name__ for t in types)
            raise self._err(key, f"{names} を指定してください（{v!r}）")
        if choices is not None and v not in choices:
            raise self._err(key, f"{' | '.join(map(str, choices))} のいずれかにしてください（{v!r}）")
        if min_value is not None and v < min_value:
            raise self._err(key, f"{min_value} 以上にしてください（{v!r}）")
        return v

    def sub(self, key: str) -> "_Section":
        self.used.add(key)
        return _Section(f"{self.name}.{key}", self.data.get(key))

    def unknown(self) -> list[str]:
        return [f"[{self.name}] {k}" for k in self.data if k not in self.used]


# ---------------------------------------------------------------- セクション

@dataclass(frozen=True)
class WebsocketConfig:
    host: str = "localhost"
    port: int = 4455
    password: str = ""   # 空なら OBS の plugin_config から読む（PLAN.md 4.1）

    def __repr__(self) -> str:  # パスワードを出さない
        return f"WebsocketConfig(host={self.host!r}, port={self.port}, password={'***' if self.password else ''!r})"


@dataclass(frozen=True)
class ObsConfig:
    flavor: str = "native"
    config_dir: str = ""
    launch_cmd: tuple[str, ...] = ("obs",)
    extra_args: tuple[str, ...] = ()
    collection: str = ""
    scene: str = ""
    ready_timeout_s: float = 30.0
    websocket: WebsocketConfig = field(default_factory=WebsocketConfig)


@dataclass(frozen=True)
class TargetConfig:
    source_name: str
    source_uuid: str = ""
    filter_name: str = "Crop/Pad"


@dataclass(frozen=True)
class FormatConfig:
    width: int = 3840
    height: int = 2160
    fourcc: str = "MJPG"
    fps: float | None = 30.0

    def as_dict(self) -> dict:
        return {"width": self.width, "height": self.height, "fourcc": self.fourcc, "fps": self.fps}


@dataclass(frozen=True)
class CameraConfig:
    identities: tuple[CameraIdentity, ...]   # 優先度順（by-id → by-path → usb）
    device_id_mode: str = "resolved"
    format: FormatConfig = field(default_factory=FormatConfig)
    controls: tuple[tuple[str, int], ...] = ()   # 書いた順に設定する（自動系を先に）

    @property
    def identity(self) -> CameraIdentity:
        return self.identities[0]

    @property
    def controls_dict(self) -> dict[str, int]:
        return dict(self.controls)


@dataclass(frozen=True)
class MarkersConfig:
    dictionary: str = "DICT_4X4_50"
    ids: tuple[int, ...] = (0, 1, 2, 3)
    target_px: int = 50
    quiet_zone_cells: int = 2


@dataclass(frozen=True)
class MeasureConfig:
    warmup_frames: int = 30
    measure_frames: int = 10
    min_valid: int = 5
    margin_px: int = 0
    skew_tol_ratio: float = 0.01
    adaptive_win_max: int = 103
    adaptive_win_step: int = 10


@dataclass(frozen=True)
class PerspectiveConfig:
    enabled: bool = False
    filter_name: str = "Perspective"
    shader_path: Path | None = None          # None ならリポジトリの shaders/perspective.shader
    aspect_source: str = "markers"
    target_mm: tuple[float, float] | None = None
    aspect_verify: bool = True
    aspect_verify_tol: float = 0.01
    aspect_residual_warn: float = 0.01
    outside: str = "transparent"
    max_skew_warn_deg: float = 25.0

    @property
    def outside_black(self) -> bool:
        return self.outside == "black"


@dataclass(frozen=True)
class LayoutConfig:
    enabled: bool = True
    anchor: str = "top-left"


@dataclass(frozen=True)
class VerifyConfig:
    tol: float = 1.0          # 四隅の許容差（px）。これ以内なら OK
    scale_tol: float = 0.005  # 一様な倍率差の許容（オートフォーカス。docs/DESIGN_phase2.md 6.1）
    residual_tol: float = 2.0  # 倍率差を除いた残差の許容（px）。OK_SCALED の条件


@dataclass(frozen=True)
class AppConfig:
    path: Path | None
    raw: dict                 # get_platform() など、辞書を受け取る既存の関数に渡す
    obs: ObsConfig
    target: TargetConfig
    camera: CameraConfig
    markers: MarkersConfig
    measure: MeasureConfig
    perspective: PerspectiveConfig
    layout: LayoutConfig
    verify: VerifyConfig
    state_dir: str = ""       # [app] state_dir（空なら AppPaths の既定）
    warnings: tuple[str, ...] = ()

    @property
    def mode(self) -> CropMode:
        return CropMode.PERSPECTIVE if self.perspective.enabled else CropMode.BBOX

    # ------------------------------------------------------------ 読み込み

    @classmethod
    def load(cls, path: Path | str = DEFAULT_CONFIG_PATH) -> "AppConfig":
        path = Path(path)
        if not path.is_file():
            raise ConfigError(f"設定ファイルがありません: {path}（config.example.toml をコピーして作成してください）")
        try:
            raw = load_config(path)
        except Exception as e:  # tomllib.TOMLDecodeError など
            raise ConfigError(f"{path}: TOML を読めません: {e}") from e
        return cls.from_dict(raw, path=path)

    @classmethod
    def from_dict(cls, raw: dict, path: Path | None = None) -> "AppConfig":
        base_dir = path.resolve().parent if path else Path.cwd()
        sections = []

        def section(name: str) -> _Section:
            s = _Section(name, raw.get(name))
            sections.append(s)
            return s

        # [platform]
        plat = section("platform")
        flavor = plat.get("obs_flavor", "native", str, choices=("native", "flatpak"))

        # [obs] と [obs.websocket]
        o = section("obs")
        ws = o.sub("websocket")
        sections.append(ws)
        websocket = WebsocketConfig(ws.get("host", "localhost", str), ws.get("port", 4455, int, min_value=1),
                                    ws.get("password", "", str))
        launch_cmd = tuple(o.get("launch_cmd", ["obs"], list))
        extra_args = tuple(o.get("extra_args", [], list))
        for k, v in (("launch_cmd", launch_cmd), ("extra_args", extra_args)):
            if not all(isinstance(x, str) for x in v):
                raise ConfigError(f"[obs] {k}: 文字列の配列にしてください")
        if not launch_cmd:
            raise ConfigError("[obs] launch_cmd: 空にできません")
        obs = ObsConfig(flavor, o.get("config_dir", "", str), launch_cmd, extra_args,
                        o.get("collection", "", str), o.get("scene", "", str),
                        o.get("ready_timeout_s", 30.0, float, min_value=1), websocket)

        # [target]
        t = section("target")
        source_name = t.get("source_name", "", str)
        source_uuid = t.get("source_uuid", "", str)
        if not source_name and not source_uuid:
            raise ConfigError("[target] source_name（または source_uuid）を指定してください")
        target = TargetConfig(source_name, source_uuid, t.get("filter_name", "Crop/Pad", str))

        # [camera] と [camera.format]、[camera.controls]
        c = section("camera")
        for k in ("by_id", "by_path", "vendor_id", "product_id", "serial", "name"):
            c.get(k, "", str)
        identities = tuple(camera_identities(c.data))
        if not identities:
            raise ConfigError("[camera] by_id / by_path / vendor_id+product_id のいずれかを指定してください")
        cf = c.sub("format")
        sections.append(cf)
        fps = cf.get("fps", 30.0, float, min_value=0)
        fmt = FormatConfig(cf.get("width", 3840, int, min_value=1), cf.get("height", 2160, int, min_value=1),
                           cf.get("fourcc", "MJPG", str), fps or None)
        if len(fmt.fourcc) != 4:
            raise ConfigError(f"[camera.format] fourcc: 4 文字にしてください（{fmt.fourcc!r}）")
        cc = c.sub("controls")
        sections.append(cc)
        controls = tuple((k, cc.get(k, 0, int)) for k in list(cc.data))
        camera = CameraConfig(identities, c.get("device_id_mode", "resolved", str, choices=DEVICE_ID_MODES),
                              fmt, controls)

        # [markers]
        m = section("markers")
        ids = tuple(m.get("ids", [0, 1, 2, 3], list))
        if len(ids) != 4 or len(set(ids)) != 4 or not all(isinstance(i, int) and i >= 0 for i in ids):
            raise ConfigError(f"[markers] ids: 異なる 4 つの 0 以上の整数にしてください（{list(ids)}）")
        markers = MarkersConfig(m.get("dictionary", "DICT_4X4_50", str), ids,
                                m.get("target_px", 50, int, min_value=1), m.get("quiet_zone_cells", 2, int, min_value=1))

        # [measure]
        me = section("measure")
        measure = MeasureConfig(
            me.get("warmup_frames", 30, int, min_value=0), me.get("measure_frames", 10, int, min_value=1),
            me.get("min_valid", 5, int, min_value=1), me.get("margin_px", 0, int, min_value=0),
            me.get("skew_tol_ratio", 0.01, float, min_value=0), me.get("adaptive_win_max", 103, int, min_value=3),
            me.get("adaptive_win_step", 10, int, min_value=1))
        if measure.min_valid > measure.measure_frames:
            raise ConfigError(f"[measure] min_valid（{measure.min_valid}）は measure_frames（{measure.measure_frames}）"
                              "以下にしてください")

        # [perspective]
        p = section("perspective")
        shader = p.get("shader_path", "", str)
        shader_path = (base_dir / shader if not Path(shader).is_absolute() else Path(shader)) if shader else None
        tmm = p.get("target_mm", None, list)
        if tmm is not None:
            if len(tmm) != 2 or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
                                        for v in tmm):
                raise ConfigError(f"[perspective] target_mm: 正の数 2 つ [幅, 高さ] にしてください（{tmm}）")
            tmm = (float(tmm[0]), float(tmm[1]))
        persp = PerspectiveConfig(
            p.get("enabled", False, bool), p.get("filter_name", "Perspective", str), shader_path,
            p.get("aspect_source", "markers", str, choices=ASPECT_SOURCES), tmm,
            p.get("aspect_verify", True, bool), p.get("aspect_verify_tol", 0.01, float, min_value=0),
            p.get("aspect_residual_warn", 0.01, float, min_value=0), p.get("outside", "transparent", str, choices=OUTSIDE),
            p.get("max_skew_warn_deg", 25.0, float, min_value=0))
        if persp.aspect_source == "target_mm" and persp.target_mm is None:
            raise ConfigError("[perspective] aspect_source = \"target_mm\" のときは target_mm を指定してください")

        # [layout]、[verify]、[app]
        lay = section("layout")
        layout = LayoutConfig(lay.get("enabled", True, bool), lay.get("anchor", "top-left", str, choices=ANCHORS))
        v = section("verify")
        verify = VerifyConfig(v.get("tol", 1.0, float, min_value=0), v.get("scale_tol", 0.005, float, min_value=0),
                              v.get("residual_tol", 2.0, float, min_value=0))
        a = section("app")
        state_dir = a.get("state_dir", "", str)

        known = {"platform", "obs", "target", "camera", "markers", "measure", "perspective", "layout", "verify", "app"}
        warnings = [f"[{k}]（知らないセクション）" for k in raw if k not in known]
        for s in sections:
            warnings += [f"{u}（知らないキー）" for u in s.unknown()]
        return cls(path, raw, obs, target, camera, markers, measure, persp, layout, verify, state_dir, tuple(warnings))
