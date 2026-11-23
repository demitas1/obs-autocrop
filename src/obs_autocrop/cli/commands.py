"""サブコマンドの実装（引数 → app/ と既存の部品の呼び出し → render）。

段階 2-2: 読み取り専用のコマンド（devices、markers、obs inspect、obs status）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from obs_autocrop.app.errors import ConfigError
from obs_autocrop.app.session import ObsSession, connect, crop_from_filter
from obs_autocrop.app.settings import AppConfig
from obs_autocrop.app.store import StateStore
from obs_autocrop.cli import render
from obs_autocrop.cli.console import ConsoleInteraction
from obs_autocrop.models import CameraError
from obs_autocrop.obsctl.device_id import MODES, plan_device_id
from obs_autocrop.obsctl.scene_file import SceneCollection
from obs_autocrop.obsctl.shader_filter import check_filter_order, load_shader, shader_version
from obs_autocrop.obsctl.ws_client import FilterInfo
from obs_autocrop.platforms import get_platform
from obs_autocrop.vision.homography import MATRIX_KEYS


@dataclass
class Context:
    """コマンドが使うもの（設定・プラットフォーム・表示）。テストでは platform と connect を差し替える。"""

    config_path: Path
    ui: ConsoleInteraction
    verbose: bool = False
    platform_override: object | None = None
    connect_override: Callable | None = None
    _cfg: AppConfig | None = field(default=None, repr=False)
    _platform: object | None = field(default=None, repr=False)

    def cfg(self, required: bool = True) -> AppConfig | None:
        if self._cfg is None:
            if not required and not self.config_path.is_file():
                return None
            self._cfg = AppConfig.load(self.config_path)
            for w in self._cfg.warnings:
                self.ui.warn(f"config.toml: {w}")
        return self._cfg

    def platform(self):
        if self._platform is None:
            if self.platform_override is not None:
                self._platform = self.platform_override
            else:
                cfg = self.cfg(required=False)
                self._platform = get_platform(cfg.raw if cfg else {})
        return self._platform

    def store(self) -> StateStore:
        cfg = self.cfg(required=False)
        root = cfg.state_dir if cfg and cfg.state_dir else self.platform().app_paths.state_dir()
        return StateStore(root)

    def connect(self, wait: bool = False):
        cfg = self.cfg()
        if self.connect_override is not None:
            return self.connect_override(cfg)
        return connect(cfg, self.platform(), wait=wait)


# ---------------------------------------------------------------- devices

def devices_list(ctx: Context, args) -> int:
    plat = ctx.platform()
    cams = plat.camera_locator.list_cameras()
    cfg = ctx.cfg(required=False)
    matched = None
    if cfg:
        try:
            matched = plat.camera_locator.resolve(cfg.camera.identity).node
        except CameraError as e:
            ctx.ui.warn(f"config.toml の [camera]（{cfg.camera.identity.describe()}）に一致するカメラ: {e}")
    if not cams:
        ctx.ui.info("映像キャプチャ用のデバイスが見つかりません")
        return 0
    for c in cams:
        mark = "  ← config.toml の [camera] と一致" if c.node == matched else ""
        ctx.ui.info(f"{c.node}  {c.name}  {c.vendor_id}:{c.product_id}"
                    + (f"  serial={c.serial}" if c.serial else "") + mark)
        for link in c.by_id + c.by_path:
            ctx.ui.info(f"    {link}")
        if args.snippet:
            ctx.ui.info("\n" + plat.camera_locator.config_snippet(c) + "\n")
    return 0


def devices_controls(ctx: Context, args) -> int:
    plat = ctx.platform()
    cfg = ctx.cfg(required=args.node is None)
    node = args.node or plat.camera_locator.resolve(cfg.camera.identity).node
    want = cfg.camera.controls_dict if cfg else {}
    rows = []
    for name, info in plat.camera_controls.list_controls(node).items():
        rng = f"{info.get('min')}..{info.get('max')}" if "min" in info else ""
        w = want.get(name)
        mark = "" if w is None else (f"→ {w}" + ("" if w == info.get("value") else "（不一致）"))
        rows.append([name, info.get("type", ""), rng, str(info.get("default", "")), str(info.get("value", "")),
                     "無効" if info.get("inactive") else "", mark])
    ctx.ui.info(f"{node} のコントロール（[camera.controls] の値と比べる）")
    ctx.ui.info(render.table(rows, ["名前", "型", "範囲", "既定", "現在", "状態", "config.toml"]))
    missing = [k for k in want if k not in {r[0] for r in rows}]
    for k in missing:
        ctx.ui.warn(f"[camera.controls] {k} はこのカメラにありません")
    return 0


# ---------------------------------------------------------------- markers

def markers_generate(ctx: Context, args) -> int:
    from obs_autocrop.vision import markers as vmk

    cfg = ctx.cfg(required=False)
    mc = cfg.markers if cfg else None
    dictionary = vmk.get_dictionary(mc.dictionary if mc else "DICT_4X4_50")
    ids = list(mc.ids if mc else (0, 1, 2, 3))
    if args.size_mm:
        size = args.size_mm
    elif args.view:
        try:
            vw, vh = (float(v) for v in args.view.lower().split("x"))
        except ValueError as e:
            raise ConfigError(f"--view は 幅x高さ（mm）で指定してください: {args.view!r}") from e
        w, h = (cfg.camera.format.width, cfg.camera.format.height) if cfg else (3840, 2160)
        target = args.target_px or (mc.target_px if mc else 50)
        size = vmk.recommended_size_mm(vw, vh, w, h, target)
        ctx.ui.info(f"写る範囲 {vw:g}×{vh:g}mm を {w}×{h} で撮る場合、{target}px に写る大きさ: {size}mm"
                    "（これは最小の目安。大きいほどピンぼけや反射に強い）")
    else:
        raise ConfigError("--size-mm N か --view 幅x高さ（mm）を指定してください")
    spec = vmk.make_spec(dictionary, size, mc.quiet_zone_cells if mc else 2, args.dpi)
    out_dir = Path(args.out) if args.out else ctx.store().root / "markers"
    files = vmk.save_markers(out_dir, dictionary, ids, spec)
    ctx.ui.info(f"マーカー: 1 辺 {spec.actual_mm:.2f}mm（要求 {size}mm、{spec.dpi}dpi）、切り取り範囲 "
                f"{spec.tile_px * 25.4 / spec.dpi:.1f}mm")
    for k, p in files.items():
        ctx.ui.info(f"  {k}: {p}")
    ctx.ui.info("等倍（100%、ページに合わせない）で印刷し、ページ下の 50mm のスケールを定規で確認してください")
    return 0


# ---------------------------------------------------------------- obs

def obs_inspect(ctx: Context, args) -> int:
    """シーンコレクションのファイルを読んで表示する（OBS が起動していなくてよい）。"""
    cfg, plat = ctx.cfg(), ctx.platform()
    path = plat.obs_paths.collection_path(cfg.obs.collection or None)
    sc = SceneCollection.load(path)
    src = sc.find_source(cfg.target.source_name, cfg.target.source_uuid or None)
    running = plat.obs_process.is_running()
    ctx.ui.info(f"シーンコレクション: {sc.name}（{path}）")
    if running:
        ctx.ui.warn("OBS が起動中です。ファイルは OBS の終了時に保存されるため、表示は最新でない可能性があります"
                    "（起動中の状態は obs status）")
    cam = sc.get_camera_config(src, plat.source_adapter)
    ctx.ui.info(f"対象ソース: {src['name']!r}（{src['id']}、uuid {src.get('uuid')}）")
    ctx.ui.info(f"  device_id={cam.device_ref}  {cam.width}×{cam.height} {cam.fourcc} {cam.fps}fps"
                + (f"  未指定: {cam.unset_fields()}" if cam.unset_fields() else ""))
    filters = [FilterInfo(i, f["name"], f.get("versioned_id") or f["id"], f.get("enabled", True), f.get("settings", {}))
               for i, f in enumerate(src.get("filters", []))]
    ctx.ui.info("フィルタ:")
    ctx.ui.info(render.table([[str(f.index), f.name, f.kind, "有効" if f.enabled else "無効"] for f in filters]))
    pname = cfg.perspective.filter_name
    has_p = any(f.name == pname for f in filters)
    problems = check_filter_order(filters, cfg.target.filter_name, pname if has_p else None)
    ctx.ui.info(f"  順序のチェック: {'OK' if not problems else 'NG ' + '; '.join(problems)}")
    if has_p:
        ps = next(f.settings for f in filters if f.name == pname)
        repo = shader_version(load_shader(cfg.perspective.shader_path))
        m = [ps.get(k) for k in MATRIX_KEYS]
        ident = None if None in m else bool(np.allclose(np.reshape(m, (3, 3)), np.eye(3), atol=1e-9))
        ctx.ui.info(f"  射影補正: シェーダー {shader_version(ps.get('shader_text'))}（リポジトリ {repo}）  行列: "
                    + {True: "単位行列（素通し）", False: "補正中", None: "—"}[ident])
    crop = next((f for f in filters if f.name == cfg.target.filter_name), None)
    if crop is not None:
        c = crop.settings
        if c.get("relative", True):
            desc = (f"4 辺の削り量 left={c.get('left', 0)} top={c.get('top', 0)} right={c.get('right', 0)} "
                    f"bottom={c.get('bottom', 0)}")
        else:
            desc = render.rect(crop_from_filter(c, (0, 0)))
        ctx.ui.info(f"  クロップ: {desc}")
    ctx.ui.info("シーンアイテム:")
    for s in sc.data.get("sources", []) + sc.data.get("groups", []):
        if s.get("id") not in ("scene", "group"):
            continue
        for it in s.get("settings", {}).get("items", []):
            if it.get("name") == src["name"]:
                ctx.ui.info(f"  {s['name']!r} id={it.get('id')} pos=({it['pos']['x']:g}, {it['pos']['y']:g}) "
                            f"scale=({it['scale']['x']:.4f}, {it['scale']['y']:.4f}) align={it.get('align')} "
                            f"表示={'はい' if it.get('visible', True) else 'いいえ'}")
    try:
        resolved = plat.camera_locator.resolve(cfg.camera.identity)
    except CameraError as e:
        ctx.ui.warn(f"カメラを解決できません: {e}")
        return 0
    ctx.ui.info(f"カメラ: {resolved.node}（{cfg.camera.identity.describe()}）")
    for mode in MODES:
        new, warnings = plan_device_id(cam.device_ref, resolved, mode, plat.source_adapter)
        mark = "  ← config.toml の device_id_mode" if mode == cfg.camera.device_id_mode else ""
        ctx.ui.info(f"  device_id_mode={mode:8} → {'変更しない' if new is None else new}{mark}"
                    + (f"  WARN: {'; '.join(warnings)}" if warnings else ""))
    return 0


def obs_status(ctx: Context, args) -> int:
    cfg = ctx.cfg()
    with ctx.connect() as ws:
        st = ObsSession(cfg, ws).status()
    ctx.ui.info(render.status(st, cfg.mode.value, cfg.layout.anchor))
    return 0
