# Phase 2 設計: CLI と統合フロー

> ステータス: **実装完了（2026-11-23、段階 2-1〜2-6）**。仕様の正は [PLAN.md](../PLAN.md)。本書は Phase 2 の構造（モジュール・クラスの分け方、処理の流れ、判定の基準）を定める。
> 前提: Phase 1（E0〜E4、射影補正の基礎技術確認 P0〜P3）完了。実験スクリプト（`experiments/`）で確認した処理をライブラリにまとめ、1 つの CLI（`obs-autocrop`）から使えるようにする。

---

## 1. 目的と決定事項

- 計測 → 台形補正（任意）→ クロップ → 配置 → 確認を、1 つのコマンド（`obs-autocrop run`）で行えるようにする。個々の手順も単独のコマンドで行える。
- 処理の本体はライブラリ（`app/`）に置き、CLI（Phase 2）と GUI（Phase 3）の両方から使う。

2026-11-23 に決定した事項（PLAN.md 8章にも記録）:

| # | 論点 | 決定 |
|---|---|---|
| 1 | `framerate` を JSON に書くか（9.1） | 書かない。シーンファイルに書くのは解像度とピクセルフォーマットだけ（OBS のプロパティ画面で OK を押すと `-1` に戻るため） |
| 2 | オートフォーカスによるずれ（7.3） | `verify` で四隅のずれを「一様な拡大縮小」と「それ以外（残差）」に分けて判定する。残差 1px 以内かつ倍率差 0.5% 以内なら合格（6.1） |
| 3 | 微調整モードの対象 | Phase 2 はクロップ（補正なしは外接矩形、台形補正は R）のみ。変えるたびに自動配置もやり直す。四隅の手動微調整は Phase 3 の GUI |
| 4 | OBS の起動 | `run` が起動する（終了はユーザー）。`--no-launch` で起動せず、ユーザーが起動するのを待つ |

---

## 2. レイヤーと依存の向き

```
 ┌──────────────────────────────────────────────┐
 │ 表示層   cli/（Phase 2）   gui/（Phase 3）      │  引数・表示・確認の UI だけを持つ
 └───────────────┬──────────────────────────────┘
                 │ 呼ぶ（Interaction を渡す）
 ┌───────────────▼──────────────────────────────┐
 │ アプリ層  app/                                 │  手順（サービス）、設定、状態の保存
 │   settings  store  session  measure  apply     │
 │   verify  adjust  run  interaction  errors     │
 └──────┬──────────────┬──────────────┬─────────┘
        │              │              │
 ┌──────▼─────┐ ┌──────▼──────┐ ┌─────▼────────┐
 │ obsctl/     │ │ vision/      │ │ platforms/    │  既存（Phase 1）
 │ OBS の操作   │ │ 計測・計算    │ │ OS 依存       │
 └──────┬─────┘ └──────┬──────┘ └─────┬────────┘
        └──────────────┴──────────────┴──→ models.py（データの型・例外）
```

- 依存は上から下への一方向。`app/` は `cli/` を知らない。`obsctl/`・`vision/`・`platforms/` は `app/` を知らない。
- OS に依存する処理（カメラの列挙、v4l2-ctl、OBS の設定の場所、状態ファイルの場所）は `platforms/` に閉じ込める（PLAN.md 3.1）。
- 表示層とアプリ層の間は `Interaction`（3.6）で切り離す。アプリ層は `print` や `input` を直接使わない。

---

## 3. モジュールとクラス

### 3.0 一覧

