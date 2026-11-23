import io

import pytest

from fakes import FRAME_ARGS, FakeObs, fake_platform, synthetic_frame, write_config
from obs_autocrop.app.adjust import AdjustSession, Command, CommandError, apply_command, parse_command
from obs_autocrop.app.apply import Applier
from obs_autocrop.app.interaction import AutoInteraction
from obs_autocrop.app.measure import Measurer
from obs_autocrop.app.session import ObsSession
from obs_autocrop.app.settings import AppConfig, CropMode
from obs_autocrop.app.store import StateStore
from obs_autocrop.app.verify import Verifier, expected_corners
from obs_autocrop.cli.console import ConsoleInteraction
from obs_autocrop.cli.main import main
from obs_autocrop.models import CropRect
from obs_autocrop.obsctl.shader_filter import PerspectiveFilter

FRAME = synthetic_frame(**FRAME_ARGS)


@pytest.mark.parametrize("line, cmd", [
    ("x+2", Command("delta", "x", 2)),
    (" W - 10 ", Command("delta", "w", -10)),
    ("h=1500", Command("assign", "h", 1500)),
    ("set 1 2 300 400", Command("set", values=(1, 2, 300, 400))),
    ("show", Command("show")), ("RESET", Command("reset")), ("save", Command("save")),
    ("q", Command("quit")), ("exit", Command("quit")), ("?", Command("help")), ("", Command("noop")),
])
def test_parse_command(line, cmd):
    assert parse_command(line) == cmd


@pytest.mark.parametrize("line", ["x+", "z+1", "set 1 2 3", "set a b c d", "w*2", "move"])
def test_parse_command_errors(line):
    with pytest.raises(CommandError):
        parse_command(line)


def test_apply_command():
    r = CropRect(10, 20, 300, 400)
    assert apply_command(r, Command("delta", "x", -5)) == CropRect(5, 20, 300, 400)
    assert apply_command(r, Command("assign", "h", 100)) == CropRect(10, 20, 300, 100)
    assert apply_command(r, Command("set", values=(1, 2, 3, 4))) == CropRect(1, 2, 3, 4)
    assert apply_command(r, Command("show")) == r


@pytest.fixture
def setup(tmp_path):
    cfg = AppConfig.load(write_config(tmp_path))
    store = StateStore(tmp_path / "state")
    plat = fake_platform(tmp_path, frame=FRAME)
    rec = Measurer(cfg, plat, store, AutoInteraction()).measure().record
    obs = FakeObs(size=(1920, 1080), frame=FRAME)
    PerspectiveFilter(obs, obs.source, compile_wait_s=0).install()
    session = ObsSession(cfg, obs, source_adapter=plat.source_adapter, settle_s=0)
    Applier(cfg, session, store, AutoInteraction()).apply(rec, CropMode.PERSPECTIVE, transition=False)
    return cfg, store, rec, obs, session


def test_adjust_session_changes_crop_and_layout(setup):
    cfg, store, rec, obs, session = setup
    adj = AdjustSession(session, rec, CropMode.PERSPECTIVE, store)
    r0 = rec.perspective_rect
    assert adj.rect == r0                                   # OBS の現在値から始まる
    st = adj.handle(parse_command("w-100"))
    assert st.rect == CropRect(r0.x, r0.y, r0.w - 100, r0.h) and st.size == (r0.w - 100, r0.h)
    assert st.layout.box.h == 2160                          # 配置もやり直す（縦いっぱい）
    st = adj.handle(parse_command("x=-50"))                 # フレーム外 → 範囲内に収める
    assert st.rect.x == 0 and st.warnings
    assert adj.handle(parse_command("reset")).rect == r0
    assert adj.handle(parse_command("q")) is None


def test_adjust_save_keeps_measured_rect_for_verify(setup):
    cfg, store, rec, obs, session = setup
    adj = AdjustSession(session, rec, CropMode.PERSPECTIVE, store)
    adj.handle(parse_command("h-40"))
    adj.handle(parse_command("save"))
    saved = store.load_measurement()
    assert saved.crop_for(CropMode.PERSPECTIVE).h == rec.perspective_rect.h - 40
    assert saved.measured_rect == rec.perspective_rect and saved.label.endswith("+adjusted")
    assert (expected_corners(saved, CropMode.PERSPECTIVE) == expected_corners(rec, CropMode.PERSPECTIVE)).all()
    v = Verifier(cfg, session, store).verify(saved, CropMode.PERSPECTIVE)
    assert v.judgement.verdict == "OK" and any("微調整" in w for w in v.warnings)


def test_adjust_bbox_save(setup):
    cfg, store, rec, obs, session = setup
    Applier(cfg, session, store, AutoInteraction()).apply(rec, CropMode.BBOX, transition=False)
    adj = AdjustSession(session, rec, CropMode.BBOX, store)
    adj.handle(parse_command("x+3"))
    adj.handle(parse_command("save"))
    assert store.load_measurement().bbox.x == rec.bbox.x + 3


def test_cli_adjust_scripted(tmp_path, setup):
    cfg, store, rec, obs, session = setup
    out, err = io.StringIO(), io.StringIO()
    ui = ConsoleInteraction(yes=True, out=out, err=err, inp=io.StringIO("bogus\nw-10\nshow\nsave\nq\n"))
    plat = fake_platform(tmp_path, running=True, frame=FRAME)
    code = main(["--config", str(cfg.path), "adjust", "--no-transition"], platform=plat, connect=lambda c: obs,
                ui=ui, settle_s=0)
    assert code == 0, err.getvalue()
    o = out.getvalue()
    assert "微調整モード" in o and "保存しました" in o and "わからないコマンド" in err.getvalue()
    assert obs.get_source_size(obs.source)[0] == rec.perspective_rect.w - 10
