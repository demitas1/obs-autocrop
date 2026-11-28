"""統合フロー（docs/DESIGN_phase2.md 5章、PLAN.md 8章）。

手順の中身は各サービス（Measurer・Applier・Verifier・ObsSession）にあり、ここでは順序と分岐だけを持つ。
OBS が終了している状態から始め、計測 → （シーンファイルの更新）→ OBS の起動 → 適用 → 確認 → 配置を行う。
途中で失敗した場合、それまでに OBS へ適用した変更は残る（snapshot_path の restore で戻せる）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from obs_autocrop.app.apply import Applier, ApplyResult
from obs_autocrop.app.errors import Cancelled, ObsTimeout
from obs_autocrop.app.measure import MeasureResult, Measurer
from obs_autocrop.app.session import LayoutResult, ObsSession, connect
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import StateStore
from obs_autocrop.app.verify import Verifier, VerifyResult
from obs_autocrop.models import CameraInfo, CameraSourceConfig, ResolvedCamera
from obs_autocrop.obsctl.device_id import plan_device_id
from obs_autocrop.obsctl.launcher import Launcher
from obs_autocrop.obsctl.scene_file import SceneCollection


@dataclass
class RunOptions:
    launch: bool = True           # False なら OBS を起動せず、ユーザーが起動するのを待つ
    verify: bool = True           # 台形補正のとき verify を行う
    layout: bool = True
    write: bool = False           # シーンファイルを更新する（device_id、未指定の解像度・ピクセルフォーマット）
    runs: int = 1
    label: str = ""
    mode: CropMode | None = None  # None なら config の [perspective] enabled
    anchor: str | None = None
    transition: bool | None = None
    force: bool = False
    wait_timeout: float = 120.0   # OBS の起動を待つ時間（--no-launch のとき）


@dataclass
class RunResult:
    measure: MeasureResult
    scene_changes: list = field(default_factory=list)
    scene_backup: Path | None = None
    apply: ApplyResult | None = None
    verify: VerifyResult | None = None
    layout: LayoutResult | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (self.apply is not None and self.apply.size_ok and (self.verify is None or self.verify.ok))


class RunFlow:
    STEPS = ("計測（OBS 終了中）", "シーンファイルの確認", "OBS の起動と接続", "射影補正のフィルタの確認",
             "適用（射影補正・クロップ）", "確認（verify）", "配置（layout）")

    def __init__(self, cfg: AppConfig, platform, store: StateStore, ui, *,
                 connect_fn: Callable | None = None, settle_s: float = 0.5, poll_s: float = 1.0):
        """connect_fn(cfg) -> ObsWs はテスト用の差し替え（既定は app.session.connect の wait=True）。"""
        self.cfg, self.platform, self.store, self.ui = cfg, platform, store, ui
        self.connect_fn = connect_fn
        self.settle_s, self.poll_s = settle_s, poll_s
        self.snapshot_path: Path | None = None
        self.launcher = Launcher(platform.obs_process, platform.app_paths.log_dir(), cfg.obs.collection,
                                 cfg.obs.scene, cfg.obs.extra_args)

    def _step(self, i: int) -> None:
        self.ui.step(i + 1, len(self.STEPS), self.STEPS[i])

    # ------------------------------------------------------------ シーンファイル

    def plan_scene_update(self, rec) -> tuple[SceneCollection | None, list]:
        """device_id（device_id_mode に従う）と、未指定（-1）の解像度・ピクセルフォーマットの更新。framerate は書かない。"""
        try:
            path = self.platform.obs_paths.collection_path(self.cfg.obs.collection or None)
            sc = SceneCollection.load(path)
            src = sc.find_source(self.cfg.target.source_name, self.cfg.target.source_uuid or None)
        except (OSError, LookupError, ValueError) as e:
            self.ui.warn(f"シーンファイルを読めません（更新しません）: {e}")
            return None, []
        adapter = self.platform.source_adapter
        cur = sc.get_camera_config(src, adapter)
        node = rec.camera["node"]
        resolved = ResolvedCamera(node, rec.camera.get("link", ""), CameraInfo(node=node, name=""))
        device, warnings = plan_device_id(cur.device_ref, resolved, self.cfg.camera.device_id_mode, adapter)
        for w in warnings:
            self.ui.warn(w)
        f = rec.format
        new = CameraSourceConfig(
            device_ref=device,
            width=f["width"] if cur.width is None else None, height=f["height"] if cur.height is None else None,
            fourcc=f["fourcc"] if cur.fourcc is None else None)
        if new.width is None or new.height is None:
            new = CameraSourceConfig(new.device_ref, None, None, new.fourcc)
        return sc, sc.set_camera_config(src, new, adapter)

    def update_scene(self, rec, write: bool) -> tuple[list, Path | None]:
        sc, changes = self.plan_scene_update(rec)
        if not changes:
            self.ui.info("シーンファイル: 変更なし")
            return [], None
        for k, old, new in changes:
            self.ui.info(f"シーンファイル: {k}: {old!r} → {new!r}")
        if not write:
            self.ui.info("（--write を付けると書き込みます。書き込みは OBS の終了中に行い、事前にバックアップします）")
            return changes, None
        if not self.ui.confirm("シーンファイルを書き換えます（バックアップを取ります）。続けますか", default=False,
                               kind="scene_write"):
            raise Cancelled("中止しました")
        return changes, self.write_scene(sc)

    def write_scene(self, sc: SceneCollection) -> Path:
        """バックアップを取ってから書き込む（OBS の起動中は SceneCollection.save が拒否する）。"""
        backup = sc.save(write=True, is_obs_running=self.platform.obs_process.is_running,
                         backup_dir=self.store.root / "backups")
        self.ui.info(f"書き込みました。バックアップ: {backup}")
        self.store.log({"cmd": "scene_write", "path": str(sc.path), "backup": str(backup)})
        return backup

    # ------------------------------------------------------------ OBS の起動と接続

    def start_obs(self, launch: bool, timeout: float):
        if launch:
            if not self.ui.confirm("OBS を起動します。続けますか", default=True, kind="launch_obs"):
                raise Cancelled("中止しました")
            self.launcher.launch()
            self.ui.info(f"OBS を起動しました（出力: {self.launcher.log_path}）")
        else:
            ok = self.ui.wait_for("OBS を起動してください", self.platform.obs_process.is_running, timeout)
            if not ok:
                raise ObsTimeout("OBS の起動を確認できませんでした")
        if self.connect_fn is not None:
            ws = self.connect_fn(self.cfg)
        else:
            deadline = time.monotonic() + self.cfg.obs.ready_timeout_s
            while not self.platform.obs_process.is_running():   # 起動直後はプロセスが見えないことがある
                if time.monotonic() >= deadline:
                    raise ObsTimeout("OBS のプロセスが見つかりません")
                time.sleep(self.poll_s)
            ws = connect(self.cfg, self.platform, wait=True)
        try:
            size = ws.wait_source_size(self.cfg.target.source_name, timeout=self.cfg.obs.ready_timeout_s)
        except TimeoutError as e:
            ws.disconnect()
            raise ObsTimeout(f"ソース {self.cfg.target.source_name!r} の映像が来ません（カメラを確認してください）") from e
        self.ui.info(f"接続しました。ソースのサイズ {size[0]}×{size[1]}")
        return ws

    def ensure_perspective(self, session: ObsSession) -> None:
        pf = session.perspective
        st = pf.status()
        if not st.exists:
            if not self.ui.confirm(f"射影補正のフィルタ {pf.name!r} がありません。追加しますか（シーンコレクションが変わります）",
                                   default=False, kind="perspective_filter"):
                raise Cancelled("中止しました（perspective install で追加できます）")
            pf.install(enabled=True, outside_black=self.cfg.perspective.outside_black)
        elif not st.up_to_date:
            if not self.ui.confirm(f"{pf.name!r} のシェーダーの版が古い（{st.version}）です。作り直しますか", default=False,
                                   kind="perspective_filter"):
                raise Cancelled("中止しました（perspective reinstall で作り直せます）")
            pf.reinstall()
        self.ui.info(f"射影補正のフィルタ: OK（{pf.status().version}）")

    # ------------------------------------------------------------ 本体

    def run(self, opts: RunOptions) -> RunResult:
        mode = opts.mode or self.cfg.mode
        self._step(0)
        self.launcher.ensure_stopped()
        mres = Measurer(self.cfg, self.platform, self.store, self.ui).measure(opts.runs, opts.label)
        rec = mres.record
        res = RunResult(mres)
        self.ui.info(f"計測しました: 外接矩形 {rec.bbox}" + (f"、R {rec.perspective_rect}" if rec.perspective else ""))
        res.warnings += rec.warnings

        self._step(1)
        res.scene_changes, res.scene_backup = self.update_scene(rec, opts.write)

        self._step(2)
        ws = self.start_obs(opts.launch, opts.wait_timeout)
        with ws:
            session = ObsSession(self.cfg, ws, source_adapter=self.platform.source_adapter, settle_s=self.settle_s)
            self._step(3)
            if mode == CropMode.PERSPECTIVE:
                self.ensure_perspective(session)
            else:
                self.ui.info("補正なし（bbox）: 射影補正のフィルタがあれば無効にします")

            self._step(4)
            applier = Applier(self.cfg, session, self.store, self.ui)
            res.apply = applier.apply(rec, mode, layout=False, force=opts.force)
            self.snapshot_path = res.apply.snapshot
            self.ui.info(f"適用しました: クロップ {res.apply.crop}、ソースサイズ {res.apply.size[0]}×{res.apply.size[1]}"
                         f"（{'OK' if res.apply.size_ok else 'NG'}）")

            self._step(5)
            if mode != CropMode.PERSPECTIVE or not opts.verify:
                self.ui.info("省略します" + ("（--no-verify）" if not opts.verify else "（補正なし）"))
            elif session.output_active():
                res.warnings.append("配信中または録画中のため verify を省略しました")
                self.ui.warn(res.warnings[-1])
            else:
                res.verify = Verifier(self.cfg, session, self.store).verify(rec, mode)
                j = res.verify.judgement
                self.ui.info(f"判定: {j.verdict}（四隅のずれ 最大 {j.max_err}px、倍率 {j.scale:.5f}、残差 {j.residual}px）")

            self._step(6)
            if self.cfg.layout.enabled and opts.layout:
                res.layout = session.layout(opts.anchor, applier.decide_transition(opts.transition))
                b = res.layout.box
                self.ui.info(f"配置しました: ({b.x0:.0f}, {b.y0:.0f})–({b.x1:.0f}, {b.y1:.0f})"
                             + ("（トランジション済み）" if res.layout.transitioned else ""))
            else:
                self.ui.info("省略します")
        self.store.log({"cmd": "run", "ok": res.ok, "mode": mode.value, "snapshot": str(self.snapshot_path),
                        "verify": res.verify.judgement.verdict if res.verify else None})
        return res
