import io
import shutil
from pathlib import Path

import numpy as np
import pytest

from fakes import FakeObs, fake_platform, write_config
from obs_autocrop.app.errors import ExitCode
from obs_autocrop.app.session import ObsSession, crop_from_filter
from obs_autocrop.app.settings import AppConfig
from obs_autocrop.cli.console import ConsoleInteraction
from obs_autocrop.cli.main import build_parser, main
from obs_autocrop.models import CropRect

FIXTURE = Path(__file__).parent / "fixtures" / "scene_collection.json"
MATRIX = [[0.89, -0.078, 0.059], [0.010, 0.76, 0.017], [0.015, -0.158, 1.0]]


def run(argv, tmp_path, *, platform=None, connect=None, yes=False):
    out, err = io.StringIO(), io.StringIO()
    ui = ConsoleInteraction(yes=yes, out=out, err=err, inp=io.StringIO())
    code = main(argv, platform=platform or fake_platform(tmp_path), connect=connect, ui=ui)
    return code, out.getvalue(), err.getvalue()


def test_parser_requires_subcommand():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["devices"])


def test_devices_list_marks_configured_camera(tmp_path):
    cfg = write_config(tmp_path)
    code, out, _ = run(["--config", str(cfg), "devices", "list", "--snippet"], tmp_path)
    assert code == 0
    assert "/dev/video0" in out and "config.toml の [camera] と一致" in out
    assert 'by_id = "usb-cam-video-index0"' in out


def test_devices_list_without_config(tmp_path):
    code, out, _ = run(["--config", str(tmp_path / "none.toml"), "devices", "list"], tmp_path)
    assert code == 0 and "/dev/video0" in out and "一致" not in out


def test_devices_controls_compares_config(tmp_path):
    cfg = write_config(tmp_path)
    code, out, _ = run(["--config", str(cfg), "devices", "controls"], tmp_path)
    assert code == 0
    assert "zoom_absolute" in out and "→ 0" in out


def test_markers_generate(tmp_path):
    code, out, _ = run(["--config", str(tmp_path / "none.toml"), "markers", "generate", "--size-mm", "20",
                        "--out", str(tmp_path / "mk")], tmp_path)
    assert code == 0 and (tmp_path / "mk").glob("*.pdf")
    assert len(list((tmp_path / "mk").glob("*.png"))) == 4
    code, _, err = run(["--config", str(tmp_path / "none.toml"), "markers", "generate"], tmp_path)
    assert code == ExitCode.CONFIG and "--size-mm" in err


def test_obs_inspect_reads_scene_file(tmp_path):
    scene = tmp_path / "scene.json"
    shutil.copy(FIXTURE, scene)
    cfg = write_config(tmp_path)
    code, out, err = run(["--config", str(cfg), "obs", "inspect"], tmp_path,
                         platform=fake_platform(tmp_path, scene))
    assert code == 0, err
    assert "Crop/Pad" in out and "順序のチェック: OK" in out
    assert "device_id_mode=resolved" in out and "← config.toml の device_id_mode" in out


def test_obs_status_not_running(tmp_path):
    cfg = write_config(tmp_path)
    code, _, err = run(["--config", str(cfg), "obs", "status"], tmp_path)
    assert code == ExitCode.OBS_STATE and "起動していません" in err


def test_obs_status_with_fake_obs(tmp_path):
    cfg = write_config(tmp_path)
    obs = FakeObs(perspective_matrix=MATRIX)
    code, out, err = run(["--config", str(cfg), "obs", "status"], tmp_path,
                         platform=fake_platform(tmp_path, running=True), connect=lambda c: obs)
    assert code == 0, err
    assert "順序のチェック: OK" in out and "補正中" in out
    assert "x=760 y=64 w=2110 h=1630" in out
    assert "(522, 0)–(3318, 2160)" in out          # 現在の表示範囲（top-center で配置済み）
    assert "違う" in out                          # config の anchor（既定 top-left）とは違う


def test_config_error_exit_code(tmp_path):
    bad = write_config(tmp_path, "[target]\nsource_name = 'x'\n")   # [camera] なし
    code, _, err = run(["--config", str(bad), "obs", "inspect"], tmp_path)
    assert code == ExitCode.CONFIG and "[camera]" in err


def test_session_status_notes_missing_perspective(tmp_path):
    cfg = AppConfig.load(write_config(tmp_path))      # perspective enabled
    st = ObsSession(cfg, FakeObs()).status()          # Perspective フィルタなし
    assert st.perspective is None and any("perspective install" in n for n in st.notes)
    assert st.crop == CropRect(760, 64, 2110, 1630)
    st2 = ObsSession(cfg, FakeObs(perspective_matrix=np.eye(3))).status()
    assert st2.perspective_identity is True and st2.order_problems == []


def test_crop_from_filter_relative_and_absolute():
    assert crop_from_filter({"relative": True, "left": 900, "top": 0, "right": 500, "bottom": 400},
                            (2440, 1760)) == CropRect(900, 0, 2440, 1760)
    assert crop_from_filter({"relative": False, "left": 1, "top": 2, "cx": 30, "cy": 40}, (0, 0)) == CropRect(1, 2, 30, 40)


def test_console_confirm_non_interactive_uses_default():
    out = io.StringIO()
    ui = ConsoleInteraction(out=out, err=io.StringIO(), inp=io.StringIO())
    assert ui.confirm("q?") is False and ui.confirm("q?", default=True) is True
    assert ConsoleInteraction(yes=True, out=out).confirm("q?") is True
    assert "--yes" in out.getvalue()
