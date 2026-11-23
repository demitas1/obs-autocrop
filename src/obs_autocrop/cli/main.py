"""obs-autocrop コマンドの入口（docs/DESIGN_phase2.md 4章）。

例外は app.errors.exit_code() で終了コードに変換する（-v のときはトレースバックも表示）。
"""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

from obs_autocrop import __version__
from obs_autocrop.app.errors import ConsistencyError, ExitCode, exit_code
from obs_autocrop.cli import commands
from obs_autocrop.cli.console import ConsoleInteraction
from obs_autocrop.config import DEFAULT_CONFIG_PATH


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="obs-autocrop",
                                 description="OBS のカメラ映像を ArUco マーカーで計測し、台形補正・クロップ・配置を行う")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="設定ファイル（既定 ./config.toml）")
    ap.add_argument("--yes", "-y", action="store_true", help="確認をすべて「はい」で進める")
    ap.add_argument("-v", "--verbose", action="store_true", help="エラー時にトレースバックを表示する")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="group", required=True, metavar="COMMAND")

    dev = sub.add_parser("devices", help="カメラの一覧・コントロール").add_subparsers(dest="cmd", required=True)
    p = dev.add_parser("list", help="カメラの候補と識別子を表示する")
    p.add_argument("--snippet", action="store_true", help="config.toml に貼れる [camera] の例も表示する")
    p.set_defaults(func=commands.devices_list)
    p = dev.add_parser("controls", help="V4L2 コントロールの一覧（[camera.controls] と比べる）")
    p.add_argument("--node", help="デバイス（省略時は config.toml の [camera]）")
    p.set_defaults(func=commands.devices_controls)

    mk = sub.add_parser("markers", help="マーカーの生成").add_subparsers(dest="cmd", required=True)
    p = mk.add_parser("generate", help="印刷用の PDF と PNG を作る")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--size-mm", type=float, help="マーカーの 1 辺（mm）")
    g.add_argument("--view", help="カメラに写る範囲 幅x高さ（mm）から推奨サイズを計算する")
    p.add_argument("--target-px", type=int, help="--view のとき、マーカーが写る大きさ（px）")
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--out", help="出力先（既定は状態ディレクトリの markers/）")
    p.set_defaults(func=commands.markers_generate)

    obs = sub.add_parser("obs", help="OBS の状態").add_subparsers(dest="cmd", required=True)
    p = obs.add_parser("inspect", help="シーンコレクションのファイルを読んで表示する（OBS の起動は不要）")
    p.set_defaults(func=commands.obs_inspect)
    p = obs.add_parser("status", help="起動中の OBS の状態を表示する（websocket）")
    p.set_defaults(func=commands.obs_status)
    return ap


def main(argv: list[str] | None = None, *, platform=None, connect=None, ui: ConsoleInteraction | None = None) -> int:
    """platform・connect・ui はテスト用の差し替え。"""
    args = build_parser().parse_args(argv)
    ui = ui or ConsoleInteraction(yes=args.yes)
    ctx = commands.Context(args.config, ui, args.verbose, platform, connect)
    try:
        return int(args.func(ctx, args) or 0)
    except KeyboardInterrupt:
        ui.warn("中断しました")
        return int(ExitCode.CANCELLED)
    except Exception as e:  # 例外 → 終了コード
        code = exit_code(e)
        if isinstance(e, ConsistencyError):
            ui.warn("整合チェックに失敗しました:")
            for p in e.problems:
                ui.warn(f"  - {p}")
        else:
            ui.warn(f"{type(e).__name__}: {e}")
        if args.verbose:
            traceback.print_exc(file=ui.err)
        return int(code)


if __name__ == "__main__":
    sys.exit(main())
