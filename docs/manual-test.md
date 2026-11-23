# 手動テスト手順（CLI `obs-autocrop`）

マーカーで計測し、OBS のカメラ映像に台形補正・クロップ・配置を行う手順。Phase 2 の CLI を使う。
設計は [DESIGN_phase2.md](DESIGN_phase2.md)、仕様は [PLAN.md](../PLAN.md)。
Phase 1 の実験スクリプトを使う旧版の手順は [manual-test-phase1.md](manual-test-phase1.md)。

以下、コマンドは `obs-autocrop` と書く（リポジトリの venv なら `.venv/bin/obs-autocrop`、`python -m obs_autocrop` でも可）。
設定ファイルは `./config.toml`（`--config` で変更）。

---

## 1. 準備（初回のみ）

### 1.1 インストールと設定

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp config.example.toml config.toml
```

`config.toml` を環境に合わせて編集する（[config.example.toml](../config.example.toml) のコメント参照）。

| セクション | 内容 | 調べ方 |
|---|---|---|
| `[camera]` | カメラの識別子（by-id など） | `obs-autocrop devices list --snippet` の出力を貼る |
| `[camera.controls]` | 固定するコントロール（zoom・pan・tilt など） | `obs-autocrop devices controls` |
| `[target]` | OBS のカメラのソース名、Crop/Pad フィルタ名 | `obs-autocrop obs inspect` |
| `[perspective] enabled` | 台形補正を使うか（`true` / `false`） | — |
| `[layout] anchor` | 配置: `top-center`（中央揃え）/ `top-left`（左寄せ）/ `top-right`（右寄せ） | — |

設定の誤りは `[セクション] キー: …` の形で表示され、終了コード 2 で止まる。知らないキーは警告が出る。

### 1.2 OBS 側

- OBS の「ツール → WebSocket サーバー設定」でサーバーを有効にする（パスワードは OBS の設定から自動で読む）。
- カメラのソースに Crop/Pad フィルタを追加しておく。
- 台形補正を使う場合:
  1. obs-shaderfilter を導入する（[install-shaderfilter.md](install-shaderfilter.md)）。
  2. OBS を起動した状態で、射影補正のフィルタを追加する（カメラのソースの先頭。単位行列＝素通し）。

     ```sh
     obs-autocrop perspective install
     ```

     `run` の途中でも、フィルタがなければ追加するか確認される。

状態の確認（OBS 起動中）: `obs-autocrop obs status`（フィルタの順序、射影補正、クロップ、配置）。

### 1.3 マーカー

```sh
obs-autocrop markers generate --size-mm 30     # 既定の出力先 ~/.local/state/obs-autocrop/markers/（--out で変更）
```

- 等倍（100%、ページに合わせない）で印刷し、ページ下の 50mm のスケールを定規で確認する。
- 灰色の線で切り取る（白い余白は残す）。
- 大きいほどピンぼけや反射に強い。台形補正で縦横比をマーカーから推定する場合は、マーカーが 100px 以上に写る大きさにする（4K で 30mm なら約 230px）。

---

## 2. いちばん簡単な流れ: `run`

1. **マーカーを置く**: 切り取りたい範囲の四隅に 1 枚ずつ。黒い四角の角を範囲の角にぴったり合わせ、マーカーは範囲の内側に置く。ID・向きは自由。四隅は長方形になるように置く。
2. **OBS を終了する**（計測でカメラを使うため）。
3. 実行する:

   ```sh
   obs-autocrop run
   ```

| 手順 | 内容 |
|---|---|
| 1/7 計測 | カメラで計測し、外接矩形と台形補正の R・行列を求めて保存 |
| 2/7 シーンファイルの確認 | `device_id` などの更新が必要か表示（`--write` で書き込む。バックアップあり。`framerate` は書かない） |
| 3/7 OBS の起動と接続 | OBS を起動して接続を待つ（`--no-launch` なら自分で起動するのを待つ） |
| 4/7 射影補正のフィルタの確認 | 台形補正のとき、フィルタがなければ追加、古ければ作り直すか確認 |
| 5/7 適用 | 整合チェック → 適用前の状態を保存 → 行列・クロップを設定 |
| 6/7 確認（verify） | 台形補正のとき、補正後の映像でマーカーを再検出して判定（配信・録画中は省略） |
| 7/7 配置 | `[layout] anchor` で配置。Studio モードならトランジションするか確認 |
| 微調整モード | 対話できる端末なら最後に入る（`--no-adjust` で省略。4 章） |

4. OBS のプレビューで確認する（直線がまっすぐ・比率・四隅）。Studio モードならトランジションしてプログラムも確認する。
5. マーカーを片付ける。

主なオプション:

| オプション | 内容 |
|---|---|
| `--yes` / `-y`（`run` の前に書く） | 確認をすべて「はい」で進める（`obs-autocrop --yes run`） |
| `--no-launch` | OBS を起動せず、ユーザーが起動するのを待つ |
| `--mode bbox` / `--mode perspective` | 補正なし / 台形補正（既定は `[perspective] enabled`） |
| `--anchor top-center` など | 配置（既定は `[layout] anchor`） |
| `--transition` / `--no-transition` | Studio モードのトランジションを確認せずに行う / 行わない |
| `--runs 3` | 計測を繰り返してばらつきを確認する（±1px を超えると警告） |
| `--write` | シーンファイルを更新する |
| `--no-verify` / `--no-layout` / `--no-adjust` | 各手順を省略する |

---

## 3. 個別のコマンドで行う流れ

| # | OBS | 操作 | コマンド |
|---|---|---|---|
| 1 | 終了中 | マーカーを置き、計測する | `obs-autocrop measure [--runs 3] [--label test1]` |
| 2 | — | OBS を起動する | （自分で起動） |
| 3 | 起動中 | 適用する（整合チェック → 保存 → 行列・クロップ → 配置） | `obs-autocrop apply` |
| 4 | 起動中 | 確認する（台形補正のとき） | `obs-autocrop verify` |
| 5 | 起動中 | 微調整する（任意） | `obs-autocrop adjust` |
| 6 | 起動中 | 目視で確認し、マーカーを片付ける | — |

- `measure` の出力: 外側の四隅、外接矩形、台形補正の R・縦横比・傾き、補正の予測（四隅のずれ）、警告、保存先と画像（`images/*-measure.jpg` は検出結果、`*-rectified-sim.jpg` は補正の予測で緑の枠が R）。
- `apply` は確認のあと、整合チェックで Crop/Pad を一瞬外す（素のサイズの確認）。適用前の状態の保存先（スナップショット）を表示する。
- `verify` は Crop/Pad を数秒外して原寸で撮る（その間、出力にクロップ前の映像が映る。配信・録画中は実行できない）。
- 配置だけやり直す: `obs-autocrop layout [--anchor top-right]`。

---

## 4. 微調整モード（`adjust`）

```sh
obs-autocrop adjust          # run の最後にも入る
```

| 入力 | 動作 |
|---|---|
| `x+2` / `y-1` / `w+10` / `h-4` | 各値を増減する |
| `x=100` | 1 つの値を指定する |
| `set X Y W H` | 4 つをまとめて指定する |
| `show` | 現在値と計測値を表示する |
| `reset` | 計測値に戻す |
| `save` | 現在値を計測結果として保存する（次の `apply` で使われる） |
| `help` / `?` | 使い方 |
| `q` | 終了する（Studio モードならトランジションするか確認） |

- 入力のたびに OBS のクロップを変え、配置もやり直す。フレームの外に出る値は範囲内に収める。
- 台形補正で `save` しても、計測した R は残る（`verify` は計測した R と比べる）。
- 開始前の状態は保存される（`restore` で戻せる）。

---

## 5. 再適用・元に戻す

- **マーカーなしで再適用**（機材の配置が変わっていない場合）: OBS を起動して `obs-autocrop apply`（最新の計測結果を使う。`--from <ファイル>` で履歴から選べる）。
- **元に戻す**: `obs-autocrop restore`（最新のスナップショット）、`obs-autocrop restore --list`（一覧）、`obs-autocrop restore <ファイル>`。射影補正（行列・有効状態）、Crop/Pad、シーンアイテムの配置をまとめて戻す。
- **補正なしに切り替え**: `obs-autocrop apply --mode bbox`（射影補正のフィルタは無効になる）。射影補正のフィルタを外すには `obs-autocrop perspective remove`。

---

## 6. 結果の見方

### 6.1 `verify` の判定

| 判定 | 意味 |
|---|---|
| `OK` | 四隅が 1px 以内で一致（`[verify] tol`） |
| `OK_SCALED` | 形は一致。倍率差（0.5% 以内）と、それを除いた残差（2px 以内）がある。オートフォーカスでピントの位置が計測時と変わると出る（倍率だけでなくレンズ歪みもわずかに変わるため） |
| `NG` | 四隅がずれている。計測し直すか、カメラ・マーカーが動いていないか確認する |

角ごとのずれ（左上・右上・右下・左下）も表示される。許容は `[verify] tol` / `scale_tol` / `residual_tol`、または `--tol` / `--scale-tol` / `--residual-tol` で変えられる。

### 6.2 よく出る警告

| 警告 | 意味・対処 |
|---|---|
| `（補正なしの場合の注意。台形補正では問題なし）傾き: …` | 台形補正では想定どおり。補正なしで使う場合はマーカーの並びが軸と平行でない |
| `target_mm の縦横比 … とマーカーからの推定 … が … 違います` | `[perspective] target_mm` が今の対象面と違う。対象面を替えたら更新するか削除する（採用値はマーカーの推定値なので補正には影響しない） |
| `縦横比の推定の残差が大きい` | 紙の浮き・反り、マーカーの検出不良。置き方を見直す |
| `補正後の矩形が…収まらないため…縮小しました` | 補正後の R がフレームに入りきらない。カメラを引くか対象面を中央に寄せる |
| `面内の回転が大きすぎます` | 四隅の割り当てができない（±35° まで）。カメラかマーカーの向きを直す |

### 6.3 終了コード

| コード | 意味 | 主な例 |
|---|---|---|
| 0 | 正常 | |
| 1 | 判定が NG | `verify` の NG、`measure --runs` のばらつきが ±1px 超 |
| 2 | 設定 | `config.toml` の誤り、`--size-mm` の指定漏れ |
| 3 | OBS の状態 | 起動中に `measure`、未起動で `apply`、配信・録画中の `verify` |
| 4 | 整合チェック | フィルタの順序、`device_id`、素のサイズ、シェーダーの版（`--force` で警告のみ） |
| 5 | カメラ・計測 | カメラが見つからない、マーカーが 4 枚そろわない |
| 6 | 中止 | 確認で「いいえ」、対話できない端末で `--yes` なし |

`-v` を付けるとエラーのトレースバックも表示する。

---

## 7. 試すとよい条件

- マーカーの位置（広い・狭い、縦長・横長）、向き、ID と隅の組み合わせを変える。
- 照明を変える（反射、暗い）。
- カメラの傾きを変える（台形の強さ）。
- `[layout] anchor` を 3 種類とも試す。
- `--mode bbox` と `--mode perspective` を比べる。
- `--runs 3` で計測のばらつきを確かめる。
- `apply` → `restore` → `apply` の往復。

## 8. 記録

- 状態ファイルは `~/.local/state/obs-autocrop/`（`[app] state_dir` で変更）:
  - `last_measurement.json`（最新の計測結果）、`history/`（履歴）、`snapshots/`（適用前の状態）
  - `images/`（計測・確認の画像）、`logs/`（OBS の出力）、`log.jsonl`（操作の記録）
- 想定外の挙動や新しく分かったことは [PLAN.md](../PLAN.md) の 13章に記録する。
