# CLAUDE.md

設計方針・仕様の正は [PLAN.md](PLAN.md)。作業前に必ず 0章（実装方針）と 13章（実験結果記録）を確認する。Phase 2 の構成（モジュール・クラス、統合フロー、判定）は [docs/DESIGN_phase2.md](docs/DESIGN_phase2.md)、Phase 3（GUI）の計画は [docs/DESIGN_phase3.md](docs/DESIGN_phase3.md)。

## 進め方
- Phase 1 の実験は E0 → E3 → E2 → E1 → E4 → P0 → P2 → P1 → P3 の順。進捗は PLAN.md 13章を参照（すべて完了。Phase 1 完了。PLAN.md 12章・15章）。
- 実験で「要確認」を確定させたら、13章に追記し、該当する本文も更新する。本文と実環境が違えば実環境を正とする。
- `experiments/` は薄く保ち、ロジックは `src/obs_autocrop/{obsctl,platforms,vision}` に置く。Phase 2 の手順（計測・適用・確認・統合フロー）は `app/`、CLI は `cli/`（表示と確認だけ。`app/` は `print`/`input` を使わず `Interaction` を通す）。GUI（Phase 3）は `gui/`（表示と状態管理だけ。重い処理はワーカースレッド、OBS の操作は作業スレッド 1 本に集める。Qt に依存しない計算は `app/` に置く）。
- OS 依存処理は `platforms/` に閉じ込め、共通層から `pyudev` や `v4l2-ctl` を直接使わない（PLAN.md 3.1）。
- 外部依存のない部分には pytest の単体テストを書く。

## 実環境に触れる操作のルール
- ファイル書き込みは既定 `--dry-run`、`--write` で書き込み。書き込み前にバックアップ。OBS 起動中は書き込まない。
- 次の操作は実行前に必ずユーザーに確認する: シーンコレクションへの `--write`（拒否されることの確認目的でも同様）、OBS の起動、配信・録画中の試験、`v4l2-ctl` によるコントロール変更、物理操作（マーカー設置、USB 抜き差し、再起動、目視確認）。
- OBS の設定ディレクトリ（websocket パスワードを含む）をリポジトリ内へコピーしない。出力ではパスワードをマスクする。

## 実環境（2026-11-08 時点、詳細は PLAN.md 13章）
- Ubuntu 24.04、OBS 32.2.0（PPA、`/usr/bin/obs`）、Python 3.12、OpenCV 5.0
- カメラ: Webcam AC410（USB 2.0）、`/dev/video0` がキャプチャ用。3840×2160 MJPG 30fps で運用（1080p 以上は MJPG 必須）。OBS のキャンバスも 3840×2160
- websocket サーバーは有効（認証あり、パスワードは OBS の config.json から読む）。トレイのアラートは無効にしておく（有効だと接続時にフレームが落ちる）
- OBS の配信先は検証用のローカル RTMP（`rtmp://127.0.0.1:1935/live`、キー `test`）。外部には配信されない
- Studio モード使用（「シーンを複製」オン）。キャンバスのサイズを変えたら `tools/fix_scale_ref.py` で各アイテムの `scale_ref` を合わせる
- OBS の操作（起動・終了・トランジション・プロパティ画面）はユーザーが行う。手順は一つずつ指示する
- カメラの映像は机に対して 180° 回転している（OBS ではシーンアイテムの負のスケールで戻している）
- カメラのフォーカスはオートのまま（ユーザー判断）。`[camera.controls]` で固定するのは zoom / pan / tilt のみ
- カメラを OpenCV で開く計測（`e4_aruco.py snap|measure`）は OBS の終了中に行う