| モジュール | 新規/既存 | 主なクラス・関数 | 役割 |
|---|---|---|---|
| `app/settings.py` | 新規 | `AppConfig` ほか | `config.toml` を型付きで読み、既定値と検証を行う |
| `app/store.py` | 新規 | `StateStore`、`MeasurementRecord`、`Snapshot` | 計測結果と適用前の状態の保存・読み込み |
| `app/session.py` | 新規 | `ObsSession`、`ObsStatus` | 対象ソース（カメラ）に対する OBS の操作をまとめる |
| `app/measure.py` | 新規 | `Measurer` | カメラで計測し、外接矩形と R・行列を求める（OBS 停止中） |
| `app/apply.py` | 新規 | `Applier`、`ApplyResult` | 整合チェック、スナップショット、行列・クロップ・配置の適用 |
| `app/verify.py` | 新規 | `Verifier`、`VerifyResult` | 補正後の映像でマーカーを再検出して判定する |
| `app/adjust.py` | 新規 | `AdjustSession`、`parse_command` | 微調整モード（コマンドの解釈と適用） |
| `app/run.py` | 新規 | `RunFlow`、`RunOptions` | 統合フロー（手順の順序と分岐） |
| `app/interaction.py` | 新規 | `Interaction`（Protocol）、`AutoInteraction` | 表示・確認の抽象 |
| `app/errors.py` | 新規 | `AppError` ほか | アプリ層の例外と終了コード |
| `obsctl/launcher.py` | 新規 | `Launcher` | OBS の起動と接続待ち |
| `platforms/base.py` | 追加 | `AppPaths`（Protocol） | 状態・ログの保存先（Linux 実装は XDG） |
| `cli/main.py` | 新規 | `main()`、`build_parser()` | サブコマンドの定義と振り分け |
| `cli/console.py` | 新規 | `ConsoleInteraction` | 端末での表示・確認（`--yes` で確認を省く） |
| `cli/render.py` | 新規 | 表示用の整形関数 | 結果の表を文字列にする |
| `obsctl/ws_client.py` ほか | 既存 | `ObsWs`、`SceneCollection`、`PerspectiveFilter`、`plan_layout` | そのまま使う |
| `vision/*` | 既存 | `capture`、`measure`、`solve`、`warp_like_shader` | そのまま使う |
| `config.py` | 既存 | `load_config` | `settings.py` が内部で使う（辞書のまま読む関数） |

### 3.1 設定: `app/settings.py`

`config.toml`（付録 B）をセクションごとの dataclass に読み込む。未指定は既定値、矛盾は `ConfigError`。

```
AppConfig
 ├─ obs: ObsConfig            config_dir, launch_cmd, extra_args, collection, scene, ready_timeout_s
 │   └─ websocket: WebsocketConfig   host, port, password（空なら OBS の config.json から）
 ├─ target: TargetConfig      source_name, source_uuid, filter_name
 ├─ camera: CameraConfig      identity（CameraIdentity）, device_id_mode, format, controls
 ├─ markers: MarkersConfig    dictionary, ids, target_px, quiet_zone_cells
 ├─ measure: MeasureConfig    warmup_frames, measure_frames, min_valid, margin_px, skew_tol_ratio, adaptive_win_*
 ├─ perspective: PerspectiveConfig  enabled, filter_name, shader_path, aspect_source, target_mm, aspect_verify, ...
 └─ layout: LayoutConfig      enabled, anchor
```

- `AppConfig.load(path)` が唯一の入口。各サービスは `AppConfig` を受け取り、辞書を直接読まない。
- エラーはどのセクションのどのキーかを示す（例: `[layout] anchor: top-left | top-right | top-center のいずれかにしてください`）。知らないセクション・キーは `warnings` に入れる（打ち間違いの検出）。
- 相対パス（`shader_path`）は設定ファイルの場所を基準にする。
- `mode` プロパティ: `perspective.enabled` から `CropMode.BBOX`（補正なし）か `CropMode.PERSPECTIVE`（台形補正）を返す。

### 3.2 保存: `app/store.py`

```
StateStore(paths: AppPaths)
  save_measurement(rec) -> Path        last_measurement.json と history/<時刻>.json に保存
  load_measurement(path=None) -> MeasurementRecord   省略時は last
  save_snapshot(snap) -> Path          snapshots/<時刻>.json
  load_snapshot(path) -> Snapshot
  log(event: dict)                     log.jsonl に 1 行追記
```

保存先は `AppPaths.state_dir()`（Linux は `$XDG_STATE_HOME/obs-autocrop`、既定 `~/.local/state/obs-autocrop`。`config.toml` の `[app] state_dir` で変えられる）。
ファイル名は `<年月日-時分秒-ミリ秒>.json`。同じ名前があれば `-1`、`-2` … を付ける（上書きしない）。書き込みは一時ファイルに書いてから置き換える。

**`MeasurementRecord`**（JSON、`schema: 1`）: PLAN.md 7.5 を拡張する。

