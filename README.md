# obs-autocrop

ArUco マーカーで OBS のカメラ映像を計測し、台形補正（射影補正）・クロップ・シーン内の配置を自動で行うツール（CLI `obs-autocrop` と GUI `obs-autocrop gui`）。
設計方針は [PLAN.md](PLAN.md)、CLI の設計は [docs/DESIGN_phase2.md](docs/DESIGN_phase2.md)、GUI の設計は [docs/DESIGN_phase3.md](docs/DESIGN_phase3.md)（操作の流れは [docs/UI_FLOW_phase3.md](docs/UI_FLOW_phase3.md)）を参照。

## セットアップ

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,gui]'    # GUI を使わない場合は '.[dev]'
cp config.example.toml config.toml       # 環境に合わせて編集
.venv/bin/pytest
```

システム側の前提: Ubuntu 22.04 / 24.04、OBS Studio 28 以降、`v4l-utils`。台形補正を使う場合は obs-shaderfilter（[docs/install-shaderfilter.md](docs/install-shaderfilter.md)）。

## 使い方（GUI）

```sh
obs-autocrop gui          # GUI（PyQt6。extras gui が必要）
obs-autocrop gui --mock   # 画面だけ（OBS・カメラ・設定ファイルに触れない）
```

どのディレクトリからでも起動できるコマンド `obs-autocrop-gui` を入れる場合（既定の置き場所は `~/.local/bin`）:

```sh
./install.sh                     # .venv に '.[gui]' を入れ、~/.local/bin/obs-autocrop-gui とランチャー・アイコンを置く
./install.sh --bin-dir DIR       # 置き場所を変える。--config FILE で設定ファイル（既定はリポジトリの config.toml）
./install.sh --no-desktop        # アプリの一覧に出すランチャー（~/.local/share/applications）とアイコンは置かない
./install.sh --uninstall         # 起動用のスクリプト・ランチャー・アイコンを消す（.venv は残す）
obs-autocrop-gui [--mock]        # 起動（OBS_AUTOCROP_CONFIG で設定ファイルを一時的に変えられる）
```

カメラのプレビュー（マーカーの検出を重ねる）→ 計測 → OBS の起動 → 適用 → 確認 → 微調整（映す範囲のスピンボックス、台形補正の四隅のドラッグ）を 1 つの画面で行う。
OBS の出力のプレビュー（グリッド付き）、取り消し（直前の操作・作業の開始時）、マーカーの生成、シーンファイルの書き込みも GUI からできる。
手順は **[docs/manual-test-gui.md](docs/manual-test-gui.md)**。

## 使い方（CLI）

`pip install -e .` で `obs-autocrop` コマンドが入る（`python -m obs_autocrop` でも可）。設定は `./config.toml`（`--config` で変更）。
手順の詳細は **[docs/manual-test.md](docs/manual-test.md)**。いちばん簡単な流れは、マーカーを置き、OBS を終了してから:

```sh
obs-autocrop run      # 計測 → OBS の起動 → 適用 → 確認 → 配置 → 微調整
```

コマンドの一覧:

```sh
obs-autocrop devices list [--snippet]      # カメラの候補と識別子（config.toml の [camera] の例）
obs-autocrop devices controls              # V4L2 コントロール（[camera.controls] と比べる）
obs-autocrop markers generate --size-mm 30 # 印刷用のマーカー（既定の出力先は ~/.local/state/obs-autocrop/markers/）
obs-autocrop obs inspect                   # シーンコレクションのファイルを読んで表示（OBS 停止中でも可）
obs-autocrop obs status                    # 起動中の OBS の状態（フィルタ・クロップ・射影補正・配置）
obs-autocrop measure [--runs N]            # 計測（OBS 終了中）。外接矩形と台形補正の R・行列を保存
obs-autocrop apply [--mode bbox|perspective] [--anchor A] [--transition]   # 適用（OBS 起動中）。適用前の状態を保存
obs-autocrop verify                        # 補正後の映像で再検出して判定（OK / OK_SCALED / NG）
obs-autocrop layout [--anchor A]           # 配置だけ
obs-autocrop perspective status|install|reinstall|on|off|remove   # 射影補正のフィルタの管理
obs-autocrop restore [FILE | --list]       # 適用前の状態に戻す（省略時は最新）
obs-autocrop run [--no-launch] [--write]   # 統合フロー: 計測 → OBS の起動 → 適用 → 確認 → 配置（OBS 終了中から）
obs-autocrop adjust                        # 微調整モード（x+2 / w-10 / set X Y W H / reset / save / q）
```

OBS を変更するコマンドは実行前に確認する（`--yes` で省略）。状態ファイルは `~/.local/state/obs-autocrop/`（最新の計測結果、履歴、スナップショット、画像、`log.jsonl`）。

終了コード: 0 正常、1 判定 NG、2 設定、3 OBS の状態、4 整合チェック、5 カメラ・計測、6 中止（docs/DESIGN_phase2.md 3.5）。

## 実験（Phase 1、記録）

Phase 1 で使った実験スクリプト。処理は CLI（`src/obs_autocrop/app/`）に移しており、ここは記録として残している（[docs/manual-test-phase1.md](docs/manual-test-phase1.md)）。

| スクリプト | 内容 | 状態 |
|---|---|---|
| `experiments/e0_inspect.py` | 実環境の検査（読み取り専用。出力は `experiments/out/`） | 完了 |
| `experiments/e3_devices.py` | カメラの恒久識別 | 完了 |
| `experiments/e2_scene_file.py` | シーンコレクションの読み書き | 完了 |
| `experiments/e1_websocket.py` | websocket 通信 | 完了 |
| `experiments/e4_aruco.py` | ArUco 認識（マーカー生成、計測、OBS への適用） | 完了 |
| `experiments/e5_layout.py` | シーンアイテムの自動配置（PLAN.md 14章、Phase 1 の後に追加） | 完了 |
| `experiments/p0_shaderfilter.py` | P0: obs-shaderfilter の実機確認（射影補正の基礎技術確認。PLAN.md 12章・15章、[docs/PLAN_perspective.md](docs/PLAN_perspective.md)） | 完了 |
| `src/obs_autocrop/vision/homography.py` | P2: 射影変換の計算（単体テスト `tests/test_homography.py`、OBS 不要） | 完了 |
| `experiments/p1_perspective.py` | P1: カメラのソースへの射影補正フィルタの追加と行列の設定（配信・録画中の更新を含む） | 完了 |
| `experiments/p3_perspective.py` | P3: 射影補正の実機での総合確認（計測 → 行列 → Crop/Pad に R → 自動配置） | 完了 |

結果は [PLAN.md](PLAN.md) の 13章に記録する。

射影補正（台形補正）の企画は [docs/PLAN_perspective.md](docs/PLAN_perspective.md)。

## 検証用ツール

`tools/rtmp_sink.py`（標準ライブラリのみ、ffmpeg / ffprobe が必要）

```sh
# ローカルで RTMP を受信して experiments/out/rtmp-<時刻>.flv に保存する
# OBS の配信設定: サービス=カスタム、サーバー=rtmp://127.0.0.1:1935/live、ストリームキー=test
python3 tools/rtmp_sink.py serve            # --discard で保存しない、--loop で接続を待ち続ける