## コマンド
```sh
.venv/bin/pip install -e '.[dev,gui]'
.venv/bin/pytest
.venv/bin/obs-autocrop devices list [--snippet]|devices controls|markers generate --size-mm N|obs inspect|obs status   # Phase 2 の CLI（読み取り）
.venv/bin/obs-autocrop measure [--runs N] [--label X]   # 計測（OBS 終了中）。結果は ~/.local/state/obs-autocrop/
.venv/bin/obs-autocrop apply|verify [--mode bbox|perspective]|layout [--anchor A]|perspective status|install|reinstall|on|off|remove|restore [FILE|--list]   # OBS 起動中。変更系は確認あり（--yes で省略）
.venv/bin/obs-autocrop run [--no-launch] [--write] [--no-verify] [--no-layout] [--no-adjust] [--transition|--no-transition]   # 統合フロー（OBS 終了中から。既定では OBS を起動し、最後に微調整モード）
.venv/bin/obs-autocrop adjust   # 微調整モード（x+2 / w-10 / set X Y W H / reset / save / q）
.venv/bin/obs-autocrop gui [--mock]   # GUI（Phase 3。3-7 時点ですべての操作を実装）。--mock は画面モック（OBS・カメラに触れない）
.venv/bin/python experiments/e0_inspect.py   # 実環境の検査（読み取り専用）
.venv/bin/python experiments/e1_websocket.py status|probe --yes|live --yes   # websocket（probe/live は OBS を一時変更）
.venv/bin/python experiments/e2_scene_file.py inspect|set-device --mode M [--write]|restore BACKUP [--write]|verify   # シーンファイル
.venv/bin/python experiments/e3_devices.py list|check --label X|summary   # カメラ識別
.venv/bin/python experiments/e4_aruco.py markers --size-mm N|snap|measure [--runs 10]   # ArUco（snap/measure は OBS 終了中）
.venv/bin/python experiments/e4_aruco.py controls list|check|set --yes   # カメラコントロール（set は変更）
.venv/bin/python experiments/e4_aruco.py apply --yes|restore-crop FILE --yes   # 計測値の OBS への適用（OBS 起動中）
.venv/bin/python experiments/e5_layout.py status|apply --yes [--anchor A] [--transition]|restore FILE --yes   # シーンアイテムの自動配置
.venv/bin/python experiments/p3_perspective.py measure|apply --yes|verify --yes|restore FILE --yes   # 射影補正の総合（measure は OBS 終了中）
.venv/bin/python experiments/p1_perspective.py status|install --yes|check --yes|live --yes|reinstall --yes|remove --yes   # 射影補正フィルタ（カメラのソース）
.venv/bin/python experiments/p0_shaderfilter.py create|settings|check|error-test|remove --source NAME [--yes]   # shader_filter の実機確認（カメラ以外の画像ソースで）
python3 tools/rtmp_sink.py serve [--discard] [--loop]   # 検証用ローカル RTMP 受信（ffmpeg）
python3 tools/rtmp_sink.py analyze FILE              # 映像ファイルのタイムスタンプ欠落検査
.venv/bin/python tools/fix_scale_ref.py [--write]    # キャンバス変更後の scale_ref 修正（OBS 終了中）
```
実験の出力は `experiments/out/`（git 管理外）。
使い方・手動テストの手順は `docs/manual-test.md`（CLI）。Phase 1 の実験スクリプト版は `docs/manual-test-phase1.md`。

## 現状のメモ（2026-11-28）
- Phase 1（E0〜E4、射影補正の基礎技術確認 P0〜P3）完了。**Phase 2（CLI `obs-autocrop` と統合フロー、段階 2-1〜2-6）完了（2026-11-23）**。作業ブランチ `work/phase2` は main にマージ済み。Phase 3（PyQt6 の GUI）は計画済み（docs/DESIGN_phase3.md、2026-11-28）。作業ブランチ `work/phase3`、段階 3-1（画面モック `obs-autocrop gui --mock`、デザインレビュー済み）完了。3-2（`app/corners.py`、フレーム画像の保存、verify の期待値、`gui` の起動。読み取りのみ）完了。3-3（`Controller` の状態遷移、`TaskWorker`、`GuiInteraction`、OBS の見張りと自動接続）完了。3-4（カメラのライブプレビュー → 計測 → 計測結果の表示、マーカーの生成）完了。3-5（OBS の起動・接続、適用・確認・配置・元に戻す、フィルタの管理、シーンファイルの書き込み、OBS の出力のプレビュー）完了。3-5b（操作の流れの見直し: 取り消し・閉じるときの確認・適用のダイアログ・段階の表示。docs/UI_FLOW_phase3.md）完了。3-6（映す範囲の微調整: スピンボックス → OBS、計測値に戻す、保存）完了。3-7（台形補正の手動調整: 四隅のドラッグ → 行列と R を OBS へ、保存、編集後の verify）完了。次は 3-8（手動テスト手順の GUI 版、README・PLAN.md、main へのマージ）。操作の流れと「途中でやめる」を検討中（docs/UI_FLOW_phase3.md）。リポジトリは GitHub（`origin` = `demitas1/obs-autocrop`、公開）にもある。
- obs-shaderfilter 2.6.1 を `~/.config/obs-studio/plugins/` に導入済み。カメラのソースのフィルタは `[0] Perspective`（`shader_filter`、v1）→ `[1] Crop/Pad` → `[2] Color Correction`（彩度 −0.34）。
- シーン `Scene` の構成（2026-11-16 ユーザー変更）: 下から `Image: bg: test 1`（背景画像、2 倍、(0,0)）、`Video Capture Device (V4L2)`（配置は下記）。以前のテスト用の `Image` ソースは削除済み（`p0_shaderfilter.py` は `--source` 必須に変更）。
- OBS は台形補正を適用した状態（2026-11-23、`obs-autocrop run`）: Perspective に行列が有効、Crop/Pad は R（x=753 y=64 w=2142 h=1529）、配置は top-center（(407,0)-(3432,2160)）。状態ファイルは `~/.local/state/obs-autocrop/`（`obs-autocrop restore --list` でスナップショット一覧）。
- `config.toml` の `[perspective]` は `aspect_source = "markers"`。`target_mm = [250, 174]` は 1 回目の P3 の板の寸法で、今の対象面とは違う（照合の警告が出る。更新か削除）。
- カメラのフォーカスはオートのまま。計測時と OBS の使用時でピントが変わると像の大きさが 0.2〜0.3% 変わり、レンズ歪みもわずかに変わる。`verify` はこれを `OK_SCALED`（倍率差 0.5% 以内、残差 2px 以内）として許容する（PLAN.md 13章・7.3、設計書 6.1）。
- 未決定事項:
  - なし。Phase 2 の決定事項（framerate は書かない、verify の OK_SCALED 判定、微調整はクロップのみ、run が OBS を起動）は PLAN.md 8章・docs/DESIGN_phase2.md 1章