| キー | 内容 |
|---|---|
| `schema`, `timestamp` | 形式の版、日時 |
| `camera` | 識別子（`CameraIdentity`）と解決結果の `node` |
| `format` | 幅、高さ、FourCC、fps |
| `markers` | ID、四隅の割り当て（`positions`）、外側の角、フレーム間の標準偏差、有効フレーム数 |
| `bbox` | 補正なしのクロップ（外接矩形、`CropRect`）と警告 |
| `perspective` | 台形補正の結果（`PerspectiveResult`: 縦横比とその決め方・推定、R、行列、傾き、警告）。計算できなかった場合は `null` |
| `prediction` | 補正の予測（シミュレーションでの再検出の結果） |
| `warnings` | 全体の警告 |

- 計測時には **外接矩形と R・行列の両方** を保存する。モード（補正なし／台形補正）は適用時に選べ、計測し直す必要がない。
- `apply --from-last` はこのファイルを使う（機材の配置が変わらなければマーカーは不要）。

**`Snapshot`**: 適用前の OBS の状態。Phase 1 では `e4-crop-before`・`p3-before`・`e5-transform-before` の 3 種類に分かれていたものを 1 つにまとめる。

| キー | 内容 |
|---|---|
| `source` | 対象ソース名 |
| `perspective` | 射影補正フィルタの有無・有効状態・行列（なければ `null`） |
| `crop` | Crop/Pad の有効状態と設定 |
| `item` | シーンアイテムの変換（位置・拡大率・アライメント） |

`restore FILE` は 3 つをまとめて戻す。

### 3.3 OBS の操作: `app/session.py`

```
ObsSession(cfg: AppConfig, ws: ObsWs)
  status() -> ObsStatus                 接続・ソースサイズ・フィルタの順序・射影補正の状態・クロップ・配置・Studio モード
  raw_size() -> (w, h)                  Crop/Pad を一瞬無効にして素のサイズを取る（P3 と同じ）
  check_consistency(rec, mode) -> list[str]    9.2 の整合チェック（順序、device_id、素のサイズ、シェーダーの版、
                                                補正なしなら射影補正が単位行列か無効であること）
  snapshot() -> Snapshot
  restore(snap)
  set_perspective(matrix | None)        None なら射影補正を無効にする
  set_crop(rect)
  layout(anchor, transition: bool) -> Box
  capture_full(crop_off=True) -> ndarray     verify 用。Crop/Pad を一時的に無効にした原寸のスクリーンショット
  perspective: PerspectiveFilter        既存（install / reinstall / status / remove）
```

- `ObsWs`（websocket の薄いラッパー、既存）の上に「対象ソースに対する操作」をまとめる層。サービスは `ObsWs` を直接使わず `ObsSession` を使う（テストでは偽物に差し替える）。
- `ObsStatus` は `obs status` の表示と、各サービスの前提条件の確認に使う。

**`obsctl/launcher.py`**

```
Launcher(process: ObsProcess, paths: AppPaths, cfg: ObsConfig)
  ensure_stopped()                       起動中なら ObsRunning
  launch() -> Popen                      launch_cmd + --collection/--scene + extra_args。出力は state_dir/logs/obs-<時刻>.log
  wait_connected(timeout) -> ObsWs       wait_ready（207 NotReady を再試行）→ wait_source_size
```

### 3.4 サービス（アプリ層の手順）

各サービスは必要なものをコンストラクタで受け取る（`Platform`、`AppConfig`、`StateStore`、`Interaction`、`ObsSession`）。実機・偽物を差し替えてテストできる。

**`Measurer`**（`app/measure.py`、OBS 停止中）

```
measure(frames=None) -> MeasurementRecord
  1. Launcher.ensure_stopped()
  2. カメラを解決（CameraLocator）、フォーマットを決定（シーンファイルの設定 → [camera.format]、9.1）
  3. コントロールを設定（[camera.controls]）
  4. キャプチャ（vision.capture）→ 検出（vision.detect.measure）
  5. 外接矩形（bbox）を求める
  6. 射影補正の計算（vision.homography.solve。縦横比は aspect_source、既定 markers）と予測（warp_like_shader → 再検出）
     ※ 失敗しても bbox は保存する（perspective = null、警告）
  7. StateStore.save_measurement
```

Phase 1 の `e4_aruco.py measure` の繰り返し計測（±1px の再現性確認）は `--runs` として残す（既定 1）。

**`Applier`**（`app/apply.py`、OBS 起動中）

