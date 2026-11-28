"""段階 2-3: 計測 → 適用 → 確認の通しのテスト（偽物の OBS・カメラ、合成画像）。"""

import io
from pathlib import Path

import numpy as np
import pytest

from fakes import FakeObs, fake_platform, synthetic_frame, write_config
from obs_autocrop.app.apply import Applier
from obs_autocrop.app.errors import ConsistencyError, ExitCode
from obs_autocrop.app.interaction import AutoInteraction
from obs_autocrop.app.measure import Measurer, summarize_runs
from obs_autocrop.app.session import ObsSession
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import StateStore
from obs_autocrop.app.verify import OutputActive, Verifier, judge
from obs_autocrop.cli.console import ConsoleInteraction
from obs_autocrop.cli.main import main
from obs_autocrop.models import CropRect, ObsRunning
from obs_autocrop.obsctl.shader_filter import PerspectiveFilter

FRAME = synthetic_frame()   # 1920×1080、台形に写った対象面（600×340mm）


# ---------------------------------------------------------------- judge（設計書 6.1）

def test_judge_ok_and_ng():
    e = np.array([[0, 0], [100, 0], [100, 50], [0, 50]], float)
    assert judge(e, e + 0.3).verdict == "OK"
    j = judge(e, e + [[0, 0], [0, 0], [3, 0], [0, 0]])   # 1 つの角だけずれる
    assert j.verdict == "NG" and j.residual > 1


def test_judge_p3_autofocus_case_is_ok_scaled():
    """P3 の手動テストの実測値（R 2110×1630、四隅が外側へ 2〜4px）は OK_SCALED。"""
    r = CropRect(760, 64, 2110, 1630)
    e = np.array([[r.x, r.y], [r.x + r.w, r.y], [r.x + r.w, r.y + r.h], [r.x, r.y + r.h]], float) - 0.5
    err = np.array([[-3.796, -3.327], [1.948, -2.356], [1.864, 1.128], [-3.007, 1.319]])
    j = judge(e, e + err)
    assert j.verdict == "OK_SCALED"
    assert j.scale == pytest.approx(1.0025, abs=0.0005) and j.residual < 1
    assert judge(e, e + err, scale_tol=0.001).verdict == "NG"    # 許容を狭めれば NG


def test_summarize_runs():
    assert summarize_runs([CropRect(1, 2, 3, 4), CropRect(2, 2, 3, 5)])["within_1px"]
    assert not summarize_runs([CropRect(1, 2, 3, 4), CropRect(4, 2, 3, 4), CropRect(1, 2, 3, 4)])["within_1px"]


# ---------------------------------------------------------------- 通し

@pytest.fixture
def env(tmp_path):
    cfg = AppConfig.load(write_config(tmp_path))
    store = StateStore(tmp_path / "state")
    return cfg, store, tmp_path


def measure(cfg, store, tmp_path, runs=1):
    plat = fake_platform(tmp_path, frame=FRAME)
    return Measurer(cfg, plat, store, AutoInteraction()).measure(runs=runs, label="t")


def obs_with_perspective():
    obs = FakeObs(size=(1920, 1080), canvas=(3840, 2160), frame=FRAME,
                  crop={"relative": True, "left": 0, "top": 0, "right": 0, "bottom": 0})
    PerspectiveFilter(obs, obs.source, compile_wait_s=0).install()
    return obs


def test_measure_saves_bbox_and_perspective(env):
    cfg, store, tmp = env
    res = measure(cfg, store, tmp, runs=2)
    r = res.record
    assert r.perspective is not None and r.prediction["verdict"] == "OK"
    assert r.perspective["aspect"] == pytest.approx(340 / 600, rel=0.005)     # markers で推定
    assert r.bbox.w > 1000 and res.repeatability["within_1px"]
    assert store.load_measurement() == r
    assert set(res.images) == {"frame", "overlay", "rectified_sim"}
    assert r.images == res.images and Path(r.images["frame"]).exists()       # 計測結果からも参照できる
    import cv2
    assert cv2.imread(r.images["frame"]).shape == FRAME.shape                  # 生のフレーム（重ね書きなし）


