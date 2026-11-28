"""サブコマンドの実装（引数 → app/ と既存の部品の呼び出し → render）。

段階 2-2: 読み取り専用のコマンド（devices、markers、obs inspect、obs status）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from obs_autocrop.app.adjust import HELP as ADJUST_HELP
from obs_autocrop.app.adjust import AdjustSession, CommandError, parse_command
from obs_autocrop.app.apply import Applier
from obs_autocrop.app.errors import Cancelled, ConfigError, ExitCode
from obs_autocrop.app.measure import Measurer
from obs_autocrop.app.run import RunFlow, RunOptions
from obs_autocrop.app.verify import Verifier
from obs_autocrop.app.session import ObsSession, connect, crop_from_filter
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import StateStore, StoreError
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
    settle_s: float = 0.5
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


# ---------------------------------------------------------------- 2-3: 計測・適用・確認

def _session(ctx: Context, ws) -> ObsSession:
    return ObsSession(ctx.cfg(), ws, source_adapter=ctx.platform().source_adapter, settle_s=ctx.settle_s)


def _mode(ctx: Context, args) -> CropMode:
    return CropMode(args.mode) if getattr(args, "mode", None) else ctx.cfg().mode


def _confirm(ctx: Context, question: str) -> None:
    if not ctx.ui.confirm(question, default=False):
        raise Cancelled("中止しました")


def _transition(args) -> bool | None:
    return {"yes": True, "no": False, None: None}[getattr(args, "transition", None)]


def measure(ctx: Context, args) -> int:
    res = Measurer(ctx.cfg(), ctx.platform(), ctx.store(), ctx.ui).measure(args.runs, args.label)
    ctx.ui.info(render.measurement(res))
    if res.repeatability and not res.repeatability["within_1px"]:
        return int(ExitCode.FAILED)
    return 0


def apply(ctx: Context, args) -> int:
    cfg, store = ctx.cfg(), ctx.store()
    rec = store.load_measurement(args.src)
    mode = _mode(ctx, args)
    ctx.ui.info(f"計測結果 {rec.timestamp}{'（' + rec.label + '）' if rec.label else ''} を {mode.value} で適用します")
    _confirm(ctx, "OBS の射影補正・クロップ・配置を変更します（適用前の状態は保存し、restore で戻せます）。"
                  "整合チェックで Crop/Pad を一瞬外します。続けますか")
    with ctx.connect() as ws:
        res = Applier(cfg, _session(ctx, ws), store, ctx.ui).apply(
            rec, mode, layout=cfg.layout.enabled and not args.no_layout, anchor=args.anchor,
            transition=_transition(args), force=args.force)
    ctx.ui.info(render.apply_result(res))
    return 0 if res.size_ok else int(ExitCode.FAILED)


def verify(ctx: Context, args) -> int:
    cfg, store = ctx.cfg(), ctx.store()
    rec = store.load_measurement(args.src)
    mode = _mode(ctx, args)
    _confirm(ctx, "Crop/Pad を数秒外して原寸で撮影します（その間、出力にクロップ前の映像が映ります）。続けますか")
    with ctx.connect() as ws:
        res = Verifier(cfg, _session(ctx, ws), store).verify(rec, mode, args.tol, args.scale_tol, args.residual_tol)
    ctx.ui.info(render.verify_result(res))
    return 0 if res.ok else int(ExitCode.FAILED)


def layout(ctx: Context, args) -> int:
    cfg = ctx.cfg()
    anchor = args.anchor or cfg.layout.anchor
    _confirm(ctx, f"カメラのシーンアイテムを {anchor} で配置し直します。続けますか")
    with ctx.connect() as ws:
        session = _session(ctx, ws)
        snap = ctx.store().save_snapshot(session.snapshot())
        lo = session.layout(anchor, Applier(cfg, session, ctx.store(), ctx.ui).decide_transition(_transition(args)))
    ctx.ui.info(f"配置（{anchor}）: {render.box(lo.box)}"
                + ("" if not lo.studio_mode else ("（トランジション済み）" if lo.transitioned else
                                                  "（Studio モード: プレビューのみ。プログラムへはトランジション）")))
    ctx.ui.info(f"配置前の状態: {snap}（restore で戻せます）")
    return 0


def perspective(ctx: Context, args) -> int:
    cfg = ctx.cfg()
    action = args.action
    if action != "status":
        what = {"install": "カメラのソースの先頭に射影補正のフィルタを追加します（単位行列＝素通し。シーンコレクションが変わります）",
                "reinstall": "射影補正のフィルタを作り直します（行列と有効状態は引き継ぎます）",
                "on": "射影補正を有効にします", "off": "射影補正を無効にします",
                "remove": "射影補正のフィルタを削除します（シーンコレクションが変わります）"}[action]
        _confirm(ctx, what + "。続けますか")
    with ctx.connect() as ws:
        pf = _session(ctx, ws).perspective
        if action == "install":
            pf.install(enabled=True, outside_black=cfg.perspective.outside_black)
        elif action == "reinstall":
            pf.reinstall()
        elif action in ("on", "off"):
            pf.require_ready() if action == "on" else None
            pf.set_enabled(action == "on")
        elif action == "remove":
            pf.remove()
        st = pf.status() if action != "remove" else None
    if st is None:
        ctx.ui.info("削除しました")
    elif not st.exists:
        ctx.ui.info(f"射影補正のフィルタ {pf.name!r} はありません（perspective install で追加）")
    else:
        ident = st.matrix is not None and bool(np.allclose(st.matrix, np.eye(3), atol=1e-9))
        ctx.ui.info(f"{pf.name!r}: {'有効' if st.enabled else '無効'}  位置 {st.index}  シェーダー {st.version}"
                    f"（リポジトリ {st.expected_version}{'' if st.up_to_date else '、古い: reinstall'}）  行列: "
                    f"{'単位行列（素通し）' if ident else '補正中'}" + (f"  エラー: {st.last_error}" if st.last_error else ""))
    return 0


def restore(ctx: Context, args) -> int:
    store = ctx.store()
    if args.list:
        for p in store.snapshots()[:20]:
            ctx.ui.info(str(p))
        return 0
    path = args.file or (store.snapshots() or [None])[0]
    if path is None:
        raise StoreError("スナップショットがありません")
    snap = store.load_snapshot(path)
    _confirm(ctx, f"{path}（{snap.timestamp}）の状態に戻します。続けますか")
    with ctx.connect() as ws:
        done = _session(ctx, ws).restore(snap)
    ctx.ui.info("戻しました: " + "、".join(done))
    store.log({"cmd": "restore", "snapshot": str(path), "done": done})
    return 0


# ---------------------------------------------------------------- 2-4: 統合フロー

def run(ctx: Context, args) -> int:
    cfg = ctx.cfg()
    opts = RunOptions(launch=not args.no_launch, verify=not args.no_verify, layout=not args.no_layout,
                      write=args.write, runs=args.runs, label=args.label,
                      mode=CropMode(args.mode) if args.mode else None, anchor=args.anchor,
                      transition=_transition(args), force=args.force, wait_timeout=args.wait_timeout)
    flow = RunFlow(cfg, ctx.platform(), ctx.store(), ctx.ui, connect_fn=ctx.connect_override, settle_s=ctx.settle_s)
    try:
        res = flow.run(opts)
    except BaseException:
        if flow.snapshot_path:
            ctx.ui.warn(f"OBS には途中まで適用されています。戻すには: obs-autocrop restore {flow.snapshot_path}")
        raise
    ctx.ui.info("\n===== 結果 =====")
    ctx.ui.info(render.measurement(res.measure))
    if res.apply:
        ctx.ui.info(render.apply_result(res.apply))
    if res.verify:
        ctx.ui.info(render.verify_result(res.verify))
    if res.layout:
        lo = res.layout
        ctx.ui.info(f"配置: {render.box(lo.box)}" + ("" if not lo.studio_mode else (
            "（トランジション済み）" if lo.transitioned else "（Studio モード: プレビューのみ。プログラムへはトランジション）")))
    ctx.ui.info(f"\n{'完了' if res.ok else '完了（確認で NG あり）'}")
    if not args.no_adjust and ctx.ui.interactive() and res.apply is not None:
        with ctx.connect() as ws:
            adjust_loop(ctx, _session(ctx, ws), ctx.store().load_measurement(), CropMode(res.apply.mode),
                        args.anchor, _transition(args))
    return 0 if res.ok else int(ExitCode.FAILED)


# ---------------------------------------------------------------- 2-5: 微調整モード

def adjust_loop(ctx: Context, session: ObsSession, rec, mode: CropMode, anchor: str | None = None,
                transition: bool | None = None) -> int:
    """微調整モードの対話（adjust と run の最後で使う）。"""
    cfg = ctx.cfg()
    adj = AdjustSession(session, rec, mode, ctx.store(), layout=cfg.layout.enabled, anchor=anchor)
    ctx.ui.info(f"\n微調整モード（{mode.value}）: 現在 {render.rect(adj.rect)}  計測値 {render.rect(adj.base)}")
    ctx.ui.info(ADJUST_HELP)
    while True:
        line = ctx.ui.prompt("adjust> ")
        if line is None:
            break
        try:
            cmd = parse_command(line)
        except CommandError as e:
            ctx.ui.warn(str(e))
            continue
        if cmd.kind == "help":
            ctx.ui.info(ADJUST_HELP)
            continue
        if cmd.kind == "noop":
            continue
        st = adj.handle(cmd)
        if st is None:
            break
        for w in st.warnings:
            ctx.ui.warn(w)
        if cmd.kind == "save":
            ctx.ui.info(f"保存しました: {adj.saved_path}（apply で再適用できます）")
        elif cmd.kind == "show":
            ctx.ui.info(f"現在 {render.rect(adj.rect)}  計測値 {render.rect(adj.base)}")
        else:
            ctx.ui.info(f"クロップ {render.rect(st.rect)} → ソースサイズ {st.size[0]}×{st.size[1]}"
                        + (f"  配置 {render.box(st.layout.box)}" if st.layout else ""))
    if adj.changed and adj.do_layout:
        session_studio = session.ws.studio_mode()
        if session_studio and Applier(cfg, session, ctx.store(), ctx.ui).decide_transition(transition):
            session.ws.trigger_studio_transition()
            ctx.ui.info("トランジションしました")
    if adj.changed and adj.saved_path is None:
        ctx.ui.warn("微調整した値は保存していません（OBS には適用済み。保存するには save）")
    return 0


def adjust(ctx: Context, args) -> int:
    cfg, store = ctx.cfg(), ctx.store()
    rec = store.load_measurement(args.src)
    mode = _mode(ctx, args)
    _confirm(ctx, "微調整モードに入ります。入力のたびに OBS のクロップと配置を変更します"
                  "（開始前の状態は保存し、restore で戻せます）。続けますか")
    with ctx.connect() as ws:
        session = _session(ctx, ws)
        snap = store.save_snapshot(session.snapshot())
        ctx.ui.info(f"開始前の状態: {snap}")
        return adjust_loop(ctx, session, rec, mode, args.anchor, _transition(args))


# ---------------------------------------------------------------- Phase 3: GUI

def gui(ctx: Context, args) -> int:
    try:
        from obs_autocrop.gui.app import main as gui_main
    except ImportError as e:
        raise ConfigError(f"GUI には PyQt6 が必要です: pip install -e '.[gui]'（{e}）") from e
    try:
        return gui_main([], mock=args.mock)
    except NotImplementedError as e:
        raise ConfigError(str(e)) from e
