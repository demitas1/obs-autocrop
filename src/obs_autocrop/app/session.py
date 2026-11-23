"""対象ソース（カメラ）に対する OBS の操作（docs/DESIGN_phase2.md 3.3）。

段階 2-2 では接続と状態の取得（読み取りのみ）。適用・スナップショット・復元は段階 2-3 で加える。
サービスは ObsWs を直接使わず ObsSession を通す（テストでは ObsWs を偽物に差し替える）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from obs_autocrop.app.errors import ConfigError, ObsNotRunning, ObsTimeout
from obs_autocrop.app.settings import AppConfig
from obs_autocrop.models import CropRect
from obs_autocrop.obsctl.layout import Box, LayoutUnsupported, item_box, plan_layout
from obs_autocrop.obsctl.shader_filter import FilterStatus, PerspectiveFilter, check_filter_order, load_shader
from obs_autocrop.obsctl.ws_client import FilterInfo, ObsWs


def websocket_password(cfg: AppConfig, platform) -> str:
    """config.toml の password。空なら OBS の plugin_config/obs-websocket/config.json から読む（PLAN.md 4.1）。"""
    if cfg.obs.websocket.password:
        return cfg.obs.websocket.password
    try:
        wc = platform.obs_paths.websocket_config()
    except FileNotFoundError as e:
        raise ConfigError(f"obs-websocket の設定が見つかりません（{e.filename}）。OBS で websocket サーバーを"
                          "有効にするか、[obs.websocket] password を指定してください") from e
    if not wc.get("enabled"):
        raise ConfigError("obs-websocket が無効です（OBS: ツール → WebSocket サーバー設定）")
    return wc.get("password", "")


def connect(cfg: AppConfig, platform, *, wait: bool = False, timeout: float | None = None) -> ObsWs:
    """OBS に接続する。wait=True なら起動直後の NotReady などを timeout まで待つ（ObsWs.wait_ready）。"""
    if not platform.obs_process.is_running():
        raise ObsNotRunning("OBS が起動していません")
    ws = ObsWs(cfg.obs.websocket.host, cfg.obs.websocket.port, websocket_password(cfg, platform))
    try:
        if wait:
            ws.wait_ready(timeout=timeout or cfg.obs.ready_timeout_s)
        else:
            ws.connect()
    except (ConnectionError, OSError, TimeoutError) as e:
        raise ObsTimeout(f"OBS の websocket（{cfg.obs.websocket.host}:{cfg.obs.websocket.port}）に接続できません: {e}") from e
    return ws


def crop_from_filter(settings: dict, size: tuple[int, int]) -> CropRect:
    """Crop/Pad の設定からクロップ矩形を求める。size はフィルタ適用後のソースサイズ（E1）。"""
    left, top = int(settings.get("left", 0)), int(settings.get("top", 0))
    if settings.get("relative", True):
        return CropRect(left, top, size[0], size[1])
    return CropRect(left, top, int(settings.get("cx", size[0])), int(settings.get("cy", size[1])))


@dataclass
class ObsStatus:
    obs_version: str
    websocket_version: str
    studio_mode: bool
    canvas: tuple[int, int]
    source: str
    source_size: tuple[int, int]
    filters: list[FilterInfo]
    order_problems: list[str]
    crop: CropRect | None                 # Crop/Pad が有効なときのクロップ（ソース座標）
    crop_enabled: bool | None
    perspective: FilterStatus | None      # 射影補正のフィルタ（なければ None）
    perspective_identity: bool | None     # 行列が単位行列か
    item_box: Box | None                  # シーンアイテムのキャンバス上の表示範囲
    item_note: str = ""
    layout_box: Box | None = None         # [layout] anchor で配置した場合の表示範囲（比較用）
    recording: bool = False
    streaming: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def layout_matches(self) -> bool | None:
        if self.item_box is None or self.layout_box is None:
            return None
        a, b = self.item_box, self.layout_box
        return all(abs(x - y) < 0.5 for x, y in zip((a.x0, a.y0, a.x1, a.y1), (b.x0, b.y0, b.x1, b.y1)))


class ObsSession:
    def __init__(self, cfg: AppConfig, ws: ObsWs, shader_text: str | None = None):
        self.cfg, self.ws = cfg, ws
        self._shader_text = shader_text
        self._perspective: PerspectiveFilter | None = None

    @property
    def source(self) -> str:
        return self.cfg.target.source_name

    @property
    def crop_name(self) -> str:
        return self.cfg.target.filter_name

    @property
    def perspective(self) -> PerspectiveFilter:
        if self._perspective is None:
            text = self._shader_text if self._shader_text is not None else load_shader(self.cfg.perspective.shader_path)
            self._perspective = PerspectiveFilter(self.ws, self.source, self.cfg.perspective.filter_name, text)
        return self._perspective

    def status(self) -> ObsStatus:
        v = self.ws.version()
        filters = self.ws.list_filters(self.source)
        size = self.ws.get_source_size(self.source)
        pname = self.cfg.perspective.filter_name
        has_persp = any(f.name == pname for f in filters)
        order = check_filter_order(filters, self.crop_name, pname if has_persp else None)
        notes = []
        crop = crop_enabled = None
        cf = next((f for f in filters if f.name == self.crop_name), None)
        if cf is not None:
            crop_enabled = cf.enabled
            crop = crop_from_filter(cf.settings, size)
        pst = ident = None
        if has_persp:
            pst = self.perspective.status()
            if pst.matrix is not None:
                ident = bool(np.allclose(pst.matrix, np.eye(3), atol=1e-9))
        ibox = lbox = None
        note = ""
        try:
            ref = self.ws.find_scene_item(self.source)
            t = self.ws.get_item_transform(ref)
            ibox = item_box(t)
            canvas = self.ws.canvas_size()
            _, lbox = plan_layout(t, canvas, self.cfg.layout.anchor)
        except LayoutUnsupported as e:
            note = str(e)
            canvas = self.ws.canvas_size()
        except LookupError as e:
            note = str(e)
            canvas = self.ws.canvas_size()
        out = self.ws.output_stats()
        if self.cfg.mode.value == "perspective" and not has_persp:
            notes.append(f"台形補正が有効（[perspective] enabled）ですが、フィルタ {pname!r} がありません"
                         "（perspective install で追加）")
        if pst is not None and not pst.up_to_date:
            notes.append(f"シェーダーの版が {pst.version}（期待 {pst.expected_version}）。perspective reinstall で作り直す")
        if pst is not None and pst.last_error:
            notes.append(f"シェーダーのエラー: {pst.last_error.strip()}")
        return ObsStatus(v.get("obsVersion", ""), v.get("obsWebSocketVersion", ""), self.ws.studio_mode(),
                         canvas, self.source, size, filters, order, crop, crop_enabled, pst, ident,
                         ibox, note, lbox, bool(out.get("rec_active")), bool(out.get("stream_active")), notes)