def test_measure_refuses_when_obs_running(env):
    cfg, store, tmp = env
    with pytest.raises(ObsRunning):
        Measurer(cfg, fake_platform(tmp, running=True, frame=FRAME), store, AutoInteraction()).measure()


def test_apply_and_verify_perspective(env):
    cfg, store, tmp = env
    rec = measure(cfg, store, tmp).record
    obs = obs_with_perspective()
    session = ObsSession(cfg, obs, source_adapter=fake_platform(tmp).source_adapter, settle_s=0)
    res = Applier(cfg, session, store, AutoInteraction(answers=[True])).apply(rec, CropMode.PERSPECTIVE)
    assert res.size_ok and res.crop == rec.perspective_rect
    assert res.layout.transitioned and obs.transitions == 1          # 確認に「はい」
    assert res.layout.box.h == 2160                                   # 縦いっぱい（top-center）
    v = Verifier(cfg, session, store).verify(rec, CropMode.PERSPECTIVE)
    assert v.judgement.verdict == "OK", v.judgement
    assert v.judgement.max_err < 0.5 and v.warnings == []
    # スナップショットで元に戻る
    snap = store.load_snapshot(res.snapshot)
    session.restore(snap)
    assert obs.get_source_size(obs.source) == (1920, 1080)
    assert PerspectiveFilter(obs, obs.source).status().matrix == np.eye(3).tolist()


def test_apply_bbox_disables_perspective(env):
    cfg, store, tmp = env
    rec = measure(cfg, store, tmp).record
    obs = obs_with_perspective()
    session = ObsSession(cfg, obs, source_adapter=fake_platform(tmp).source_adapter, settle_s=0)
    res = Applier(cfg, session, store, AutoInteraction()).apply(rec, CropMode.BBOX, transition=False)
    assert res.crop == rec.bbox and res.size_ok and obs.transitions == 0
    assert PerspectiveFilter(obs, obs.source).status().enabled is False
    assert Verifier(cfg, session, store).verify(rec, CropMode.BBOX).judgement.verdict == "OK"


def test_apply_consistency_errors(env):
    cfg, store, tmp = env
    rec = measure(cfg, store, tmp).record
    obs = FakeObs(size=(1920, 1080), frame=FRAME, device_id="/dev/video9")   # 射影補正なし・別のデバイス
    session = ObsSession(cfg, obs, source_adapter=fake_platform(tmp).source_adapter, settle_s=0)
    with pytest.raises(ConsistencyError) as e:
        Applier(cfg, session, store, AutoInteraction()).apply(rec, CropMode.PERSPECTIVE)
    text = " ".join(e.value.problems)
    assert "perspective install" in text and "device_id" in text
    obs2 = FakeObs(size=(3840, 2160), frame=FRAME)                        # 素のサイズが違う
    s2 = ObsSession(cfg, obs2, source_adapter=fake_platform(tmp).source_adapter, settle_s=0)
    with pytest.raises(ConsistencyError, match="素のサイズ"):
        Applier(cfg, s2, store, AutoInteraction()).apply(rec, CropMode.BBOX)


def test_verify_refuses_during_output(env):
    cfg, store, tmp = env
    rec = measure(cfg, store, tmp).record
    obs = obs_with_perspective()
    obs.recording = True
    with pytest.raises(OutputActive):
        Verifier(cfg, ObsSession(cfg, obs, settle_s=0), store).verify(rec, CropMode.PERSPECTIVE)


def test_verify_detects_wrong_matrix(env):
    cfg, store, tmp = env
    rec = measure(cfg, store, tmp).record
    obs = obs_with_perspective()
    session = ObsSession(cfg, obs, source_adapter=fake_platform(tmp).source_adapter, settle_s=0)
    Applier(cfg, session, store, AutoInteraction()).apply(rec, CropMode.PERSPECTIVE, transition=False)
    m = rec.perspective_matrix.copy()
    m[0, 2] += 0.002                                                      # 少しずれた行列（約 4px）
    session.perspective.set_matrix(m)
    v = Verifier(cfg, session, store).verify(rec, CropMode.PERSPECTIVE)
    assert v.judgement.verdict == "NG" and v.warnings


# ---------------------------------------------------------------- CLI

