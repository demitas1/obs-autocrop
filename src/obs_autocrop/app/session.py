"""対象ソース（カメラ）に対する OBS の操作（docs/DESIGN_phase2.md 3.3）。

接続と状態の取得（2-2）、整合チェック・スナップショットと復元・射影補正とクロップと配置の設定・
確認用の撮影（2-3）。サービスは ObsWs を直接使わず ObsSession を通す（テストでは ObsWs を偽物に差し替える）。
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass, field

import cv2
import numpy as np
from PIL import Image

from obs_autocrop.app.errors import ConfigError, ObsNotRunning, ObsTimeout
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import Snapshot, now_iso
from obs_autocrop.models import CropRect
from obs_autocrop.obsctl.layout import Box, LayoutUnsupported, item_box, plan_layout

TRANSFORM_KEYS = ("alignment", "positionX", "positionY", "scaleX", "scaleY")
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
    item_flip: tuple[bool, bool] | None = None   # シーンアイテムの反転（scale の符号。左右, 上下）

    @property
    def layout_matches(self) -> bool | None:
        if self.item_box is None or self.layout_box is None:
            return None
        a, b = self.item_box, self.layout_box
        return all(abs(x - y) < 0.5 for x, y in zip((a.x0, a.y0, a.x1, a.y1), (b.x0, b.y0, b.x1, b.y1)))


@dataclass
class LayoutResult:
    box: Box
    studio_mode: bool
    transitioned: bool


class ObsSession:
    def __init__(self, cfg: AppConfig, ws: ObsWs, shader_text: str | None = None,
                 source_adapter=None, settle_s: float = 0.5):
        """source_adapter: device_id の比較に使う（Platform.source_adapter）。settle_s: 設定変更の反映待ち（E1）。"""
        self.cfg, self.ws = cfg, ws
        self._shader_text = shader_text
        self._perspective: PerspectiveFilter | None = None
        self.source_adapter = source_adapter
        self.settle_s = settle_s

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
        ibox = lbox = flip = None
        note = ""
        try:
            ref = self.ws.find_scene_item(self.source)
            t = self.ws.get_item_transform(ref)
            flip = (float(t["scaleX"]) < 0, float(t["scaleY"]) < 0)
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
                         ibox, note, lbox, bool(out.get("rec_active")), bool(out.get("stream_active")), notes,
                         flip)

    # ------------------------------------------------------------ 2-3: 整合チェック・スナップショット

    def _has_perspective(self) -> bool:
        return any(f.name == self.cfg.perspective.filter_name for f in self.ws.list_filters(self.source))

    def output_active(self) -> bool:
        out = self.ws.output_stats()
        return bool(out.get("rec_active") or out.get("stream_active"))

    def raw_size(self) -> tuple[int, int]:
        """素のサイズ。射影補正はサイズを変えないので、Crop/Pad だけを一瞬無効にして取得する（出力に一瞬映る）。"""
        crop = self.ws.get_filter(self.source, self.crop_name)
        if not crop.enabled:
            return tuple(self.ws.get_source_size(self.source))
        self.ws.set_filter_enabled(self.source, self.crop_name, False)
        try:
            time.sleep(self.settle_s)
            return tuple(self.ws.get_source_size(self.source))
        finally:
            self.ws.set_filter_enabled(self.source, self.crop_name, True)

    def check_consistency(self, frame_size: tuple[int, int], node: str | None, mode: CropMode) -> list[str]:
        """PLAN.md 9.2 の整合チェック。問題の一覧を返す（空なら OK）。"""
        filters = self.ws.list_filters(self.source)
        pname = self.cfg.perspective.filter_name
        has_p = any(f.name == pname for f in filters)
        if mode == CropMode.PERSPECTIVE:
            problems = check_filter_order(filters, self.crop_name, pname)
            if has_p:
                st = self.perspective.status()
                if not st.up_to_date:
                    problems.append(f"{pname!r} のシェーダーの版が {st.version}（期待 {st.expected_version}）。"
                                    "perspective reinstall で作り直してください")
                if st.last_error:
                    problems.append(f"{pname!r} のシェーダーにエラーがあります: {st.last_error.strip()}")
            else:
                problems.append("perspective install で射影補正のフィルタを追加してください")
        else:
            # 補正なし: 射影補正のフィルタがあれば適用時に無効にするので、前段に許す
            problems = check_filter_order(filters, self.crop_name, pname if has_p else None)
        if node and self.source_adapter is not None:
            dev = self.ws.get_input_settings(self.source)["inputSettings"].get("device_id")
            if not self.source_adapter.same_device(dev, node):
                problems.append(f"ソースの device_id {dev!r} が計測したカメラ {node} と一致しません")
        if any(f.name == self.crop_name for f in filters):   # ない場合は順序のチェックが報告している
            raw = self.raw_size()
            if tuple(raw) != tuple(frame_size):
                problems.append(f"ソースの素のサイズ {raw[0]}×{raw[1]} が計測時の {frame_size[0]}×{frame_size[1]} と"
                                "一致しません")
        return problems

    def snapshot(self) -> Snapshot:
        crop = self.ws.get_filter(self.source, self.crop_name)
        persp = None
        if self._has_perspective():
            st = self.perspective.status()
            persp = {"name": self.cfg.perspective.filter_name, "enabled": st.enabled, "matrix": st.matrix}
        item = None
        try:
            ref = self.ws.find_scene_item(self.source)
            t = self.ws.get_item_transform(ref)
            item = {"scene": ref.scene, "item_id": ref.item_id, "transform": {k: t[k] for k in TRANSFORM_KEYS}}
        except LookupError:
            pass
        return Snapshot(now_iso(), self.source, {"name": self.crop_name, "enabled": crop.enabled,
                                                 "settings": crop.settings}, persp, item)

    def restore(self, snap: Snapshot) -> list[str]:
        """スナップショットの状態に戻す。戻した項目の説明を返す。"""
        done = []
        if snap.perspective is not None:
            if self._has_perspective():
                if snap.perspective.get("matrix") is not None:
                    self.perspective.set_matrix(snap.perspective["matrix"])
                self.perspective.set_enabled(bool(snap.perspective.get("enabled")))
                done.append(f"射影補正（{'有効' if snap.perspective.get('enabled') else '無効'}）")
            else:
                done.append("射影補正のフィルタがないため戻せません（perspective install で追加できます）")
        elif self._has_perspective():
            self.perspective.set_enabled(False)   # スナップショットの後で追加された: 無効にする（削除はしない）
            done.append("射影補正（スナップショット時はなかったため無効化）")
        c = snap.crop
        # overlay=False で丸ごと置き換える（relative 形式に戻す場合に cx/cy が残らないように。E1）
        self.ws.set_filter_settings(self.source, c["name"], c["settings"], overlay=False)
        self.ws.set_filter_enabled(self.source, c["name"], bool(c["enabled"]))
        done.append("クロップ")
        if snap.item is not None:
            from obs_autocrop.obsctl.ws_client import SceneItemRef
            self.ws.set_item_transform(SceneItemRef(snap.item["scene"], snap.item["item_id"]), snap.item["transform"])
            done.append("シーンアイテムの配置（Studio モードではプレビューのみ）")
        return done

    # ------------------------------------------------------------ 2-3: 適用

    def set_perspective(self, matrix) -> None:
        """行列を設定して有効にする。None なら射影補正を無効にする（フィルタがなければ何もしない）。"""
        if matrix is None:
            if self._has_perspective():
                self.perspective.set_enabled(False)
            return
        self.perspective.require_ready()
        self.perspective.set_matrix(np.asarray(matrix, float))
        self.perspective.set_enabled(True)

    def set_crop(self, rect: CropRect) -> tuple[int, int]:
        """Crop/Pad に rect を設定して有効にし、反映後のソースサイズを返す。"""
        self.ws.set_crop(self.source, self.crop_name, rect)
        self.ws.set_filter_enabled(self.source, self.crop_name, True)
        time.sleep(self.settle_s)
        return tuple(self.ws.get_source_size(self.source))

    def layout(self, anchor: str | None = None, transition: bool = False) -> LayoutResult:
        """シーンアイテムを自動配置する（14章）。transition=True かつ Studio モードならトランジションも行う。"""
        ref = self.ws.find_scene_item(self.source)
        t = self.ws.get_item_transform(ref)
        new, box = plan_layout(t, self.ws.canvas_size(), anchor or self.cfg.layout.anchor)
        self.ws.set_item_transform(ref, new)
        studio = self.ws.studio_mode()
        done = False
        if studio and transition:
            self.ws.trigger_studio_transition()
            done = True
        return LayoutResult(box, studio, done)

    def capture_full(self) -> np.ndarray:
        """Crop/Pad を一時的に無効にした原寸のスクリーンショット（BGR）。射影補正はかかったまま（verify 用）。"""
        crop = self.ws.get_filter(self.source, self.crop_name)
        self.ws.set_filter_enabled(self.source, self.crop_name, False)
        try:
            time.sleep(self.settle_s)
            png = self.ws.screenshot(self.source)
        finally:
            self.ws.set_filter_enabled(self.source, self.crop_name, crop.enabled)
        rgb = np.array(Image.open(io.BytesIO(png)).convert("RGB"))
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