```
apply(rec, mode, layout=True, anchor=None, transition=False) -> ApplyResult
  1. session.check_consistency(rec, mode)   問題があれば中断（--force で警告のみ）
  2. snapshot = session.snapshot() → StateStore.save_snapshot
  3. mode == PERSPECTIVE: set_perspective(rec.perspective.matrix)、set_crop(rec.perspective.rect)
     mode == BBOX:        set_perspective(None)（あれば無効化）、set_crop(rec.bbox)
  4. ソースサイズがクロップと一致するか確認
  5. layout=True なら session.layout(anchor)。Studio モードなら Interaction.confirm でトランジションを確認
```

**`Verifier`**（`app/verify.py`、OBS 起動中）

```
verify(rec, mode) -> VerifyResult
  1. 配信中・録画中なら中断（Crop/Pad を一時的に外すため出力に映る）
  2. session.capture_full() → 再検出（pad_px 付き）
  3. 期待する四隅（PERSPECTIVE: R の四隅、BBOX: 外接矩形の四隅）と比較し、6.1 の方法で判定
```

`VerifyResult`: `verdict`（`OK` / `OK_SCALED` / `NG`）、残差の最大、倍率差、中心のずれ、マーカーの縦横比、保存した画像のパス。

**`AdjustSession`**（`app/adjust.py`）

- 保存（`save`）の扱い: 台形補正では、計測した R を `perspective.rect_measured` に残し、`perspective.rect`（適用に使うクロップ）を差し替える。`verify` は常に計測した R の四隅と比べる（微調整しても NG にならない）。補正なしは `bbox` を差し替える（`verify` は計測時の四隅と比べる）。
- 入力は `Interaction.prompt()`（1 行。EOF で `None`）。

```
parse_command(line) -> Command          "x+2" "w-10" "set x y w h" "show" "reset" "save" "q"（純粋関数、テスト対象）
AdjustSession(session, rec, mode)
  apply(cmd) -> CropRect                クロップを変えて set_crop → layout をやり直す
  save()                                現在値を MeasurementRecord に反映して保存（bbox か perspective.rect）
```

**`RunFlow`**（`app/run.py`）: 統合フロー（5 章）。各手順を順に呼ぶだけで、手順の中身は上のサービスにある。

### 3.5 例外と終了コード: `app/errors.py`

| 例外 | 意味 | 終了コード |
|---|---|---|
| （正常） | | 0 |
| `VerifyFailed`、計測の再現性 NG | 判定が不合格 | 1 |
| `ConfigError` | 設定の誤り・不足 | 2 |
| `ObsRunning` / `ObsNotRunning` / `ObsTimeout` | OBS の状態が手順の前提と違う | 3 |
| `ConsistencyError` | 整合チェックの失敗（9.2） | 4 |
| `CameraError`（既存）、`MeasurementFailed`（既存）、`PerspectiveError`（既存） | カメラ・計測・計算の失敗 | 5 |
| `Cancelled` | ユーザーが確認で中止 | 6 |

既存の例外（`models.py`、`vision/`、`obsctl/`）はそのまま使い、CLI が終了コードに対応付ける。

### 3.6 表示と確認: `app/interaction.py`

```
class Interaction(Protocol):
    def info(self, msg: str) -> None
    def warn(self, msg: str) -> None
    def step(self, n: int, total: int, title: str) -> None      統合フローの進行表示
    def confirm(self, question: str, default: bool = False) -> bool
    def wait_for(self, message: str, check: Callable[[], bool], timeout: float) -> bool
        ユーザーの操作（OBS の起動・マーカーの設置など）を待つ。check が真になるか、ユーザーが Enter を押すまで
```

- CLI は `ConsoleInteraction`（`--yes` なら `confirm` は常に真）。テストは `AutoInteraction`（あらかじめ決めた答えを返し、表示を記録する）。Phase 3 の GUI はダイアログで実装する。
- 実環境に影響する操作（クロップの一時無効化、トランジション、シーンファイルの書き込み、フィルタの追加）の前は必ず `confirm` を通す（CLAUDE.md のルールをアプリの動作にも適用する）。

---

## 4. CLI

エントリーポイント `obs-autocrop`（`pyproject.toml` の `[project.scripts]`）。`python -m obs_autocrop` でも起動できる。