def cli(argv, tmp, obs=None, running=False):
    out, err = io.StringIO(), io.StringIO()
    ui = ConsoleInteraction(yes=True, out=out, err=err, inp=io.StringIO())
    cfgp = write_config(tmp)
    code = main(["--config", str(cfgp), *argv], platform=fake_platform(tmp, running=running, frame=FRAME),
                connect=(lambda c: obs) if obs else None, ui=ui, settle_s=0)
    return code, out.getvalue(), err.getvalue()


def test_cli_measure_apply_verify_restore(tmp_path):
    code, out, err = cli(["measure", "--label", "x"], tmp_path)
    assert code == 0, err
    assert "台形補正: R" in out and "予測" in out
    obs = obs_with_perspective()
    code, out, err = cli(["apply", "--transition"], tmp_path, obs, running=True)
    assert code == 0, err
    assert "ソースサイズ" in out and "OK" in out and "トランジション済み" in out
    code, out, err = cli(["verify"], tmp_path, obs, running=True)
    assert code == 0, err
    assert "確認（perspective）: OK" in out
    code, out, err = cli(["restore"], tmp_path, obs, running=True)
    assert code == 0, err
    assert obs.get_source_size(obs.source) == (1920, 1080)


def test_cli_apply_cancelled_without_yes(tmp_path):
    cli(["measure"], tmp_path)
    out, err = io.StringIO(), io.StringIO()
    ui = ConsoleInteraction(yes=False, out=out, err=err, inp=io.StringIO())   # 対話できない → 既定の「いいえ」
    code = main(["--config", str(write_config(tmp_path)), "apply"],
                platform=fake_platform(tmp_path, running=True), connect=lambda c: obs_with_perspective(),
                ui=ui, settle_s=0)
    assert code == ExitCode.CANCELLED


def test_cli_perspective_and_layout(tmp_path):
    obs = FakeObs(size=(1920, 1080), frame=FRAME)
    code, out, err = cli(["perspective", "install"], tmp_path, obs, running=True)
    assert code == 0, err
    assert obs.filters[0]["name"] == "Perspective" and "単位行列" in out
    code, out, _ = cli(["perspective", "off"], tmp_path, obs, running=True)
    assert "無効" in out and obs.filters[0]["enabled"] is False
    code, out, _ = cli(["layout", "--anchor", "top-right", "--no-transition"], tmp_path, obs, running=True)
    assert code == 0 and "top-right" in out and obs.transitions == 0


def test_judge_real_2026_11_23_residual_is_ok_scaled():
    """実機（2026-11-23）: 倍率 +0.23%、倍率を除いた残差 1.6px（レンズ歪みの変化）→ OK_SCALED。"""
    r = CropRect(754, 64, 2141, 1527)
    e = np.array([[r.x, r.y], [r.x + r.w, r.y], [r.x + r.w, r.y + r.h], [r.x, r.y + r.h]], float) - 0.5
    err = np.array([[-3.979, -3.665], [0.957, -0.707], [1.882, 1.114], [-3.192, 0.954]])
    j = judge(e, e + err, frame_size=(3840, 2160))
    assert j.verdict == "OK_SCALED" and 1.0 < j.residual < 2.0
    assert judge(e, e + err, residual_tol=1.0, frame_size=(3840, 2160)).verdict == "NG"
    bad = err.copy()
    bad[0] += [-2.0, -2.0]                                   # 1 つの角だけ大きくずれる
    assert judge(e, e + bad, frame_size=(3840, 2160)).verdict == "NG"


# ---------------------------------------------------------------- 2-4: 統合フロー（run）

from obs_autocrop.app.errors import Cancelled            # noqa: E402
from obs_autocrop.app.run import RunFlow, RunOptions      # noqa: E402
from obs_autocrop.obsctl.launcher import Launcher         # noqa: E402


def flow_env(tmp, obs, scene=None, answers=None):
    cfg = AppConfig.load(write_config(tmp))
    plat = fake_platform(tmp, collection=scene, frame=FRAME)
    store = StateStore(tmp / "state")
    ui = AutoInteraction(answers=list(answers or []))
    return RunFlow(cfg, plat, store, ui, connect_fn=lambda c: obs, settle_s=0, poll_s=0), plat, ui


