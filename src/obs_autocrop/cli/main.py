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
from obs_autocrop.obsctl.layout import ANCHORS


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

    def add_mode(p):
        p.add_argument("--mode", choices=["bbox", "perspective"],
                       help="bbox: 補正なし（外接矩形） / perspective: 台形補正（既定は [perspective] enabled）")

    def add_from(p):
        p.add_argument("--from", dest="src", type=Path, help="計測結果のファイル（既定は最新）")

    def add_transition(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--transition", dest="transition", action="store_const", const="yes",
                       help="Studio モードでトランジションも行う")
        g.add_argument("--no-transition", dest="transition", action="store_const", const="no",
                       help="トランジションしない（確認もしない）")

    p = sub.add_parser("measure", help="カメラで計測し、外接矩形と台形補正の R・行列を求めて保存する（OBS 終了中）")
    p.add_argument("--runs", type=int, default=1, help="デバイスを開き直して計測する回数（ばらつきの確認）")
    p.add_argument("--label", default="", help="計測結果に付ける名前")
    p.set_defaults(func=commands.measure)

    p = sub.add_parser("apply", help="計測結果を OBS に適用する（射影補正・クロップ・配置。OBS 起動中）")
    add_from(p)
    add_mode(p)
    p.add_argument("--no-layout", action="store_true", help="配置をしない")
    p.add_argument("--anchor", choices=ANCHORS, help="配置の基準（既定は [layout] anchor）")
    add_transition(p)
    p.add_argument("--force", action="store_true", help="整合チェックの失敗を警告にとどめて適用する")
    p.set_defaults(func=commands.apply)

    p = sub.add_parser("verify", help="補正後の映像でマーカーを再検出して確認する（OBS 起動中、配信・録画なし）")
    add_from(p)
    add_mode(p)
    p.add_argument("--tol", type=float, help="四隅の許容差 px（既定は [verify] tol）")
    p.add_argument("--scale-tol", type=float, help="一様な倍率差の許容（既定は [verify] scale_tol）")
    p.add_argument("--residual-tol", type=float, help="倍率差を除いた残差の許容 px（既定は [verify] residual_tol）")
    p.set_defaults(func=commands.verify)

    p = sub.add_parser("layout", help="カメラのシーンアイテムを自動配置する（OBS 起動中）")
    p.add_argument("--anchor", choices=ANCHORS, help="配置の基準（既定は [layout] anchor）")
    add_transition(p)
    p.set_defaults(func=commands.layout)

    p = sub.add_parser("perspective", help="射影補正のフィルタの管理（OBS 起動中）")
    p.add_argument("action", choices=["status", "install", "reinstall", "on", "off", "remove"])
    p.set_defaults(func=commands.perspective)

    p = sub.add_parser("run", help="統合フロー: 計測 → OBS の起動 → 適用 → 確認 → 配置（OBS 終了中から）")
    p.add_argument("--no-launch", action="store_true", help="OBS を起動せず、ユーザーが起動するのを待つ")
    p.add_argument("--wait-timeout", type=float, default=120.0, help="--no-launch で起動を待つ秒数")
    p.add_argument("--no-verify", action="store_true", help="確認（verify）をしない")
    p.add_argument("--no-layout", action="store_true", help="配置をしない")
    p.add_argument("--write", action="store_true",
                   help="シーンファイルを更新する（device_id、未指定の解像度・ピクセルフォーマット。バックアップあり）")
    p.add_argument("--runs", type=int, default=1, help="計測の回数")
    p.add_argument("--label", default="", help="計測結果に付ける名前")
    add_mode(p)
    p.add_argument("--anchor", choices=ANCHORS, help="配置の基準（既定は [layout] anchor）")
    add_transition(p)
    p.add_argument("--force", action="store_true", help="整合チェックの失敗を警告にとどめて適用する")
    p.add_argument("--no-adjust", action="store_true", help="最後に微調整モードに入らない（対話できないときは入らない）")
    p.set_defaults(func=commands.run)

    p = sub.add_parser("adjust", help="微調整モード: クロップを 1 行ずつのコマンドで変える（OBS 起動中）")
    add_from(p)
    add_mode(p)
    p.add_argument("--anchor", choices=ANCHORS, help="配置の基準（既定は [layout] anchor）")
    add_transition(p)
    p.set_defaults(func=commands.adjust)

    p = sub.add_parser("gui", help="GUI を開く（Phase 3。いまは --mock の画面モックのみ）")
    p.add_argument("--mock", action="store_true", help="機能なしの画面モック（OBS・カメラに触れない。デザインレビュー用）")
    p.set_defaults(func=commands.gui)

    p = sub.add_parser("restore", help="適用前の状態（スナップショット）に戻す（OBS 起動中）")
    p.add_argument("file", nargs="?", type=Path, help="スナップショットのファイル（省略時は最新）")
    p.add_argument("--list", action="store_true", help="スナップショットの一覧を表示する")
    p.set_defaults(func=commands.restore)
    return ap


def main(argv: list[str] | None = None, *, platform=None, connect=None, ui: ConsoleInteraction | None = None,
         settle_s: float = 0.5) -> int:
    """platform・connect・ui・settle_s はテスト用の差し替え。"""
    args = build_parser().parse_args(argv)
    ui = ui or ConsoleInteraction(yes=args.yes)
    ctx = commands.Context(args.config, ui, args.verbose, platform, connect, settle_s)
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