| コマンド | OBS | 使うもの |
|---|---|---|
| `devices list` / `devices controls` | — | `CameraLocator`、`CameraControls` |
| `markers generate [--size-mm N \| --view WxH]` | — | `vision.markers` |
| `obs inspect` | 停止中でも可 | `SceneCollection` |
| `obs status` | 起動中 | `ObsSession.status` |
| `measure [--runs N] [--label X]` | 停止中 | `Measurer` |
| `apply [--from-last \| --from FILE] [--mode bbox\|perspective] [--no-layout] [--anchor A] [--transition] [--force]` | 起動中 | `Applier` |
| `verify [--tol PX] [--scale-tol RATIO]` | 起動中（配信・録画なし） | `Verifier` |
| `layout [--anchor A] [--transition]` | 起動中 | `ObsSession.layout` |
| `perspective install\|reinstall\|status\|on\|off\|remove` | 起動中 | `PerspectiveFilter` |
| `adjust` | 起動中 | `AdjustSession` |
| `restore FILE` | 起動中 | `ObsSession.restore` |
| `run [--no-launch] [--no-verify] [--no-layout] [--no-adjust] [--write]` | 停止中から | `RunFlow` |

- 共通オプション: `--config`、`--yes`、`-v`。シーンファイルを書き換えるのは `run --write`（と将来の `obs set-device --write`）だけで、既定は差分の表示のみ。
- `--mode` の既定は `config.toml` の `[perspective] enabled`。
- 出力: 人が読む表を表示し、詳細は `StateStore.log` に JSON で残す。

`cli/` の構成:

```
cli/
  __init__.py
  main.py        build_parser()、main(argv) → 例外を終了コードに変換
  commands.py    サブコマンドごとの関数（引数 → サービスの呼び出し → render）
  console.py     ConsoleInteraction
  render.py      結果の表示（計測結果、状態、判定）
```

---

## 5. 統合フロー（`run`）

```
 1. AppConfig を読む。Launcher.ensure_stopped()（起動中なら「OBS を終了してください」で終了）
 2. Measurer.measure()                         カメラの解決・フォーマット・コントロール・計測・計算・保存
 3. （--write のとき）シーンファイルを更新       device_id（device_id_mode に従う）、解像度・ピクセルフォーマット（-1 の場合のみ）
                                               書き込み前に差分の表示・バックアップ・確認
 4. Launcher.launch() → wait_connected()       --no-launch なら Interaction.wait_for で起動を待つ
 5. 射影補正を使う場合: PerspectiveFilter.require_ready()
                       （なければ install を確認、版が古ければ reinstall を確認）
 6. Applier.apply(rec, mode, layout=False)     整合チェック → スナップショット → 行列・クロップ
 7. （PERSPECTIVE かつ --no-verify でない）Verifier.verify()   配信・録画中なら省略して警告
 8. ObsSession.layout(anchor)                  Studio モードならトランジションを確認
 9. （--no-adjust でない）微調整モード
10. 結果の要約を表示（スナップショットのパス＝戻し方を含む）
```

- 途中で失敗した場合、それまでに OBS へ適用した変更は残る。要約にスナップショットのパスと `restore` のコマンドを表示する。
- OBS の終了は行わない（PLAN.md 6.4）。

---

## 6. 判定の詳細

### 6.1 `verify` の判定（オートフォーカスへの対応）

P3 の手動テストで、計測時（OpenCV）と OBS の使用時でピントが変わり、像が一様に 1.00244 倍になって四隅が外側へ 2〜4px ずれた（PLAN.md 13章）。補正の形は正しいため、このずれは許容する（2026-11-15 決定）。

1. 期待する四隅 E（4 点）と検出した四隅 D の対応から、**相似変換（一様な拡大縮小 s と平行移動 t、回転なし）** を最小二乗で求める: `D ≈ s · (E − c) + c + t`（c は E の重心）。
2. 残差 `r = max |D − (s · (E − c) + c + t)|` を求める。
3. 判定:

| 判定 | 条件（既定値） | 意味 |
|---|---|---|
| `OK` | `max |D − E| ≤ tol`（1px） | そのまま一致 |
| `OK_SCALED` | `r ≤ residual_tol`（2px）かつ `|s − 1| ≤ scale_tol`（0.5%）かつ `|t| ≤ residual_tol + |s − 1| × 対角線/2` | 形は一致。オートフォーカスなどによる倍率差（`s` を表示する） |
| `NG` | それ以外 | 形がずれている（計測し直し・設置の確認） |

`tol`・`scale_tol`・`residual_tol` は `[verify]` セクション（新設）と `--tol`・`--scale-tol`・`--residual-tol` で変えられる。