def test_run_full_flow_perspective(tmp_path):
    obs = FakeObs(size=(1920, 1080), frame=FRAME)            # 射影補正のフィルタなし → 追加の確認
    flow, plat, ui = flow_env(tmp_path, obs)
    res = flow.run(RunOptions(transition=False))
    assert plat.obs_process.launched and plat.obs_process.running
    assert obs.filters[0]["name"] == "Perspective"            # 確認に「はい」で追加された
    assert res.apply.size_ok and res.verify.judgement.verdict == "OK" and res.ok
    assert res.layout.box.h == 2160 and obs.transitions == 0
    assert flow.snapshot_path and flow.snapshot_path.exists()
    assert [m.split(" ", 1)[0] for m in ui.messages("step")] == [f"{i}/7" for i in range(1, 8)]


def test_run_refuses_when_obs_running(tmp_path):
    flow, plat, _ = flow_env(tmp_path, FakeObs())
    plat.obs_process.running = True
    with pytest.raises(ObsRunning):
        flow.run(RunOptions())


def test_run_cancel_launch(tmp_path):
    flow, plat, _ = flow_env(tmp_path, FakeObs(size=(1920, 1080), frame=FRAME), answers=[False])
    with pytest.raises(Cancelled):
        flow.run(RunOptions())
    assert not plat.obs_process.launched
    assert flow.store.load_measurement().perspective is not None    # 計測結果は保存済み


def test_run_no_launch_waits_and_bbox_mode(tmp_path):
    obs = obs_with_perspective()
    flow, plat, ui = flow_env(tmp_path, obs)
    plat.obs_process.running = False
    orig = flow.ui.wait_for

    def wait_for(msg, check, timeout):
        plat.obs_process.running = True                          # ユーザーが起動した
        return orig(msg, check, timeout)

    flow.ui.wait_for = wait_for
    res = flow.run(RunOptions(launch=False, mode=CropMode.BBOX, transition=False))
    assert not plat.obs_process.launched and res.verify is None and res.ok
    assert res.apply.crop == res.measure.record.bbox
    assert any("OBS を起動してください" in m for m in ui.messages("wait"))


def test_run_scene_update_dry_run_and_write(tmp_path):
    import json
    import shutil
    scene = tmp_path / "scene.json"
    shutil.copy(Path(__file__).parent / "fixtures" / "scene_collection.json", scene)
    before = scene.read_bytes()
    flow, plat, ui = flow_env(tmp_path, obs_with_perspective(), scene=scene)
    rec = Measurer(flow.cfg, plat, flow.store, ui).measure()
    changes, backup = flow.update_scene(rec.record, write=False)
    keys = [c[0] for c in changes]
    assert "resolution" in keys and "framerate" not in keys and backup is None   # framerate は書かない（決定 1）
    assert scene.read_bytes() == before
    changes, backup = flow.update_scene(rec.record, write=True)
    assert backup and backup.exists() and scene.read_bytes() != before
    src = next(s for s in json.loads(scene.read_text())["sources"] if s["id"] == "v4l2_input")
    assert src["settings"]["resolution"] == (1920 << 32) | 1080 and "framerate" not in src["settings"]


def test_launcher_logs_and_refuses_when_running(tmp_path):
    from fakes import FakeProcess
    p = FakeProcess()
    lch = Launcher(p, tmp_path / "logs", collection="Untitled", extra_args=("--disable-shutdown-check",))
    lch.ensure_stopped()
    lch.launch()
    assert p.launched[0][:3] == ("Untitled", None, ("--disable-shutdown-check",))
    assert lch.log_path.parent == tmp_path / "logs" and lch.log_path.name.startswith("obs-")
    with pytest.raises(ObsRunning):
        lch.ensure_stopped()
    with pytest.raises(ObsRunning):
        lch.launch()


def test_cli_run(tmp_path):
    obs = obs_with_perspective()
    code, out, err = cli(["run", "--no-transition"], tmp_path, obs)
    assert code == 0, err
    assert "===== 結果 =====" in out and "確認（perspective）: OK" in out and "完了" in out