# 映像ファイル（受信した FLV や OBS の録画）のタイムスタンプの欠落を調べる
python3 tools/rtmp_sink.py analyze FILE
```

`tools/fix_scale_ref.py`: OBS のキャンバスのサイズを変えた後、Studio モード（シーンを複製）でプログラム側の配置がずれる問題を修正する（各シーンアイテムの `scale_ref` をキャンバスに合わせる）。既定は dry-run、`--write` で書き込む（OBS 終了中のみ、書き込み前にバックアップ）。

```sh
.venv/bin/python tools/fix_scale_ref.py            # 差分を表示
.venv/bin/python tools/fix_scale_ref.py --write    # 書き込む
```

生成済みの PDF（4 枚のマーカー、A4 横・B4 横の四隅に置いたシート）は [markers/](markers/)。

`tools/make_icon.py`: アプリのアイコン（`src/obs_autocrop/gui/resources/obs-autocrop.svg`）を、Inkscape で編集した SVG（既定 [`assets/aruco-corners.svg`](assets/aruco-corners.svg)）から作る。図形だけを取り出し、編集情報を除いて書き出し、元と描画が一致するか確かめる。

```sh
.venv/bin/python tools/make_icon.py [SRC]
```

`tools/corner_sheets.py`: 対象の範囲（A4 横・B4 横など）の四隅にマーカーを置いた印刷用 PDF。各マーカーの黒枠の外側の角が範囲の角にちょうど来る。マーカーの白い余白が範囲の外にはみ出すため、範囲より大きな用紙（既定 A3 横）に印刷する。縦横の 100mm のスケールで印刷倍率を確認する。

```sh
.venv/bin/python tools/corner_sheets.py                                  # A4 横・B4 横（JIS）を A3 横に、30mm
.venv/bin/python tools/corner_sheets.py --area A4 --page A3 --size-mm 25  # 出力先は ~/.local/state/obs-autocrop/markers/
```

## ライセンス

GPL-3.0-or-later（[LICENSE](LICENSE)）。
依存する `obsws-python` と `PyQt6` が GPL-3.0-only のため、GPL v3 互換のライセンスとしている。