- **2026-11-23 実機で変更**: オートフォーカスでは倍率だけでなくレンズ歪みもわずかに変わり、倍率を除いた残差が 1.3〜1.7px 残った（中心から遠い角ほど大きく、撮るたびに形が変わる）。当初は残差も `tol`（1px）で判定していたが、`OK_SCALED` の残差は別の `residual_tol`（既定 2px）とした（ユーザー判断）。
- 平行移動の許容: 倍率が変わるときのズームの中心は光軸で、四隅の中心と一致しないため、見かけの平行移動が倍率差に比例して出る。許容を `residual_tol + |s − 1| × フレームの対角線の半分` とする。
- P3 の手動テストの値（倍率 1.00244）と 2026-11-23 の実機の値（残差 1.6px）はどちらも `OK_SCALED` になる（単体テスト）。
- 出力には角ごとのずれも表示する。

### 6.2 フォーマットとシーンファイル（PLAN.md 9.1）

- 計測のフォーマット: シーンファイルのソースの設定を優先し、`-1` の項目は `[camera.format]` で補う（既存の `resolve_format`）。
- `run --write` で書き込むのは `device_id`（モードに従う）と、`-1` だった解像度・ピクセルフォーマットだけ。**`framerate` は書かない**（決定 1）。

### 6.3 Studio モード

- クロップと射影補正（ソースのフィルタ）はプレビュー・プログラムの両方に反映される。
- シーンアイテムの配置はプレビューにのみ反映される（E2）。`layout` は Studio モードを検出すると、トランジションを実行するかを `confirm` で尋ねる（`--transition` 指定時は尋ねない）。配信・録画中は既定で「しない」。

---

## 7. テスト方針

- **単体テスト**（外部依存なし）: `settings`（既定値・検証）、`store`（保存と読み込み、`schema`）、`adjust.parse_command`、`verify` の判定（6.1、P3 の実データを含む）、`errors` の終了コード。
- **サービスのテスト**: 偽物を差し替えて実行する。
  - `FakeObs`（`tests/fakes.py`）: `ObsWs` のうち `ObsSession` が使うメソッドを、フィルタ・シーンアイテム・スクリーンショットの状態を持つ偽物として実装する（`test_shader_filter.py` の `FakeWs` を発展させる）。
  - `FakeCaptureBackend`: 合成画像（`test_homography.py` の射影した対象面）を返す。
  - これにより `Measurer → Applier → Verifier` を OBS・カメラなしで通しで確認する。
- **実機での確認**: 各段階のあと、`docs/manual-test.md` を CLI の手順に書き換えて確認する（ユーザーの操作は一つずつ案内する）。

---

## 8. 実装の順序

| 段階 | 内容 | 確認 |
|---|---|---|
| 2-1（**完了** 2026-11-23） | `app/settings`、`app/store`、`AppPaths`、`app/errors`、`app/interaction` | 単体テスト（35 件） |
| 2-2（**完了** 2026-11-23） | `cli/` の骨組みと読み取り専用のコマンド（`devices`、`markers`、`obs inspect`、`obs status`）。`app/session` の接続と `status()`（読み取り）もここで実装 | 単体テスト（12 件、`tests/fakes.py`）、実機で表示 |
| 2-3（**完了** 2026-11-23） | `app/session`、`Measurer`、`Applier`、`Verifier`、コマンド `measure` / `apply` / `verify` / `layout` / `perspective` / `restore` | 偽物での通しのテスト（13 件。`FakeObs` はフィルタの状態に応じた画像を返す）、実機 |
| 2-4（**完了** 2026-11-23） | `Launcher`、`RunFlow`、コマンド `run` | 偽物でのテスト（7 件）、実機（OBS の起動はユーザーの確認後） |
| 2-5（**完了** 2026-11-23） | `AdjustSession`、コマンド `adjust`（`run` の最後にも入る。`--no-adjust`・対話できないときは入らない） | 単体テスト（22 件）、実機（ユーザーが操作） |
| 2-6（**完了** 2026-11-23） | `docs/manual-test.md` を CLI で書き直し（旧版は `docs/manual-test-phase1.md`）、README・PLAN.md を更新 | 手動テスト |

- `experiments/` は Phase 1 の記録として残し、書き換えない（ライブラリの変更で動かなくなった場合は、その旨を README に記す）。
- `config.toml` の互換性: 既存のキーはそのまま使う。新設は `[verify]`（`tol`、`scale_tol`）と `[layout] enabled` のみ。
