# Python による OBS クロップ制御（＋ArUco 自動検出）実験 — 企画書（詳細版 v1.3）

> ステータス: 詳細版。Claude Code での実装の指示書として使う。
> 「（要確認）」と記した項目は、実験で実際の挙動を確認してから確定させる。

---

## 0. Claude Code 向けの実装方針

- Phase 1 の実験は **E0 → E3 → E2 → E1 → E4 の順に** 実装する。E0 は実環境の検査（12章）。依存関係の少ないものから進めるため。
  - 2026-11-15 追加: 射影補正（15章）の基礎技術確認として **P0 → P2 → P1 → P3** を Phase 1 に加える（12章）。Phase 1 はこれらの完了をもって完了とする（**2026-11-15 完了**）。
- 実験スクリプト（`experiments/`）は薄く保ち、ロジックは共通モジュール（`obsctl/`、`platforms/`、`vision/`）に置く。Phase 2 と Phase 3 でそのまま再利用するため。
- 実環境のファイルを書き換える処理には、次の3つのルールを守る。
  - 既定は `--dry-run` とし、書き込むには `--write` を明示する。
  - 書き込む前に必ずバックアップを取る。
  - OBS が起動中なら書き込まない。
- 外部依存（カメラ、OBS、udev）のない部分には pytest で単体テストを書く（11章）。
- 未確定事項（「要確認」）を実験で確認したら、結果を本書の「13. 実験結果記録」に追記する。
- **実環境の検査を優先する。** 次の記述は参考情報であり、正とするのは実環境で確認した内容とする。
  - シーンコレクションの構造（4.2）
  - 設定ファイルのパスと解決方法（4.1）
  - OBS の起動中チェックの方法（6.4）
  - 実装前に実際の環境を調べ、本書と違いがあれば実環境に合わせて実装し、違いを 13章に記録して本書を更新する。
  - 検査の手順やコマンドは `experiments/e0_inspect.py` にまとめ、再実行できるようにする（12章 E0）。
- **ユーザーの操作や確認が必要な場面では、実行前に必ず確認を取る。**
  - 物理的な操作: マーカーの設置、USB の抜き差しやポートの変更、再起動、目視による確認
  - 実環境に影響する操作:
    - シーンコレクションへの `--write`
    - OBS の起動
    - 配信中・録画中の適用試験（E1）
    - `v4l2-ctl` によるコントロールの変更
- **実環境の OBS 設定は、作業開始前に設定ディレクトリごとバックアップする。**
- **移植性を考慮する。** Linux 以外は対象外だが、OS に依存する処理は `platforms/` に分離し、他の OS 向けの実装を後から追加できる構造にする（3.1）。

---

## 1. 目的とスコープ

### 目的
- **本機能**: Python から OBS の Crop/Pad フィルタを制御する。websocket を主経路とする。
- **追加機能**: ArUco マーカーを検出してクロップ値を自動算出する。算出値は初期値として使い、OBS 上で確認しながら微調整する。

### 使用前提
- **利用環境**: スタジオなど、カメラを固定した撮影・配信環境
- **目的**: 収録や配信のたびに、カメラのクロップ位置などを手作業で調整する負担を減らす
- **対象外**: 移動するカメラや被写体の追従（リアルタイムトラッキングではない）
- **画質の優先順位**: フレームレートより解像度を優先する

### 前提から導かれる設計判断
- **計測は収録・配信の前に1回行う。** カメラが固定されているので、継続的に計測する必要はない。計測後にカメラを解放する方式Aと相性がよい。
- **計測は数十フレームかけてよい。** 被写体が静止しているので、ウォームアップや複数フレームの中央値に時間をかけ、精度を優先する。
- **値の再利用を前提とする。** 機材の配置が変わらなければ、前回の計測値（`apply --from-last`）で十分な場合が多い。マーカーを置かなくても運用できるようにする。
- **解像度を優先する。** フォーマットの既定値は高解像度とし、その解像度で使えるフォーマットとフレームレートを選ぶ。
  - 当環境（AC410、キャンバス 3840×2160）では **3840×2160 MJPG 30fps** とする（2026-11-08 決定。E1 の試行で 30fps が出ることを確認）。
  - USB 2.0 で 1080p の YUYV が低フレームレートしか出ない場合は、MJPEG を選ぶ。
  - それでもフレームレートが足りない場合でも、解像度は下げずに警告だけ出す。
- **カメラの状態を固定する。** ズーム、フォーカス、露出の固定（7.3）は、この前提を成り立たせるための必須の運用とする。

### スコープ内
- V4L2 カメラソース 1つに付いた Crop/Pad フィルタ 1つの制御
- カメラの恒久的な識別と、OBS の `device_id` の更新
- マーカーの生成、検出、クロップ値の算出
- CLI（Phase 2）と PyQt の GUI（Phase 3）

### スコープ外
- 台形補正、回転補正、スキュー補正（拡張として検討中: 15章、[docs/PLAN_perspective.md](docs/PLAN_perspective.md)。拡張を有効にした場合はこの制約が外れる）
- クロップ値の JSON への直接書き込み（クロップの適用は websocket のみで行う）
- 複数カメラの同時制御
- 移動するカメラや被写体への追従、配信中の継続的な自動再計測
- Linux 以外の OS

---

## 2. 決定事項

| 項目 | 決定内容 |
|---|---|
| 方式 | 方式A。計測し、カメラを解放してから OBS を起動し、websocket で値を適用・微調整する |
| 適用経路 | websocket（obs-websocket v5） |
| JSON の扱い | 読み取りと、`device_id`・解像度など V4L2 ソースの設定の更新に限る |
| カメラの識別 | 恒久識別子（`by-id` → `by-path` → VID:PID）で行う |
| `device_id` の書き込み | `resolved` / `link` / `none` を切り替え可能にする |
| クロップ基準 | マーカーの外側の角（マーカーはクロップ後のフレームに映る） |
| 幾何 | 軸平行矩形のみ（射影補正は拡張として検討中。15章） |
| UI | 実験と Phase 2 は CLI、Phase 3 は PyQt6 |
| ライセンス | GPL-3.0-or-later。`obsws-python` と `PyQt6` が GPL-3.0-only のため（他の依存は Apache-2.0 / BSD / MIT / LGPL で互換） |

---

## 3. 環境

### システム
- Ubuntu 22.04 / 24.04
- OBS Studio 28 以降（obs-websocket v5 内蔵）
  - 推奨は PPA 版（`ppa:obsproject/obs-studio`）
  - Flatpak 版にも、設定のパスと起動コマンドを変えることで対応する（4.1）
- `v4l-utils`（`v4l2-ctl`）

### Python
- Python 3.10 以降（3.10 では `tomli` を使い、3.11 以降は標準の `tomllib` を使う）
- 依存パッケージ:

| パッケージ | 用途 | 備考 |
|---|---|---|
| `obsws-python` | websocket クライアント | |
| `opencv-python-headless` (>=4.8) | キャプチャ、ArUco | **headless 版を使う**。通常版は同梱の Qt プラグインが PyQt6 と衝突するため。ArUco は 4.7 以降、本体の `cv2.aruco.ArucoDetector` で使える |
| `numpy` | | |
| `pyudev` | カメラの識別 | |
| `psutil` | OBS 起動中かどうかの検知 | |
| `Pillow` | マーカーの PDF 出力 | |
| `PyQt6` | GUI | Phase 3 から |
| `pytest` | テスト | 開発用 |

- 依存関係は `pyproject.toml` で管理し、仮想環境（`venv` または `uv`）を使う。
- OS に依存するパッケージ（`pyudev` など）は、環境マーカー（`sys_platform == "linux"`）付きで宣言し、他の OS ではインストールされないようにする。

### 3.1 移植性（プラットフォーム抽象化）

#### 方針
- 対象は Linux のみだが、OS に依存する処理は **インターフェースと実装に分ける**。
- 共通層は OS に依存しない。共通層とは、websocket 制御、クロップ算出、マーカー検出、JSON の汎用的な読み書き、CLI、GUI を指す。
- 共通層からは `platforms.get_platform()` 経由でのみ OS 依存の機能を使う。共通層で `import pyudev` や `v4l2-ctl` の呼び出しを直接書かない。
- 未実装の OS では、`get_platform()` が `UnsupportedPlatform` を送出する。起動時に分かりやすいメッセージを出して終了する。
- パスは `pathlib` で扱い、区切り文字やホームディレクトリをハードコードしない。

#### OS 依存部分の一覧

| インターフェース | 役割 | Linux 実装 | 他 OS で想定される実装（参考） |
|---|---|---|---|
| `CameraLocator` | カメラの列挙と、恒久識別子による解決 | pyudev、`/dev/v4l/by-*` | Windows: デバイスインスタンスパス。macOS: AVFoundation の uniqueID |
| `CameraControls` | ズーム・フォーカス・露出の取得と設定 | `v4l2-ctl` | Windows: DirectShow の IAMCameraControl。macOS: UVC 制御ライブラリ |
| `FormatProber` | 対応する解像度・フォーマット・フレームレートの列挙 | `v4l2-ctl --list-formats-ext` | 各 OS の API |
| `CaptureBackend` | OpenCV のバックエンドと、デバイスの開き方 | `CAP_V4L2` とデバイスパス | `CAP_DSHOW` / `CAP_MSMF`、`CAP_AVFOUNDATION` とインデックス |
| `ObsPaths` | OBS の設定ルート、シーンコレクション、現在のコレクション名、websocket 設定の場所 | `~/.config/obs-studio`、Flatpak のパス | `%APPDATA%\obs-studio`、`~/Library/Application Support/obs-studio` |
| `ObsProcess` | OBS の起動中チェックと起動 | psutil、`obs` / `flatpak run` | `obs64.exe`、`open -a OBS` |
| `CaptureSourceAdapter` | OBS のカメラソースの種別と、設定値のデコード・エンコード（`device_id`、解像度、フォーマット） | `v4l2_input` | `dshow_input`、`macos-avcapture` など（設定キーと形式が異なる） |

- 共通層は、OBS のカメラソースを `CaptureSourceAdapter` 経由の中立的なモデルで扱う。
  - モデルは `CameraSourceConfig(device_ref, width, height, fourcc, fps)` とする。
  - これにより、`resolution` のパック形式のような OS 固有の表現は Linux 実装の中に閉じ込める。
- カメラの識別子も、中立的なモデル `CameraIdentity(kind, value, vendor_id, product_id, serial, name)` で扱う。`config.toml` の `[camera]` はこのモデルに読み込む。
- 実装の切り替え:
  - `get_platform()` が `sys.platform` に応じて実装を返す。
  - `config.toml` の `[platform]` で、個々の実装を差し替えられるようにする。例えば `obs_flavor = "flatpak"`、または `"native"`。
  - テストではモック実装を注入する。

---

## 4. OBS の管理体系と本アプリでの扱い

### 4.1 設定ファイルの場所

> 参考情報。実際のパスと解決方法は実環境で確認する（E0）。実装は `ObsPaths` に置く。


| 種別 | PPA 版 | Flatpak 版 |
|---|---|---|
| 設定ルート | `~/.config/obs-studio/` | `~/.var/app/com.obsproject.Studio/config/obs-studio/` |
| シーンコレクション | `basic/scenes/<名前>.json` | 同左 |
| 現在のコレクション名 | `user.ini`（OBS 31 以降）または `global.ini` の `[Basic] SceneCollectionFile` | 同左 |
| websocket 設定 | `plugin_config/obs-websocket/config.json`（E0 で確認） | 同左 |
| 起動コマンド | `obs` | `flatpak run com.obsproject.Studio` |

- **E0 で確認（OBS 32.2.0 PPA 版）**:
  - 現在のコレクション名は `user.ini` の `[Basic] SceneCollection` / `SceneCollectionFile` にある。`global.ini` には `[Basic]` がない。
  - `global.ini` に `[Locations]`（`Configuration`、`SceneCollections`、`Profiles`、`PluginManagerSettings`）がある。値は `obs-studio` の親ディレクトリ（既定では `~/.config`）。シーンコレクションは `<SceneCollections>/obs-studio/basic/scenes/` から探す。`ObsPaths` はこのキーを優先し、無ければ設定ルートを使う。
  - websocket 設定は `plugin_config/obs-websocket/config.json` で確定。キーは `server_enabled`、`server_port`、`server_password`、`auth_required`、`alerts_enabled`、`first_load`。
- `config.toml` の `obs.config_dir` と `obs.launch_cmd` で切り替える。
- websocket の接続情報（ポート、パスワード）は `config.toml` に書くのを基本とする。省略した場合は `plugin_config/obs-websocket/config.json` から読む（E1 で確認。`server_password` を使う。`auth_required=false` なら空）。
- **E1 で確認**: obs-websocket 5.7.4 は全インターフェース（`*:4455`）で待ち受け、待ち受けアドレスを限定する設定はない。ブラウザ上の任意のページからも `ws://localhost:4455` に接続できるため、ローカル利用でも認証は有効にする。LAN からの接続はファイアウォールで遮断する。運用では `config.toml` の `password` を空にして OBS の設定から読む（秘密を二重管理しない）。
- **E1 で確認**: obs-websocket の「システムトレイのアラート」（`alerts_enabled`）を有効にすると、websocket の接続・切断のたびにレンダリングが遅れ、数フレーム落ちる（再現あり。無効にすると発生しない）。**アラートは無効にする。** また、接続は使い回し、頻繁に接続し直さない。
- **E1 で確認（obsws-python 1.8.1 の注意点）**:
  - `host` / `port` / `password` をどれも渡さないと、カレントディレクトリの `config.toml` を自前で読む。`ws_client.py` は常に明示的に渡す。
  - INFO ログに接続パラメータ（パスワードを含む）を出す。`obsws_python` のロガーは WARNING に上げる。

### 4.2 シーンコレクション JSON の構造（必要な部分のみ）

> 参考情報。実環境のファイルを検査し、違いがあれば実環境に合わせる（E0）。V4L2 ソース固有の部分は `CaptureSourceAdapter` の Linux 実装に置く。


```jsonc
{
  "current_scene": "Scene",
  "sources": [
    {
      "name": "Camera",              // コレクション内で一意
      "uuid": "....",                // OBS 30 以降
      "id": "v4l2_input",            // ソースの種別
      "settings": {
        "device_id": "/dev/video0",
        "input": 0,
        "pixelformat": 1196444237,   // FourCC（リトルエンディアンの整数）
        "resolution": 8246337209400, // (幅 << 32) | 高さ（E1 で確認。1920x1080）
        "framerate": 4294967326,     // (分子 << 32) | 分母（フレーム間隔）。1/30 → 30fps
        "...": "..."
      },
      "filters": [
        {
          "name": "Crop/Pad",        // ソース内で一意
          "id": "crop_filter",
          "enabled": true,
          "settings": { "relative": false, "left": 0, "top": 0, "cx": 1920, "cy": 1080 }
        }
      ]
    },
    { "name": "Scene", "id": "scene", "settings": { "items": [ { "name": "Camera", "...": "..." } ] } }
  ]
}
```

- シーンも `sources` の要素であり、`id: "scene"` で区別される。シーンアイテムは `settings.items` にある。
- `resolution`、`pixelformat`、`framerate` が `-1` の場合は「変更しない」を意味する（9章）。
- 未知のキーはすべて保持し、変更するキー以外には手を触れない。
- **E1 で確認（OBS 32.2.0）**: `resolution` / `framerate` は **32 ビット単位**でパックされる（当初の想定の 16 ビットではない）。`GetInputPropertiesListPropertyItems` の選択肢で確認した。
  - `resolution = (幅 << 32) | 高さ`（例: 1920x1080 = 8246337209400、3840x2160 = 16492674418800）
  - `framerate = (分子 << 32) | 分母`（フレーム間隔。例: 30fps = 1/30 = 4294967326、60fps = 4294967356）
  - `GetInputDefaultSettings(v4l2_input)` で `pixelformat` / `resolution` / `framerate` の既定値が `-1` であることを確認（E0 の「キーなし ≡ `-1`」の根拠）
- **E0 で確認（OBS 32.2.0）**:
  - OBS は既定値と同じ設定を JSON に書かない。実環境の `v4l2_input` の `settings` は `{device_id, input, pixelformat}` だけで、`resolution` と `framerate` のキーは**存在しない**。v4l2 プラグインの既定値は `-1` なので、**キーがない場合は `-1` と同じに扱う**（デコード結果は `None`）。書き込むときはキーを追加する。
  - Crop/Pad フィルタは `relative: true` で `left` / `top` / `right` / `bottom`（各辺からの削り量）を保存していた。`cx` / `cy` のキーはない。読み取りは両方の形式に対応し、適用時（websocket）は 6.3 のとおり `relative=false` + `cx` / `cy` で送る。
  - ソース名は OBS の既定の `Video Capture Device (V4L2)` だった（`config.toml` の `target.source_name` で指定する）。
  - シーンアイテムは `name` と `source_uuid` の両方を持つ。トップレベルに `canvases`（OBS 32、現状は空配列）がある。

### 4.3 対象の指定
- 対象は `source_name` と `filter_name` の組で指定する。`source_uuid` も指定できるようにし、指定されていればこちらを優先する（名前の変更に強くするため）。
- Crop/Pad フィルタが存在しない場合は、作成しない。エラーにして、OBS の画面で追加するよう案内する（JSON や websocket での自動作成は将来の拡張とする）。

---

## 5. カメラの恒久識別（`platforms/linux/camera.py`、`CameraLocator` の Linux 実装）

### 5.1 列挙
- `pyudev.Context().list_devices(subsystem="video4linux")` で列挙する。
- 映像キャプチャ用のノードだけを残す。
  - `ID_V4L_CAPABILITIES` に `:capture:` を含むこと
  - 属性 `index` が `0` であること（メタデータ用ノードを除外するため）
- 各デバイスについて次の情報を取得する。

| 項目 | 取得元 |
|---|---|
| ノード | `device.device_node`（`/dev/videoN`） |
| 名前 | 属性 `name` |
| VID / PID | `ID_VENDOR_ID` / `ID_MODEL_ID` |
| シリアル | `ID_SERIAL_SHORT`（存在しない場合がある） |
| by-id | `device.device_links` のうち `/dev/v4l/by-id/` で始まるもの |
| by-path | `device.device_links` のうち `/dev/v4l/by-path/` で始まるもの |

### 5.2 識別子と解決
- `config.toml` の `[camera]` で、次のいずれかを指定する。

```toml
[camera]
by_id   = "usb-046d_C922_Pro_Stream_Webcam_ABCD1234-video-index0"   # 優先度 1
# by_path = "pci-0000:00:14.0-usb-0:2:1.0-video-index0"             # 優先度 2
# vendor_id = "046d"                                                # 優先度 3
# product_id = "085c"
# serial = "ABCD1234"                                               # 任意。同一機種が複数ある場合
# name = "C922 Pro Stream Webcam"                                   # 任意
```

- 複数指定した場合は、優先度の最も高いものだけを使う（下位へのフォールバックはしない）。
- `by_id` / `by_path` はリンク名でもフルパス（`/dev/v4l/by-id/...`）でもよい。
- by-path には `...-usb-0:2:1.0-...` と `...-usbv2-0:2:1.0-...` の2形式のリンクがある（E3 で確認）。どちらを指定しても解決できる。

- `config.toml` の `[camera]` の各項目は、`CameraIdentity` に読み込む。
  - `by_id` は `kind="by-id"`、`by_path` は `kind="by-path"`、`vendor_id` などは `kind="usb"` として扱う。
- 解決の結果は `ResolvedCamera(node, link, info)`（`models.py`、OS 非依存）として返す。`node` は `CaptureBackend` と `CaptureSourceAdapter` にそのまま渡せるデバイス指定とする。
  - `link` は識別に使った恒久パス。優先度 3 で解決した場合は、そのデバイスの `by-id` または `by-path` が入る。
- 一致するデバイスが 0 件なら `CameraNotFound` を、2 件以上なら `CameraAmbiguous` を送出し、候補を表示して中断する。
- CLI の `devices list` で候補を一覧表示し、そのまま `config.toml` に貼り付けられる形式の候補設定も出力する。

### 5.3 `device_id` 書き込みモード

| モード | 書き込む値 | 用途 |
|---|---|---|
| `resolved`（既定） | `ResolvedCamera.node` | OBS 標準と同じ形式。毎回本アプリ経由で起動する前提 |
| `link` | `ResolvedCamera.link` | OBS を手動で起動しても正しいカメラを掴む |
| `none` | 書き換えない | 現在の `device_id` を `realpath` で解決し、`node` と一致するか検証する。不一致なら警告する |

- 既定値は `camera.device_id_mode` で決め、CLI の `--device-id-mode` で上書きする。
- **E2 で確認**: `link` モードで書き込むと、OBS は by-id のパスでカメラを開き、正しく映る。プロパティ画面のデバイス欄にはパスがそのまま表示される（一覧の項目としては選択されていない）。一覧から選び直して OK を押すと `device_id` は `/dev/videoN` に置き換わり、`link` の効果は失われる（OBS のデバイス一覧は `/dev/videoN` のみ）。

---

## 6. OBS 制御（`obsctl/`）

### 6.1 `scene_file.py`
- `load(collection) -> SceneCollection`
  - ファイルの場所と、コレクション名を省略した場合の現在のコレクション名は `ObsPaths` から得る。
- `find_source(name | uuid) -> SourceEntry`
- `get_camera_config(source) -> CameraSourceConfig`
  - デコードは `CaptureSourceAdapter` に委ねる。Linux 実装は `v4l2_input` の `resolution` などをデコードし、`-1` の項目は `None` とする。
- `set_camera_config(source, config: CameraSourceConfig)`
  - エンコードは `CaptureSourceAdapter` に委ねる。変更内容は差分として表示する。
- `scene_file.py` 自体は、JSON の汎用的な読み書き、ソースとフィルタの検索、バックアップ、保存だけを担い、OS 非依存とする。
- `save(path, *, write: bool)`
  - `write=False` なら差分の表示のみ行う。
  - `write=True` なら次の手順で保存する。
    1. OBS が起動中でないことを確認する（6.4）。
    2. `backups/<コレクション名>.<タイムスタンプ>.json` にバックアップを取る。
    3. 一時ファイルに書き出し、`os.replace` で置き換える。
  - JSON は `ensure_ascii=False` で書き出し、キーの順序を保持する。
  - **E2 で確認**: OBS の形式は `indent=4`、末尾改行なし。Python の `json.dumps(indent=4)` と一致する。違いは浮動小数点の表記のみ（OBS は 17 桁。例: `-0.34000000000000002` → `-0.34`）で、値は同じ。変更がなければ書き出し結果はバイト単位で一致する。

### 6.2 `ws_client.py`（obsws-python のラッパー）

| メソッド | 使う websocket リクエスト | 用途 |
|---|---|---|
| `connect(timeout)` | `GetVersion` | 接続とバージョンの確認 |
| `wait_ready(timeout=30)` | `GetVersion` を 0.5 秒間隔で再試行 | OBS 起動直後の接続待ち。接続拒否に加え、**207（NotReady）も再試行する**（E2 で確認: シーンの読み込み前に接続するとリクエストが 207 で失敗する） |
| `list_v4l2_inputs()` | `GetInputList(inputKind="v4l2_input")` | |
| `get_input_settings(name)` | `GetInputSettings` | `device_id` などの確認 |
| `list_filters(source)` | `GetSourceFilterList` | フィルタの順序（`filterIndex`）と種別の確認 |
| `get_crop(source, filter)` | `GetSourceFilter` | |
| `set_crop(source, filter, rect)` | `SetSourceFilterSettings(overlay=True)` | クロップの適用 |
| `find_scene_item(source)` | `GetSceneList` と `GetSceneItemList` | ソースを含むシーンとシーンアイテム ID の取得 |
| `get_source_size(source)` | `GetSceneItemTransform` | `sourceWidth` / `sourceHeight` の取得 |
| `wait_source_size(source, timeout=15)` | 上記を再試行 | 起動直後はサイズが 0 になるため、0 以外になるまで待つ |
| `set_filter_enabled(...)` | `SetSourceFilterEnabled` | 整合チェック時に一時的に無効化する |
| `screenshot(source, width)` | `GetSourceScreenshot` | GUI での確認用プレビュー |

- **E1 で確定**: `sourceWidth` / `sourceHeight` は**フィルタ適用後**のサイズ（Crop 無効時 1920×1080、`relative=true` L450/R250/B200 で 1220×880）。
  - 整合チェック（9.2）では、Crop フィルタを一時的に無効化してから素のサイズを取得する。統合フローでは適用前（配信開始前）に行うため、出力への影響は問題にならない。
  - `relative=true` の場合はクロップ値から逆算（`W = w + left + right`）もできるが、`relative=false` では素のサイズが求まらないため、無効化を基本とする。
- **E1 で確定**: `GetSourceScreenshot` は**フィルタ適用後**の映像を返す（Crop の後段にある Color Correction も適用される）。サイズを省略すると適用後の解像度で返る。
- **E1 で確認**: `GetSourceFilterList` の `filterKind` は版付きの ID を返す（例: シーン JSON の `id` が `color_filter` のフィルタは `color_filter_v2`）。種別の比較では版付きの ID も考慮する。

### 6.3 クロップ値の表現
- 内部では `CropRect(x, y, w, h)` をソースのピクセル座標で扱う。
- OBS への設定は `relative=false` とし、`left=x`、`top=y`、`cx=w`、`cy=h` で送る。
  - **E1 で確定**: `relative=false` のとき `cx` / `cy` は幅と高さ、`left` / `top` はオフセットとして解釈される。`(100, 50, 1280, 720)` を設定するとサイズは 1280×720 になり、映像は素の画像の `[100:1380, 50:770]` と一致した（平均差 2.56。左上 `[0:1280, 0:720]` との差は 49.39）。
  - `overlay=true` で送ると、既存の `right` / `bottom` はキーとして残る（`relative=false` では無視されるので実害はない）。完全に置き換えたい場合（元の設定への復元など）は `overlay=false` を使う。
- 送信前に検証する。
  - `0 <= x`、`0 <= y`、`x + w <= W`、`y + h <= H`、`w >= 16`、`h >= 16`
  - 条件を満たさなければ値を範囲内に収め、警告を出す。

### 6.4 `launcher.py`

> 起動中チェックと起動コマンドは `ObsProcess` に置き、`launcher.py` はそれを呼ぶだけにする。以下は Linux 実装の想定であり、実環境で確認する（E0）。

- `is_obs_running() -> bool`
  - psutil でプロセス名 `obs` を探す。Flatpak 版では `cmdline` に `com.obsproject.Studio` を含むかも確認する。
  - E0 で確認（PPA 版）: `name="obs"`、`exe="/usr/bin/obs"`、`cmdline=["/usr/bin/obs"]`。プロセス名での判定で足りる。
- `launch(collection, scene=None, extra_args=())`
  - `launch_cmd + ["--collection", collection] (+ ["--scene", scene])` を実行する。
  - `subprocess.Popen(..., start_new_session=True)` で起動し、出力は `logs/obs-<タイムスタンプ>.log` に書き出す。
  - 前回の終了が異常だった場合に出る起動ダイアログを避けるため、`--disable-shutdown-check` を付けるかどうかを `config.toml` の `obs.extra_args` で選べるようにする（OBS 30 以降、要確認）。
- OBS の終了は本アプリでは行わない（ユーザーが操作する）。
- Phase 2: `run --no-launch` を指定すると起動せず、ユーザーが起動するのを待つ（docs/DESIGN_phase2.md 3.3）。OBS の出力は `~/.local/state/obs-autocrop/logs/` に書き出す。

---

## 7. 計測（`vision/`）

### 7.1 マーカー仕様と生成（`markers.py`）
- 辞書は `DICT_4X4_50` を使い、ID 0〜3 の 4 枚を四隅に置く。
  - **E4 で変更:** どの ID をどの隅に置いても、どの向きで置いてもよい。四隅の割り当てと外側の角は画像上の座標で決める（7.4 の 3）。当環境ではカメラが机に対して 180° 回転しており、印刷の向きで角を決める方式では利用者が混乱するため。
  - 置き方: マーカーの黒い四角の角を、切り取りたい範囲の角にぴったり合わせ、マーカーは範囲の内側に置く。
- 推奨サイズの計算:
  - `mm_per_px = max(view_w_mm / W, view_h_mm / H)`（`view_*` はカメラに映る範囲、`W×H` は計測時の解像度。当環境では 3840×2160）
  - `size_mm = target_px（既定 50）× mm_per_px` を、1 mm 単位で切り上げる
  - これは最小の目安。大きいほどピンぼけや反射に強い。E4 では 30mm（4K で 1 辺約 230px）を使った
  - 印刷時にセルが整数ピクセルになるよう寸法を丸め、実際の寸法を表示する（30mm → 29.97mm）
- 出力:
  - マーカー 4 枚を 1 ページに配置した PDF（300dpi、実寸）と、個別の PNG
  - quiet zone は 1 セル以上（既定 2 セル）とし、外周に薄い切り取り線を描く
  - 印刷倍率の確認用に 50mm のスケールを描く。マーカーが 1 ページに収まらなければ複数ページにする
- CLI の例: `markers generate --view 600x340 [--target-px 50] [--size-mm N]`

### 7.2 キャプチャ（`vision/capture.py`）

> `vision/capture.py` は OS 非依存の手順（設定順序、検証、ウォームアップ、解放）を担う。デバイスの開き方とバックエンドの指定は `CaptureBackend`（Linux 実装: `platforms/linux/capture.py`）に委ねる。

1. `CaptureBackend` が返すバックエンドとデバイス指定でデバイスを開く。Linux 実装は `cv2.VideoCapture(node, cv2.CAP_V4L2)`。
2. 次の順で設定する。
   1. `CAP_PROP_FOURCC`
   2. `CAP_PROP_FRAME_WIDTH` / `CAP_PROP_FRAME_HEIGHT`
   3. `CAP_PROP_FPS`
3. 設定値は、OBS 側の値（9章の決定規則）を使う。
4. 実際の `fourcc` と、取得したフレームの `shape` を確認する。一致しなければ `FormatMismatch` を送出する。
5. ウォームアップとして、最初の `warmup_frames`（既定 30）フレームを捨てる。露出を安定させるため。
6. `cap.release()` を `finally` で必ず呼ぶ。解放したあと、デバイスが開けることを確認してから次の処理へ進む。

### 7.3 カメラコントロールの固定（`CameraControls` の Linux 実装: `platforms/linux/controls.py`）
- `config.toml` の `[camera.controls]` に書いた値を、`v4l2-ctl -d <node> --set-ctrl=k=v,...` で設定する。
  - 計測前に設定し、OBS 起動後に再度読み出して、値が保持されているかを確認する。
- コントロール名はカメラやカーネルのバージョンで異なる（例: `focus_automatic_continuous` と `focus_auto`）。`devices controls <識別子>` で一覧（`--list-ctrls`）を表示できるようにする。
- **E4 で確認:** OBS の起動前後ですべてのコントロールの値が変わらなかった（既定値と異なる `power_line_frequency=2`、`focus_absolute=400` を含む）。V4L2 ソースの `settings` にコントロールのキーがない状態での結果。プロパティ画面で OK を押すとキーが保存され、起動時に適用される可能性があるため、OBS 起動後の再確認（`controls check`）は残す。
- 当環境ではフォーカスはオートのまま運用する（ユーザー判断）。**ただし、オートフォーカスでは計測時（OpenCV）と OBS の使用時でピントの位置が変わり、像の大きさが 0.2〜0.3% 変わることがある（P3 の手動テストで 1.00244 倍）。** ±1px の精度が必要な場合はフォーカスを固定する（`focus_automatic_continuous = 0` と `focus_absolute`）。**2026-11-15 決定: このずれは許容し、オートフォーカスのまま運用する。** 具体的な扱いは Phase 2 以降で設計する。固定するのは `zoom_absolute`、`pan_absolute`、`tilt_absolute`。自動系の値は手動の値より先に書く（`v4l2-ctl` を 1 つずつ順に呼ぶ）。

### 7.4 検出とクロップ算出（`detect.py`）
1. `cv2.aruco.ArucoDetector` を使う。パラメータは `cornerRefinementMethod = CORNER_REFINE_SUBPIX` とする。
   - **E4 で追加:** `adaptiveThreshWinSizeMax = 103`（OpenCV の既定は 23）。4K で 1 辺 230px 程度のマーカーのうち、光沢で黒が浮いた 1 枚が既定値では検出できなかった。処理時間は 4K 1 枚 44ms → 63ms。`[measure] adaptive_win_max` で変更できる。
2. `measure_frames`（既定 10）フレームについて検出し、ID 0〜3 がすべて揃ったフレームだけを採用する。採用できたフレームが `min_valid`（既定 5）未満なら失敗とする。
3. 各マーカーの外側の角を取り出す（**E4 で変更**: マーカーの向きと ID の配置に依存しない方式）。
   - 外側の角: 各マーカーの 4 つの角のうち、4 枚の中心から最も遠い角。
   - 四隅の割り当て: 外側の角の座標で決める。左上 = `x+y` 最小、右下 = `x+y` 最大、右上 = `x−y` 最大、左下 = `x−y` 最小。決まらなければ失敗とする。
   - 以下の P0〜P3 は、左上・右上・右下・左下に割り当てた外側の角。
4. 各角の座標について、フレーム間の中央値を取る。
   - 座標系: OpenCV の角の座標は画素中心を整数とする。クロップは画素の境界で決まるため、+0.5 して境界の座標に直してから丸める。外縁が画素の境界にある合成画像で、矩形が 1px の誤差もなく一致することを単体テストで確認した。
5. 矩形を求める。
   - `left = min(P0.x, P3.x)`
   - `right = max(P1.x, P2.x)`
   - `top = min(P0.y, P1.y)`
   - `bottom = max(P2.y, P3.y)`
6. 余白 `margin_px`（既定 0）を外側に加え、座標は外側へ丸める（左上は `floor`、右下は `ceil`。境界ちょうどの値が誤差ではみ出さないよう 0.05px の余裕を持たせる）。そのうえでフレームの範囲内に収める。
7. 傾きのチェック:
   - `|P0.x - P3.x|`、`|P1.x - P2.x|`、`|P0.y - P1.y|`、`|P3.y - P2.y|` のいずれかが `skew_tol`（既定は幅または高さの 1%）を超えたら警告する。
   - 回転やスキューは補正しないため、警告にとどめて処理は続ける。射影補正の拡張（15章）を有効にした場合は、この警告が補正の要否の目安になる。
8. 結果を `Measurement` として返す。中身は、各角の座標、フレーム間のばらつき（標準偏差）、`CropRect`、四隅と ID の対応、警告の一覧。
9. 確認用の画像として、検出結果とクロップ矩形を重ねた画像と、外側の角の周辺を拡大した画像（クロップの境界を緑線で描く）を出力する。

### 7.5 計測結果の保存
- 保存先は `~/.local/state/obs-autocrop/last_measurement.json`（Phase 2 で実装。`history/` に日時付きでも残す。保存先は `AppPaths`（`platforms/`）が決める。形式は docs/DESIGN_phase2.md 3.2 の `MeasurementRecord`。外接矩形と射影補正の R・行列の両方を保存する）。
- 保存する内容:
  - タイムスタンプ
  - カメラの識別子と解決結果（`node`）
  - 解像度、`fourcc`、`fps`
  - 各角の座標
  - `CropRect`
  - 警告
- CLI の `apply --from-last` で、この値を再適用できる。

---

## 8. 統合フロー（Phase 2、`cli.py run`）

> **Phase 2 は完了（2026-11-23）。設計（モジュール・クラスの構成、処理の流れ、判定の基準）は [docs/DESIGN_phase2.md](docs/DESIGN_phase2.md) を正とする。** 使い方は [docs/manual-test.md](docs/manual-test.md)。 以下の流れとコマンド一覧は Phase 1 前の当初案で、射影補正（15章）・確認（verify）・Studio モードの扱いを加えた最新の流れは同書 5 章、コマンドは 4 章。

**2026-11-23 決定（Phase 2）**

| # | 論点 | 決定 |
|---|---|---|
| 1 | `framerate` を JSON に書くか（9.1） | 書かない。書き込むのは解像度とピクセルフォーマットだけ |
| 2 | オートフォーカスによるずれ（7.3） | `verify` で四隅のずれを一様な拡大縮小と残差に分け、残差 1px 以内かつ倍率差 0.5% 以内なら合格（`OK_SCALED`）。設計書 6.1 |
| 3 | 微調整モードの対象 | Phase 2 はクロップ（補正なしは外接矩形、台形補正は R）のみ。四隅の手動微調整は Phase 3 |
| 4 | OBS の起動 | `run` が起動する（終了はユーザー）。`--no-launch` で起動せずに待つ |
| 5 | 構成 | 処理の本体を `app/`（設定・保存・OBS の操作・計測・適用・確認・微調整・統合フロー）に置き、`cli/`（Phase 2）と `gui/`（Phase 3）から使う。表示と確認は `Interaction` で切り離す |

```
 1. 設定を読み込む
 2. OBS が起動中なら中断する（「OBS を終了してから実行してください」）
 3. カメラを解決する（5章）
 4. シーンコレクションを読み、対象ソースとフィルタを確認する
 5. フォーマットを決定する（9章の決定規則）
 6. V4L2 コントロールを設定する
 7. キャプチャと検出を行い、計測結果を保存する
 8. カメラを解放する
 9. JSON を更新する（device_id はモードに従う。フォーマットは -1 の場合のみ）
    ※ --dry-run では差分の表示のみ
10. OBS を起動し、wait_ready で接続を待つ
11. 整合チェック（9章）を行う。失敗したら適用せずに終了する
12. クロップ値を set_crop で適用する
13. シーンアイテムを自動配置する（14章。[layout] で有効なとき。--no-layout で省略できる）
14. 微調整モードに入る（--no-adjust で省略できる）。クロップを変えるたびに自動配置もやり直す
```

- **注意（E2 で確認）**: Studio モードで「シーンを複製」が有効な場合、OBS 起動直後のプログラム側の配置がずれることがある（13章）。クロップ（ソースのフィルタ）はプレビュー・プログラムの両方に反映されるが、シーンアイテムの配置はプレビューにしか反映されない。統合フローでは、起動後に Studio モードかどうか（`GetStudioModeEnabled`）を確認し、警告を出す。トランジションの実行（`TriggerStudioModeTransition`）は出力に影響するため、自動では行わず確認を取る。

### 微調整モード（CLI）
- 1 行ごとにコマンドを入力すると、即座に適用する。

| 入力 | 動作 |
|---|---|
| `x+2` / `y-1` / `w+10` / `h-4` | 各値を増減する |
| `set 100 50 1280 720` | 4 つの値をまとめて指定する |
| `show` | 現在値を表示する |
| `reset` | 計測値に戻す |
| `save` | 現在値を計測結果として保存する |
| `q` | 終了する |

### CLI コマンド一覧

| コマンド | 内容 |
|---|---|
| `devices list` | カメラ候補の一覧と、設定の候補を表示する |
| `devices controls` | V4L2 コントロールの一覧を表示する |
| `obs inspect` | シーンコレクションの対象ソースとフィルタを、デコードした値で表示する |
| `obs status` | websocket の接続、ソースサイズ、現在のクロップ値を表示する |
| `markers generate` | マーカーを生成する |
| `measure` | 7章の計測のみ行う（OBS 停止中に実行） |
| `apply` | クロップ値を適用する（`--from-last` または `--rect x,y,w,h`） |
| `layout` | シーンアイテムの自動配置のみ行う（`--anchor`、`--transition`、14章） |
| `adjust` | 微調整モードのみを起動する |
| `run` | 上記の統合フローを実行する |

- 共通オプション: `--config`、`--device-id-mode`、`--dry-run` / `--write`、`-v`
- E4 で確認: カメラを OpenCV で開く計測は OBS の終了中に行う（OBS がデバイスを使用中のため）。

---

## 9. 解像度・ピクセルフォーマットの整合

### 9.1 フォーマットの決定規則（計測前）
1. OBS ソースの `resolution`、`pixelformat`、`framerate` が指定されていれば（`-1` でなければ）、その値を使う。
2. `-1` の項目は、`config.toml` の `[camera.format]` の既定値を使い、警告を出す。`--write` を指定した場合は JSON にも書き込む。
   - **E2 で確認（要検討）**: `framerate` を `(1 << 32) | 30` で書くと OBS は 30fps で開くが、4K MJPG のプロパティ画面の選択肢は `('30.00', 30)`（値が 30。32 ビットに切り詰められている可能性）で一致しないため、画面には「Leave Unchanged」と表示され、OK を押すと `-1` で保存される。1080p のときの選択肢（60/50/30/…/5、値は `(1 << 32) | fps`）は汎用の候補だった可能性がある。`framerate` は書き込まず `-1`（デバイスの現在値）とするか、OBS 起動中に `GetInputPropertiesListPropertyItems` で選択肢の値を取得して使うかを Phase 2 で決める。**→ 2026-11-23 決定: `framerate` は書かない。**
3. 既定値は「解像度優先」とする。指定した解像度で使えるフォーマットのうち、目標のフレームレートを満たすものを選ぶ。満たすものがなければ、最もフレームレートの高いものを選んで警告する（解像度は下げない）。
4. 上記の値がカメラのサポート範囲外なら中断する。サポート範囲は `FormatProber` で取得する（Linux 実装は `v4l2-ctl --list-formats-ext` の出力をパースする）。
5. FourCC を OpenCV に渡すときは、次のように扱う。
   - `YUYV` と `MJPG` はそのまま渡す。
   - それ以外（`YU12`、`NV12` など）は試しに設定してみて、反映されなければ中断する。

### 9.2 OBS 起動後の整合チェック
1. `wait_source_size` で、ソースのサイズが 0 以外になるまで待つ。
2. 素のサイズを取得し（6.2 の「要確認」に従う）、計測時の解像度と一致するか確認する。
3. `list_filters` で、Crop/Pad より前（`filterIndex` が小さい側）に映像系のフィルタがないことを確認する。
   - 射影補正のフィルタ（15章）がある場合は「射影補正フィルタが先頭にあり、射影補正と Crop/Pad の間にほかの有効な映像フィルタがないこと」に変わる（`obsctl/shader_filter.check_filter_order`、P1 で実装。`e4_aruco.py apply` も使う）。
4. `get_input_settings` で、`device_id` が期待どおりの値か確認する。
5. いずれかが満たされなければ、内容を表示して適用を中断する。`--force` を指定した場合は警告のみで適用する。

### 9.3 リスクの一覧

| リスク | 内容 | 対策 |
|---|---|---|
| 解像度の不一致 | OpenCV の既定値が OBS の設定と異なる。解像度ごとに画角が変わる機種がある | 同一解像度で計測する（9.1）。取得したフレームの実寸を検証する（7.2） |
| 設定の無視 | `cap.set()` が失敗を返さずに無視されることがある | 実際の値を検証する（7.2） |
| フォーマットの不一致 | MJPEG と YUYV で使える解像度が違う。画角が変わる可能性もある | FourCC を先に設定し、OBS と揃える |
| OBS 側が `-1` | デバイスの現状がそのまま使われる | 既定値を使い、JSON に明示的に書き込む（9.1） |
| 前段のフィルタ | 座標系が変わる | フィルタ順序を確認する（9.2） |
| V4L2 コントロール | ズームやフォーカスの変化で画角が変わる | 固定して、保持されているか確認する（7.3） |

---

## 10. Phase 3: PyQt6 GUI

> **Phase 3 は完了（2026-11-28）。画面、状態遷移、構成、スレッド、テスト、段階は [docs/DESIGN_phase3.md](docs/DESIGN_phase3.md)、操作の流れと「途中でやめる」の決定は [docs/UI_FLOW_phase3.md](docs/UI_FLOW_phase3.md) を正とする。** 使い方は [docs/manual-test-gui.md](docs/manual-test-gui.md)。以下は当初案。

**2026-11-28 決定（Phase 3）**

| # | 論点 | 決定 |
|---|---|---|
| 1 | GUI のテスト | pytest-qt を extras `dev` に加え、画面なし（offscreen）で実行する |
| 2 | 四隅を手で編集したあとの verify | 編集後の四隅で判定する（計測した四隅を編集後の行列で写した位置を期待値にする） |
| 3 | 確認ダイアログ | 毎回出す。「このセッションでは確認しない」で種類ごとに省略できる。スピンボックスと四隅のドラッグは確認しない |
| 4 | 範囲 | マーカーの生成とシーンファイルの書き込みを含める。設定の編集は含めない |
| 5 | 起動 | `obs-autocrop gui` |

### 10.1 画面構成
- **左ペイン（プレビュー）**
  - 計測時: カメラ映像に、検出したマーカーの枠、外側の角、クロップ矩形を重ねて表示する。
  - 適用後: `GetSourceScreenshot` で取得した OBS 側の映像（クロップ後）を 2〜5fps で表示する。
- **右ペイン（操作）**
  - カメラ情報: 識別子、ノード、フォーマット
  - 計測の状態
  - `x` / `y` / `w` / `h` のスピンボックス（矢印キーで 1px、Shift と組み合わせて 10px ずつ変更）
  - 「計測」「OBS 起動」「適用」「計測値に戻す」「保存」の各ボタン
  - ログ表示

### 10.2 状態遷移

```
Idle → Measuring → Measured → Launching → Connected ⇄ Adjusting
                                   ↓
                              Error（いずれの状態からも遷移し得る）
```

- カメラは `Measured` へ遷移する時点で必ず解放する。

### 10.3 実装方針
- キャプチャ、websocket 通信、OBS の起動待ちは `QThread`（ワーカー）で行い、Signal と Slot で UI に結果を渡す。
- スピンボックスの変更は 100ms のデバウンスをかけてから `set_crop` する。
- ロジックは `obsctl/`、`platforms/`、`vision/` を再利用し、GUI 層は表示と状態管理だけを担う。

---

## 11. テスト方針

| 対象 | 方法 |
|---|---|
| 数値のデコード（解像度、フレームレート、FourCC） | 既知の値で単体テストする（例: 4294967326 → 30fps、8246337209400 → 1920x1080） |
| シーンコレクション | 実ファイルを匿名化したフィクスチャで、読み込み、更新、差分、保存（未知キーの保持）を確認する |
| クロップ算出 | 合成画像で確認する。生成したマーカーを既知の位置に貼った画像を作り、ノイズやぼかし、わずかな傾きを加えて、算出値の誤差が ±1px 以内であることを確認する |
| カメラの解決 | pyudev をモックし、一致 0 件・1 件・複数件の場合を確認する |
| プラットフォーム分離 | 共通層のテストはモックの `Platform` で実行し、Linux 以外の環境でも通ることを確認する。共通層から OS 依存モジュールを直接 import していないことを、静的チェック（import の検査）で確認する |
| CropRect の検証 | 範囲外の値や最小サイズ未満の値を与えて確認する |
| websocket | obsws-python をモックした単体テストと、実機で手動実行する E1 スクリプトの組み合わせ |

---

## 12. Phase 1 実験の詳細と完了条件

### E0: 実環境の検査（`experiments/e0_inspect.py`）

最初に実行する。結果をもとに、本書の参考情報（4.1、4.2、6.4）との違いを確認する。

- **内容**
  - OBS のインストール形態（PPA / Flatpak / その他）とバージョン
  - 設定ルートの位置と、現在のコレクション名の取得元（`user.ini` / `global.ini`）
  - websocket 設定ファイルの場所とキー名
  - シーンコレクション JSON の実際の構造。対象ソースの `settings` とフィルタのキー一覧を出力する
  - OBS 起動中のプロセス名と `cmdline`。起動中チェックの判定方法を決めるため
  - カメラデバイス、udev の属性、`/dev/v4l/by-*` の状態
- **完了条件**
  - 本書との違いを 13章に記録し、必要に応じて本書と実装方針を更新している。

### E3: カメラの恒久識別（`experiments/e3_devices.py`）
- **内容**
  - 列挙と、識別子の解決
  - USB の抜き差し、ポートの変更、再起動を行ってから再度解決する
- **完了条件**
  - 3 つの識別方式すべてで、正しい `/dev/videoN` に解決できる。
  - `by-id` ではポートを変えても、`by-path` では同じポートである限り、同じカメラに解決できる。

### E2: シーンコレクションの読み書き（`experiments/e2_scene_file.py`）
- **内容**
  - 対象ソースの設定を読み取り、デコードする。`-1` の検出も行う。
  - 3 つの書き込みモードで `device_id` を更新し、OBS を起動して確認する。
  - `link` モードで、プロパティ画面に何が表示されるか、再選択したときにどうなるかを確認する。
- **完了条件**
  - 各モードの後、OBS で正しいカメラが映る。
  - バックアップから元に戻せる。
  - 未知のキーが保持されている。

### E1: websocket 通信（`experiments/e1_websocket.py`）
- **内容**
  - 接続（接続情報を `config.json` から読み取れるかも含む）
  - ソースとフィルタの列挙、クロップ値の取得と設定
  - `relative=false` での `cx` / `cy` の解釈
  - `sourceWidth` がフィルタ適用前と適用後のどちらのサイズか
  - 配信中・録画中の適用
  - `GetSourceScreenshot` がフィルタ適用後の映像を返すか
- **完了条件**
  - 6.2 と 6.3 の「要確認」がすべて確定している。
  - 配信中・録画中に適用しても、出力が途切れない。

### E4: ArUco 認識（`experiments/e4_aruco.py`）
- **内容**
  - E3 と E2 の結果を使ってフォーマットを決め、キャプチャする。
  - 実寸を検証し、検出してクロップ値を算出する。
  - 検出結果を重ねた画像を保存する。
  - V4L2 コントロールを固定し、OBS 起動後も保持されているか確認する。
- **完了条件**
  - 10 回の計測で、算出値のばらつきが ±1px 以内に収まる。
  - その値を OBS に適用したとき、マーカーの外側の角がフレームの端に一致する（目視で確認）。

### 射影補正の基礎技術確認（P0〜P3、2026-11-15 追加）

15章の拡張の基礎技術を確認する。詳細は [docs/PLAN_perspective.md](docs/PLAN_perspective.md) の 10章。実施順は P0 → P2 → P1 → P3（P2 は OBS なしで進められる）。

#### P0: 実環境の検査（obs-shaderfilter）
- **内容**
  - obs-shaderfilter を導入する（当環境は未導入。13章）。まずビルド済みパッケージで試す（2026-11-15 ユーザー判断）。手順は [docs/install-shaderfilter.md](docs/install-shaderfilter.md)。読み込めなければソースからのビルドを検討する。導入作業はユーザーが行う。
  - バージョン、フィルタの種別 ID、設定の JSON のキー（シェーダーの指定方法: ファイル参照かインラインか）、uniform がプロパティになる条件（型、注釈、既定値）、websocket から uniform の値を設定するキー名を確認する。
  - コンパイルエラーは画面に出ず OBS のログに出るため、ログの確認方法も記録する。
- **完了条件**
  - 上記がすべて 13章に記録され、シェーダーの配布方法（15.4 の 3）を決められる。

#### P2: 射影変換の計算（単体テスト、`vision/homography.py`）
- **内容**
  - 合成画像（射影変換で歪ませたマーカー画像）から四隅を検出して行列を求め、補正後の位置を NumPy でシェーダーと同じ計算により再現する。
  - 補正後の矩形 R の決め方（15.3）、座標の規約（15.2 の 1）、四隅の割り当て（15.2 の 2）を確認する。
  - `markers` による縦横比の推定と、残差による警告を確認する。
- **完了条件**
  - 補正後に四隅が R の四隅へ ±1px で写る。
  - 既知の縦横比（複数の比率と傾き、ノイズあり）を 0.5% 以内で推定できる。

#### P1: websocket による行列の設定
- **内容**
  - 単位行列でのパススルー、既知の行列（平行移動、拡大縮小）での見た目を確認する。
  - 配信中・録画中に更新しても出力が途切れないこと、更新の反映速度を確認する（E1 と同じ方法）。
- **完了条件**
  - 単位行列で補正前と画素単位で一致し（スクリーンショットの比較）、既知の行列で期待どおりに写る。
  - 配信中・録画中の更新で出力が途切れない。

#### P3: 実機での総合確認
- **内容**
  - 計測 → 行列の計算 → OBS への設定 → Crop/Pad に R → 自動配置（14章）を一通り行う。
  - カメラを斜めにした状態でも確認する（カメラの設置の変更はユーザーの操作として確認を取る）。
- **完了条件**
  - 補正後の映像を再計測すると、マーカーの外側の四隅が R の四隅に来る（許容差は P2 の結果を見て決める）。
  - 対象面の直線がまっすぐになり、縦横比が実寸と一致する（目視と再計測。P3 では実寸を測って `target_mm` で確認した）。
  - `markers` 推定の値を実寸と比較し、`aspect_verify` の警告が想定どおりに出る。

---

## 13. 実験結果記録

（実験ごとに追記する。要確認事項の結論、想定外の挙動、仕様の変更点）

| 日付 | 実験 | 結果 | 本書への反映 |
|---|---|---|---|
| 2026-11-07 | E0 | OBS 32.2.0（PPA、`/usr/bin/obs`）。Ubuntu 24.04.5、Python 3.12.3、OpenCV 5.0.0（`cv2.aruco.ArucoDetector` 使用可）。設定ルート `~/.config/obs-studio`。現在のコレクションは `user.ini` → `Untitled.json` | 4.1 に `user.ini` と `[Locations]` を追記 |
| 2026-11-07 | E0 | websocket: `config.json` のキーを確認。**`server_enabled=false`**（E1 の前に OBS の「ツール → WebSocket サーバー設定」で有効化が必要）。`auth_required=true`、ポート 4455 | 4.1 に追記 |
| 2026-11-07 | E0 | `v4l2_input` の `settings` に `resolution` / `framerate` のキーがない（既定値 `-1` は保存されない）。`pixelformat`=MJPG。Crop/Pad は `relative=true` の4辺形式で保存 | 4.2 に追記。キーなし ≡ `-1` |
| 2026-11-07 | E0 | フィルタ順: `[0] Crop/Pad`、`[1] Color Correction`。Crop/Pad の前に映像フィルタはない | なし |
| 2026-11-07 | E0 | OBS プロセスは `name=obs`、`cmdline=["/usr/bin/obs"]` | 6.4 に追記 |
| 2026-11-07 | E0 | カメラ AC410（`f326:1306`、シリアル `HU12321178`）。`/dev/video0`（index0、capture）と `/dev/video1`（index1、メタデータ。`ID_V4L_CAPABILITIES=":"`）。5.1 のフィルタ条件で正しく除外できる | なし |
| 2026-11-07 | E0 | by-path は `...-usb-0:2:1.0-...` と `...-usbv2-0:2:1.0-...` の2種類のリンクがある（udev の新旧形式）。by-id は1つ | E3 で両方の解決を確認する |
| 2026-11-07 | E0 | USB 2.0（480Mbps）接続。1080p は YUYV が 5fps、MJPG が 30/60fps → **MJPG が必須**。MJPG は最大 4000×3000@15fps、3840×2160@30fps まで対応（1080p はこのカメラの最大解像度ではない）。OBS 起動中の現在のフォーマットは 1920×1080 MJPG 30fps | `[camera.format]` の既定値（1080p MJPG 30fps）はそのまま |
| 2026-11-07 | E0 | コントロール名: `focus_automatic_continuous`、`focus_absolute`(0–1023)、`zoom_absolute`(0–100)、`auto_exposure`(menu 0–3、既定 3=Aperture Priority)、`exposure_time_absolute`、`white_balance_automatic`、`white_balance_temperature`、`pan_absolute` / `tilt_absolute` | 付録B のコメント例と一致 |
| 2026-11-07 | E3 | 3 方式（by-id / by-path / VID:PID+name）を単独で解決。基準（OBS 起動中）、同一ポート抜き差し（OBS 起動中）、別ポート（`usb-0:2:1.0` → `usb-0:3:1.0`、同一コントローラ `0000:09:00.3`）、元のポートに戻す、再起動（boot_id 変化を確認）の5状態で検証。by-id と usb は全状態で `/dev/video0`（serial 一致）。by-path は別ポートでのみ `CameraNotFound`（想定どおり）、新ポートの `usbv2-` 形式の path では解決できた。**完了条件を満たした** | 5.2 に指定方法の補足、`[camera]` に `serial` を追加（付録B） |
| 2026-11-07 | E3 | 注意: カメラが1台のため、全状態でノードは `/dev/video0` のままで、ノード番号が変わるケースは再現できなかった。OBS 起動中の抜き差しでも番号はずれなかった（OBS がデバイスを閉じたためと思われる）。複数カメラでの曖昧さ（`CameraAmbiguous`）とシリアルによる区別は単体テストでのみ確認 | なし |
| 2026-11-08 | E1 | 接続: obs-websocket 5.7.4（rpc 1）。`config.toml` のパスワードを空にし、`config.json` から読み込んで認証接続できた。待ち受けは `*:4455`（全インターフェース） | 4.1 に追記 |
| 2026-11-08 | E1 | `sourceWidth/Height` と `GetSourceScreenshot` はどちらもフィルタ適用後（Crop 無効時 1920×1080、L450/R250/B200 で 1220×880） | 6.2 を確定 |
| 2026-11-08 | E1 | `relative=false` で `cx/cy` は幅・高さ。サイズと画像の照合で確認。`overlay=false` で元の設定に完全に復元できた | 6.3 を確定 |
| 2026-11-08 | E1 | キャンバスを 3840×2160（出力も 3840×2160、30fps）に変更後も、`sourceWidth/Height`（1220×880）・クロップ値・スクリーンショットは変化なし（クロップはソース座標系で、キャンバスに依存しない）。カメラのシーンアイテムは境界なし（`OBS_BOUNDS_NONE`）・負のスケール（約 −2.45、上下左右反転＝180°回転）。境界なしではクロップの幅・高さを変えるとキャンバス上の表示サイズと位置も変わる | 要検討: 境界（Bounds）の設定、カメラ解像度の 4K 化 |
| 2026-11-08 | E1 | `GetInputPropertiesListPropertyItems` で V4L2 ソースの選択肢を取得: `resolution` と `framerate` は 32 ビット単位のパック（4.2 の 16 ビットの記述は誤り）。既定値は `pixelformat` / `resolution` / `framerate` とも `-1` | 4.2 と 11章を修正 |
| 2026-11-08 | E1 | 試行: websocket の `SetInputSettings` で V4L2 ソースを 3840×2160 MJPG 30fps に切替（OBS 起動中、再起動不要）。同時にクロップを 2 倍（L900/R500/B400）、シーンアイテムのスケールを 1/2 にして画角とキャンバス上の配置を維持。ソースサイズ 2440×1760、縮小比較で 1080p 時と画角一致（平均差 5.06、20px ずらすと 28.71）。切替直後に `select timed out` が約 1 秒（5 回）出たがその後は安定。レンダリングのスキップは 10 秒で 1/300、CPU 約 2.8%。カメラ側の実フレームレートは未計測 | 4K を採用するかは検討中。元の状態は `experiments/out/e1-4k-original-state.json` |
| 2026-11-08 | E1 | **決定: 4K（3840×2160 MJPG 30fps）で運用を続ける。** ユーザーの目視で fps が十分なことを確認。OBS のソース設定、クロップ（L900/R500/B400）、シーンアイテムのスケール（約 −1.227）は 4K の状態のまま | 1章の既定解像度、7.1 のマーカーサイズ計算、付録B の `[camera.format]` を 3840×2160 に更新。E4 は 4K で計測する |
| 2026-11-08 | E1 | 録画中の適用試験（NVENC、hybrid MP4、3840×2160 30fps）: 0.5 秒間隔で 20 回クロップを変更（位置 ±40px、サイズも変更）を 2 回実施。録画は途切れず、録画時間は単調増加、元の設定に復元できた。録画ファイル（125 秒、3752 フレーム）はフレーム間隔がすべて 33.3ms で、欠落は停止時の末尾のみ。**完了条件（録画）を満たした** | なし |
| 2026-11-08 | E1 | 試験中のフレーム落ち（2〜3 フレーム）の原因を切り分け: websocket の新規接続時に再現性あり。原因は obs-websocket の `alerts_enabled=true`（トレイ通知）。無効化後は接続・`relative`↔`absolute` 切替・クロップ変更のいずれでも落ちない（32 秒で無関係な 1 フレームのみ）。OBS の「落ちたフレーム」はファイル上では前フレームの複製になり、時間の欠落にはならない | 4.1 に追記 |
| 2026-11-08 | E1 | 配信中の適用試験: ローカル RTMP 受信（`tools/rtmp_sink.py`、ffmpeg `-listen 1`）に配信（NVENC 6000kbps、3840×2160 30fps）し、0.5 秒間隔で 20 回クロップを変更。配信は継続し再接続なし、フレーム落ちはレンダリング・出力・配信とも 0/317、混雑度 0。受信した FLV（36.8 秒）は 1103/1103 パケットで欠落なし（最大間隔 34ms）。**完了条件（配信・録画）を満たした** | なし |
| 2026-11-08 | E1 | `SetStreamServiceSettings` は空の `streamServiceSettings` を受け付けない（403）。配信先が未設定の状態（プロファイルに `service.json` がない）へは websocket では戻せない。配信先を設定すると OBS がプロファイルに `service.json` を作る | 検証で配信先を一時変更する場合は、元に戻す方法を事前に決めておく |
| 2026-11-08 | E2 | シーンコレクションの読み書きを実装（`scene_file.py`、`v4l2_source.py`、`device_id.py`、`obs_paths.py`、`obs_process.py`）。`user.ini` の `SceneCollectionFile` は拡張子付き（`Untitled.json`）だった | 6.1 に保存形式を追記 |
| 2026-11-08 | E2 | `link` モードで書き込み（OBS 停止中、バックアップあり）→ OBS 起動で by-id のパスのまま正しく映る（2440×1760、輝度 150.9）。プロパティ画面ではパスがそのまま表示され、選び直すと `/dev/video0` に置き換わる | 5.3 に追記 |
| 2026-11-08 | E2 | `none` モード: `device_id=/dev/video0` が解決結果と一致し、変更・警告なし。不一致時の警告は単体テストで確認 | なし |
| 2026-11-08 | E2 | バックアップからの復元: 復元後のファイルはバックアップとバイト単位で一致。復元前の状態も自動で退避。`resolved` 相当（`/dev/video0`）の状態で OBS を起動し、正しく映ることを確認（2440×1760、輝度 148.0）。書き込み後も `device_id` 以外の値（未知のキーを含む）は不変。**完了条件を満たした** | なし |
| 2026-11-08 | E2 | プロパティ画面で OK を押すと `framerate` が `-1` で保存された。4K MJPG の選択肢の値が `30` で、書き込んだ `(1 << 32) \| 30` と一致しないため | 9.1 に要検討事項として追記 |
| 2026-11-08 | E2 | Studio モード（`SceneDuplicationMode=true`）で起動すると、プログラム側の各アイテムが位置（基準点）は同じで拡大率が 1/2 になる。トランジションで正しくなる。シーンファイルの各アイテムの `scale_ref` が `{1920, 1080}`（キャンバスを 4K に変更する前の値）のままで、起動ログに `Attempted to add Scene without specifying a canvas! Using default canvas instead.` が出ていることから、プログラム用の複製が既定キャンバス基準で `scale_rel` から拡大率を再計算していると推測。ファイルは OBS 自身が保存したもの（バックアップとバイト一致）で、本ツールの書き込みが原因ではない | 8 章と 14 章に注意を追記 |
| 2026-11-08 | E2 | 上記の対処: 位置を動かして戻す（websocket の `SetSceneItemTransform`）だけでは `scale_ref` は更新されなかった（拡大率の変更でも更新されない）。保存値から `scale = scale_rel × キャンバス高 / scale_ref 高` と逆算でき、プログラム側の複製は `scale_ref` をキャンバスとみなしているとみられる。シーンファイルの各アイテムの `scale_ref` を `{3840, 2160}`、`scale_rel` を `scale` と同じ値に書き換えた（OBS 停止中、バックアップあり。一度きりの修正）ところ、起動直後からプレビューとプログラムが一致した（「シーンを複製」オンのまま）。**キャンバスのサイズを変えたら、各アイテムの `scale_ref` と `scale_rel` を合わせて更新する必要がある** | 回避策を確定。`tools/fix_scale_ref.py` として残した |
| 2026-11-08 | E4 | マーカー生成: 30mm（実寸 29.97mm）を A4 に等倍で印刷。50mm のスケールは実測 50.0mm | 7.1 に追記 |
| 2026-11-08 | E4 | 初回の撮影で 4 枚中 1 枚（右上）が検出されなかった。光沢で黒が浮いていた。`adaptiveThreshWinSizeMax` を 23 → 103 にすると検出できた | 7.4 の 1 に追記 |
| 2026-11-08 | E4 | カメラの映像は机に対して 180° 回転している（OBS ではシーンアイテムの負のスケールで戻している）。外側の角と四隅の割り当てを画像上の座標で決める方式に変更した | 7.1 と 7.4 の 3 を変更 |
| 2026-11-08 | E4 | 3840×2160 MJPG で、デバイスを開き直して 10 回計測（各回ウォームアップ 30 フレーム、計測 10 フレーム、1 回約 2.4 秒）。クロップは x=904、y=66、w=2310 が全回同じ、h は 1649〜1650。外側の角のフレーム間の標準偏差は最大 0.23px。全回で 10/10 フレームが有効。**完了条件（±1px）を満たした**。カメラを開いた直後に `Corrupt JPEG data: premature end of data segment` が 2 回出たが、フレームは取得できた | なし |
| 2026-11-08 | E4 | 傾きの警告: 上辺 61px、右辺 54px、下辺 36px（許容は幅・高さの 1%）。マーカーの配置が軸と平行でないためで、矩形は 4 隅を囲む最小の矩形になる。各辺で最も外側のマーカーの外縁がクロップの境界に接している（拡大画像で確認） | なし |
| 2026-11-08 | E4 | OBS の起動前後で V4L2 コントロールの値は全く変わらなかった | 7.3 を確定 |
| 2026-11-08 | E4 | websocket で OBS に適用（`relative=false`）。ソースサイズは 2310×1649 で一致。9.2 の確認（前段のフィルタ、`device_id`、Crop/Pad 無効時の素のサイズ 3840×2160）はすべて問題なし。ユーザーの目視で正しくクロップされていることを確認。**完了条件を満たした（E4 完了、Phase 1 完了）** | なし |
| 2026-11-15 | P0 | obs-shaderfilter 2.6.1 のビルド済みパッケージ（`obs-shaderfilter-2.6.1-ubuntu-22.04.tar.gz`、.deb はない）を事前確認: SHA256 は GitHub の digest と一致、中身はユーザーごとのプラグインディレクトリの形式（`bin/64bit/obs-shaderfilter.so` と `data/`）、当環境で `ldd` に未解決なし（`libobs.so.0` → OBS 32.2.0）、必要な glibc は 2.34 まで。同梱の `examples/perspective.shader` は角度指定の 3D 回転で、任意の射影行列は渡せない | 導入手順を `docs/install-shaderfilter.md` に作成 |
| 2026-11-15 | P0 | obs-shaderfilter 2.6.1 をビルド済みパッケージから `~/.config/obs-studio/plugins/obs-shaderfilter/` に導入。OBS 32.2.0 で読み込み成功（ログ `[obs-shaderfilter] loaded version 2.6.1`、`Loaded Modules:` に `obs-shaderfilter.so`）。プラグインマネージャーで有効、フィルタの追加メニューに「User-defined shader」が出る。ログの decklink の `Failed to load 'en-US' text` は導入前から出ている | `docs/install-shaderfilter.md` に結果を追記 |
| 2026-11-15 | P0 | websocket（読み取り）: フィルタの種別 ID は `shader_filter`。既定の設定は `shader_text`（パススルーのシェーダー）のみ。ソースコード（2.6.1）から: `from_file`（bool）が真なら `shader_file_name` のファイルを読み、偽なら `shader_text` を使う。uniform の値は設定の **uniform 名と同じキー** から読む（float は `obs_data_get_double`、int・bool も同様）。ほかのキーは `override_entire_effect`（`.effect` を使う場合）、`expand_left/right/top/bottom`、`audio_source`。実機での設定・反映の確認は未実施 | P0 の残り（実機での確認）へ |
| 2026-11-15 | P0 | 実機確認（`experiments/p0_shaderfilter.py`、テスト用に Image ソース 1430×1240 へ `shaders/perspective.shader` をインラインで追加）。uniform `m00`〜`m22` は `CreateSourceFilter` / `SetSourceFilterSettings` の設定キーとしてそのまま使え、値の変更は即座に反映される（設定から画像の変化まで約 0.17 秒、うちスクリーンショット取得が約 0.09 秒）。OpenCV で同じ規約（画素中心 `(i+0.5)/W`、バイリニア）で計算した期待画像と比較: 単位行列は完全一致、平行移動・拡大縮小・射影は 99% の画素で差 1 以下（RGB 0〜255）、入力の範囲外はアルファ 0。**座標の規約（15.2 の 1）を確認した** | 15.2 の 1 を確定 |
| 2026-11-15 | P0 | **`shader_text` を websocket で書き換えても再コンパイルされない**（赤一色のシェーダーに変えても画像は不変）。再コンパイルはフィルタの作成時・シーンの読み込み時、プロパティ画面でのファイル名・`from_file` の変更、「エフェクトを再読み込み」ボタンのときだけ（ソースコード 2.6.1 でも確認）。コンパイルに失敗すると、設定の `last_error` にエラー文（例: `error C1503: undefined variable`）が入り、ログに `[obs-shaderfilter] Unable to create effect` が出て、**映像はそのまま素通しになる**（画面にはエラーが出ない） | 15.4 の 3 の判断材料。作成後に `last_error` を確認する |
| 2026-11-15 | P0 | 原寸（1430×1240）の PNG のスクリーンショットは 1 枚 1.13 秒かかる（JPEG なら 0.09 秒、幅 320 の PNG で 0.09 秒）。反映の速さの計測には縮小したスクリーンショットを使う | なし |
| 2026-11-15 | P0 | 保存と再起動: OBS の終了時にシーンコレクションへ `id`/`versioned_id` = `shader_filter`、`settings` に `shader_text`（本文全体）と `m00`〜`m22`（既定値と同じ値も明示的に）が保存された。再起動後は保存した本文からエラーなくコンパイルされ（`last_error` なし、ログにエラーなし）、行列の値も復元された。比較の結果は再起動前と同じ（反映 0.147 秒）。テスト用フィルタは削除済み。**P0 の完了条件を満たした**（シェーダーの配布方法はインラインに決定、15.4 の 3） | 次は P2 |
| 2026-11-15 | P2 | `vision/homography.py` と単体テスト（`tests/test_homography.py`、26 件）。合成画像（対象面 600×340mm にマーカーを置き、既知の射影で 1920×1080 に写してノイズ σ=2 とぼかしを加える）で、検出（`detect.measure`）→ `solve` → シェーダーと同じ計算（`warp_like_shader`、P0 で OBS と一致を確認）で補正 → 再検出。**補正後の四隅は R の四隅から最大 0.09px（台形・回転・軽微の 3 種、傾き最大 9.3°）、傾き 16.7°（上辺 45% 短縮）でも 0.22px。** 補正後の外接矩形は R と ±1px で一致 | 15.2 の 1 を合成画像でも確認 |
| 2026-11-15 | P2 | 縦横比の推定（`markers`）: 閉じた形 `r = exp(−mean(log a_i(1)))` で求める（拡張企画 4.2 の 1 変数最適化と同じ解。辺は軸へ射影した長さで測る）。比率 0.57〜1.33・2 種の傾きで誤差は最大 0.17%（マーカー約 50〜60px）。ただし**マーカーが約 60px だと傾きによっては 0.5% 前後の系統誤差**が出る（フレーム間のばらつきは 0.04% 程度で、ノイズではなく角の位置の偏り）。約 120px にすると 0.3% 以下。当環境のマーカー（30mm、4K で約 230px）なら十分と見込む（P3 で確認） | 拡張企画 4.2 の精度見込みを更新 |
| 2026-11-15 | P2 | 四隅の割り当て（7.4 の 3、`x+y` / `x−y`）は面内の回転が 45° に近づくと 90° ずれる（50° 回転で縦横比の推定が +212%）。**面内の回転が ±35° を超えたら中断する**（`check_rotation`）。射影による傾き（台形）は 16.7° まで問題なし。カメラの 180° 回転はソースの座標のまま扱うので対象外。**P2 の完了条件を満たした** | 15.2 の 2 を確定 |
| 2026-11-15 | P1 | `obsctl/shader_filter.py`（フィルタの追加・版の確認・コンパイルエラーの検出・行列の設定・順序のチェック）と `experiments/p1_perspective.py`。カメラのソースの先頭に `Perspective`（`shader_filter`、v1、単位行列）を追加し、順序は `[0] Perspective`、`[1] Crop/Pad`、`[2] Color Correction`。`e4_aruco.py apply` の順序チェックを共通化し、射影補正のフィルタだけを前段に許す（有効で単位行列でない場合は外接矩形のクロップを中断） | 9.2 の 3 の変更を実装 |
| 2026-11-15 | P1 | 見た目の確認（配信・録画なし、Crop/Pad を一時無効にして全体を幅 1920 で比較）: カメラのノイズ（素の 2 枚の差）4.57 に対し、単位行列と素の差 4.37（一致）。平行移動・拡大縮小・射影で、期待画像（`warp_like_shader`）との差 2.69 / 4.70 / 5.79、補正しない場合の差 37〜43。反映は 0.11 秒（スクリーンショット取得を含む）。終了後に元の状態に戻ることを確認 | なし |
| 2026-11-15 | P1 | 配信中・録画中の更新（ローカル RTMP 受信へ配信、hybrid MP4 で録画）: 0.5 秒間隔で 20 回行列を変更（平行移動 ±0.01、射影 ±0.02）。10.5 秒でレンダリング・出力・配信のフレーム落ち 0/316、配信の再接続なし、録画時間は単調増加。受信した FLV（55.9 秒）は 1675/1675 パケット、最大間隔 34ms。録画（48.9 秒）は 1467/1467 フレーム、最大間隔 33.3ms、欠落なし。**P1 の完了条件を満たした** | 次は P3 |
| 2026-11-15 | P3 | 1 回目（現状の設置。`experiments/p3_perspective.py`）: 対象面は実測 250×174mm（上下・左右とも一致）。補正前の四隅は上辺 1632px・下辺 1812px（台形）、左右の辺は 4〜5° 傾く（正対とみなしていた設置でも射影の歪みがあった）。縦横比は target_mm 0.69600 に対しマーカーからの推定 0.69533（**−0.096%**）。R = (1134, 241, 1812×1261)。OBS に適用後、Crop/Pad を一時無効にした原寸のスクリーンショット（3840×2160）で再検出: **外側の四隅と R の四隅の差は最大 0.227px、四隅の縦横比は採用値と −0.027%**。シミュレーション（`warp_like_shader`）の予測（0.157px、−0.022%）とほぼ一致。自動配置（top-left、(0,0)-(3103,2160)）まで行い、ユーザーの目視で直線・比率・四隅を確認（トランジション後のプログラムも同じ） | なし |
| 2026-11-15 | P3 | 各マーカーの縦横比は補正後に 1.0072 / 1.0008 / 1.0009 / 0.9939（偏り最大 0.72%）。偏りの向きがマーカーごとに違うため、プリンタの縦横倍率の差ではなく、紙の浮き・反りかレンズ歪みによる局所的なものとみられる。縦横比の推定（4 枚の平均）への影響は −0.096% にとどまった | なし |
| 2026-11-15 | P3 | カメラを意図的に大きく傾けた 2 回目は行わない（ユーザー判断。1 回目の設置に約 10% の台形と 5° 程度の傾きがあり、強い傾きは P2 の合成画像で 16.7° まで確認済み）。**P3 の完了条件を満たした。射影補正の基礎技術確認（P0〜P3）を完了し、Phase 1 を完了とする** | 15章のステータスを更新 |
| 2026-11-15 | P3 | 手動テスト（スケッチブック、上のマーカー 195px・下 226px と縦方向の遠近が強い設置）で `p3_perspective.py measure` が例外で終了。R（2110×1628）を外接矩形の中心に置くと上にはみ出し、`y=0` に寄せられていた。補正後の上のマーカーがフレームの端に接し、確認のための再検出で検出されない（OpenCV は端に接するマーカーを検出しない）。白で余白を足して検出（`detect(pad_px=…)`）すると検出できるが、端に接する角は 5.5px ずれた。**R をフレームの端から 64px 以上離して置く**ように変更（R の位置は画質に影響しない。収まらなければ縮小して警告）し、同じ画像で四隅の誤差 0.131px。予測の再検出に失敗しても計算結果は保存するようにした | 15.3、拡張企画 4.1 |
| 2026-11-15 | P3 | 上記の修正後のユーザーによる手動テスト（同じスケッチブック、`aspect_source = "markers"`、縦横比 0.7725）: `measure` の予測は四隅の誤差 0.278px、R = (760, 64, 2110×1630)。`apply` 後の `verify` では**四隅が R の四隅から外側へ 2〜4px（最大 3.796px）ずれた**。縦横比の差は +0.008%、マーカーの縦横比の偏りは最大 0.68% で補正自体は正しい。verify の四隅を補正前の座標へ戻すと、計測時に対して中心のずれ 1px 未満・**一様に 1.00244 倍**。カメラは `focus_automatic_continuous=1`（オートフォーカス）のままで、OpenCV での計測時と OBS の使用時でピントの位置が変わり、像の大きさが 0.24% 変わった（フォーカスブリージング）とみられる（1 回目の 0.227px はピントがたまたま同じ位置だったと考えられる）。**±1px を保証するにはフォーカスの固定が必要**（7.3 の方針）。オートフォーカスのままなら誤差は 0.2〜0.3% 程度（4K で数 px、目視では分からない） | 7.3 と手動テスト手順に注意を追記。**決定（2026-11-15）: オートフォーカスによるずれは許容する。** 具体的な扱い（verify の許容差、警告の出し方など）は Phase 2 以降で設計する |
| 2026-11-23 | Phase 2 | 段階 2-3（`measure` / `apply` / `verify` / `layout` / `perspective` / `restore`）を実機で確認。`measure --runs 3`: 外接矩形は 3 回とも同じ、台形補正の予測は四隅のずれ 0.165px、縦横比 0.71316（markers）。`apply`（台形補正、top-center）: ソースサイズ 2141×1527 一致。`verify`: 倍率差 +0.23% に加え、倍率を除いた残差が 1.3〜1.6px 残った（中心から遠い角ほど大きい。補正前の座標で比べても 1.33px）。オートフォーカスで倍率だけでなくレンズ歪みもわずかに変わるためとみられる。補正後のマーカーは正方形（偏り 0.67% 以下）、縦横比の差 −0.015%。**決定（ユーザー）: OK_SCALED の残差の許容を tol と別に `residual_tol`（既定 2px）とする。** 平行移動の許容は `residual_tol + |倍率差| × フレームの対角線の半分`（ズームの中心が光軸のため）。再実行で OK_SCALED（残差 1.7px、撮るたびに形が変わる）。ユーザーの目視で確認。`restore`（適用前のスナップショットに戻す）→ `apply` の往復も確認 | 設計書 6.1、`[verify] residual_tol` |
| 2026-11-23 | Phase 2 | 段階 2-4（`obs-autocrop run`）を実機で確認。OBS 終了中から計測 → シーンファイルの確認（変更なし）→ OBS の起動（`Launcher`、出力は `~/.local/state/obs-autocrop/logs/`）→ 射影補正のフィルタの確認 → 適用（2142×1529 一致）→ verify（**OK**、四隅のずれ 最大 0.42px、倍率 0.9999。今回はピントが同じ位置に落ち着いた）→ 配置（top-center）まで約 8 秒、終了コード 0。ユーザーの目視で確認 | なし |
| 2026-11-23 | Phase 2 | 段階 2-5（微調整モード `adjust`）を実機で確認（ユーザーが対話で操作）。台形補正で微調整して保存すると、計測した R は `rect_measured` に残り、`verify` は常に計測した R と比べる | 設計書 3.4 |
| 2026-11-23 | Phase 2 | 段階 2-6: 手動テスト手順を CLI（`obs-autocrop`）で書き直し（`docs/manual-test.md`。旧版は `docs/manual-test-phase1.md`）、README を CLI 中心に整理。**Phase 2（段階 2-1〜2-6）を完了**。テスト 224 件 | 8章のステータス |
| 2026-11-15 | 15章 | `aspect_source` の既定を `target_mm` から `markers` に変更（ユーザー判断）。実寸の測定は不要にし、`target_mm` は任意の照合用とする。`solve()` の既定も変更し、`markers` モードでも `target_mm` があれば照合するようにした | 15.4 の 6、付録B、拡張企画 2章・4.2・8章 |
| 2026-11-15 | 15章 | 射影補正の拡張（`docs/PLAN_perspective.md`）を取り込む前の確認: obs-shaderfilter は未導入（`/usr/lib/x86_64-linux-gnu/obs-plugins/` に該当なし、`~/.config/obs-studio/plugins/` もない）。E4 の計測ではマーカーの写る大きさが 225〜236px と約 5% 違い、カメラは正対からわずかに傾いている | 15章を追加 |
| 2026-11-08 | 14章 | シーンアイテムの自動配置: 2310×1649 のクロップに `top-left` で適用。縦がいっぱい（拡大率 2160/1649）で表示範囲 (0, 0)–(3025, 2160)。初回は位置 3025.83 を指定したが OBS が 3026 に丸めて保存し、左端が 0.17px ずれた → 表示サイズを整数に切り捨てる方式に変更。Studio モードではプレビューにのみ反映され、ユーザーのトランジションでプログラムにも同じ配置で反映された。ユーザーの目視で確認 | 14章を実装済みに更新 |
| 2026-11-08 | E1/E2 | OBS 起動直後: ログ上はプロセス起動から websocket サーバー起動まで約 0.8 秒、シーン読み込み完了まで約 1.0 秒、接続・応答まで約 1.2 秒、ソースサイズ取得はその 0.7 秒後（計約 1.9 秒）。シーン読み込み前の接続では `GetVersion` が 207（NotReady）で失敗した → `wait_ready` で 207 を再試行するよう修正。**E1 の残りを完了** | 6.2 に追記 |
| 2026-11-28 | Phase 3 | 段階 3-1〜3-7: PyQt6 の GUI（`obs-autocrop gui`）。画面のモックでデザインレビュー（縦横比の固定、文言「映す範囲を微調整」「台形補正の手動調整」、タブ名「台形補正」）→ コントローラと作業スレッド → カメラのライブプレビューと計測 → OBS の起動・適用・確認・配置・元に戻す・出力のプレビュー → 操作の流れの見直し（3-5b: 作業の開始時のスナップショットと取り消し、閉じるときの確認、適用の質問を 1 つのダイアログに、Studio モードでは常にトランジション、失敗したら自動で戻す、段階の表示）→ 映す範囲の微調整 → 四隅のドラッグ編集。各段階を実機で確認 | 10章、docs/DESIGN_phase3.md、docs/UI_FLOW_phase3.md |
| 2026-11-28 | Phase 3 | 実機: カメラは逆さに設置しており、OBS ではシーンアイテムの負のスケール（scaleX・scaleY とも −1.35、180°）で戻している。ソースのスクリーンショット（`GetSourceScreenshot`）とカメラの生のフレームは逆さのまま → GUI のプレビューはシーンアイテムの反転（起動中は websocket、終了中はシーンファイル）に合わせて表示だけ反転する。座標はカメラの向きのまま | docs/DESIGN_phase3.md 3章 |
| 2026-11-28 | Phase 3 | 段階 3-8: 手動テスト手順の GUI 版（`docs/manual-test-gui.md`）、README・本書の更新。**Phase 3（段階 3-1〜3-8）を完了**。テスト 286 件 | 10章のステータス |

---

## 14. 将来の拡張

| 項目 | 内容 | 備考 |
|---|---|---|
| シーンアイテムの自動配置 | **実装済み（2026-11-08、`obsctl/layout.py`、`experiments/e5_layout.py`）。** クロップ後のソースを、アスペクト比を保ってキャンバスの内側に収まる最大の大きさ（縦または横がいっぱい）にし、`[layout] anchor` で選んだ位置に合わせる: `top-left`（左上を左上に）、`top-right`（右上を右上に）、`top-center`（上辺中央を上辺中央に） | 方式: 境界（`OBS_BOUNDS_SCALE_INNER`）は使わず、境界なしのまま `scaleX/Y` と `positionX/Y` を計算する（現在の反転＝負のスケールをそのまま保てるため）。アライメントは左上（5）にそろえる。回転・境界を使うアイテムは対象外。OBS 32 は位置を整数に丸めて保存するため、表示サイズを軸ごとに整数へ切り捨て、拡大率を軸ごとに決める（アスペクト比の誤差 1px 未満）。Studio モード（「シーンを複製」）ではプレビューにのみ反映されるため、プログラムへはトランジションで反映する（`--transition` でも可）。Phase 2 の統合フローでは、クロップの適用後に実行する（有効・無効を設定で選べるようにする） |

---

## 15. 拡張: 射影補正（台形補正）

> 詳細は [docs/PLAN_perspective.md](docs/PLAN_perspective.md)（以下「拡張企画」）。本章は本体の計画との関係、取り込み時の調整、未決定事項をまとめる。
> **ステータス: 基礎技術確認（P0〜P3）完了（2026-11-15）。** CLI・統合フローへの組み込みは Phase 2（完了 2026-11-23）、四隅の手動微調整は Phase 3（GUI、完了 2026-11-28）で行った。

### 15.1 概要
- カメラを正対させられない固定設置でも、台形歪み（と面内の回転）を補正した映像を OBS 内で得る。
- 四隅の検出（7.4）までは本体と同じ。外側の四隅から射影変換の逆行列 H⁻¹ を求め、obs-shaderfilter のシェーダーフィルタに websocket で 9 個の float として渡す。
- 補正のオン・オフは OBS のフィルタの有効・無効で切り替える。ソースのフィルタなので、Studio モードでもプレビューとプログラムの両方に反映される（8章の注意はシーンアイテムの配置のみ）。
- 追加するモジュール: `vision/homography.py`（OS 非依存、外部依存なし）、`obsctl/shader_filter.py`、`shaders/perspective.shader`。実験は P0〜P3（拡張企画 10章、順序は P0 → P2 → P1 → P3）。

### 15.2 本体との整合（取り込み時の調整）
1. **座標の規約をそろえる。** 7.4 の角の座標は画素中心を整数とする。正規化は `u = (x + 0.5) / W`、`v = (y + 0.5) / H` とし、シェーダーの UV（画素中心が `(i + 0.5) / W`）と一致させる。P2 の単体テストで確認する。
2. **四隅の割り当ては 7.4 の 3 をそのまま使う。** 外側の角は「4 枚の中心から最も遠い角」、四隅は画像上の座標で決めるため、マーカーの向きや ID の配置に依存しない。**P2 で確認:** 射影による傾きは 16.7° でも問題ないが、面内の回転が 45° に近づくと割り当てが 90° ずれるため、±35° を超えたら中断する。当環境ではカメラの映像が机に対して 180° 回転しているが、補正はソースの座標で行い、反転は従来どおりシーンアイテムの負のスケールで行う。
3. **「キャンバス」の用語。** 拡張企画では撮影対象の板を「キャンバス」と呼んでいたが、本体では OBS のキャンバス（3840×2160）の意味で使っている。撮影対象の板は「対象面」と呼び、設定は `canvas_mm` を **`target_mm`** に改名した（2026-11-15 決定）。
4. **マーカーの大きさの見込み。** 拡張企画 4.2 の精度見込みはマーカー 50px を想定しているが、E4 では 30mm のマーカーが 4K で約 230px に写った。角の誤差が同程度なら、`markers` による縦横比の推定は 0.3% より良くなる見込み（P2・P3 で確認する）。
5. **整合チェックの変更**（9.2 の 3）。既存の `e4_aruco.py apply` と Phase 2 の `apply` / `run` は、拡張を有効にしたときだけフィルタ順序の条件を切り替える。
6. **プラグインへの依存。** obs-shaderfilter は当環境に未導入（13章）。導入はユーザーの操作として確認を取ってから行う（0章）。未導入時やフィルタがない場合は、作成せずにエラーと案内を出す（拡張企画 6章、本体 4.3）。

### 15.3 動作モード（2026-11-15 決定）
- **射影補正で「正対化」だけを行い、切り出しは既存の Crop/Pad、配置は 14章の自動配置で行う**（拡張企画 12章の 2 の後者）。
  - 補正後の矩形（縦横比 r）を、ソースのフレーム内の軸平行・整数ピクセルの矩形 R として決める。シェーダーは外側の四隅を R の四隅に写す。
  - R をそのまま Crop/Pad のクロップ値とすれば、クロップの適用（6.3）、9.2 の残りのチェック、自動配置（14章）を変更せずに使える。拡張企画 12章の 1（`contain` / `cover` / `stretch`）は、14章の自動配置（`contain` 相当）が担うため、シェーダー側では不要になる。
  - R の大きさは、再サンプリングで縮小しないよう、補正前の四辺のうち長い方の辺に合わせ、フレームに収まらなければ縮小して警告する。位置は補正前の四隅の外接矩形の中心に合わせ、フレームの端から 64px 以上離す（端に接すると補正後のマーカーも端に接し、確認の再検出が不安定になるため。P3 の手動テストで確認）。
  - 補正しない場合（拡張が無効、またはシェーダーフィルタが無効）でも、Crop/Pad の値として従来の外接矩形（7.4 の 5）を使えるよう、計測結果には両方を保存する。
- 射影変換だけで完結させる方式（Crop/Pad を無効にする）は、R の算出と出力の縦横比の扱いがシェーダーに入り込み、本体の仕組みを再利用できないため採らない。

### 15.4 決定事項と未決定事項

| # | 論点 | 結論 |
|---|---|---|
| 1 | `canvas_mm` の改名 | **決定:** `target_mm` に改名（15.2 の 3） |
| 6 | 縦横比の決め方の既定（`aspect_source`） | **決定（2026-11-15）: `markers`。** 縦横比はマーカーが正方形であることから推定し、対象面の実寸の測定を不要にする（P3 で実寸との差 −0.096%）。`target_mm` は任意で、指定すれば `aspect_verify` で推定値と照合する（どちらのモードでも）。寸法が分かっている場合や厳密にしたい場合は `aspect_source = "target_mm"`。シェーダーが受け取るのは行列だけで、縦横比（実寸）は計測時の計算にのみ使う |
| 2 | 動作モード | **決定:** 15.3 |
| 3 | シェーダーの配布方法 | **決定（2026-11-15）: インライン。** リポジトリの `shaders/perspective.shader` を正とし、ツールが本文を `shader_text` に書き込んでフィルタを作る。1 行目の版の印（`// obs-autocrop-perspective v1`）を OBS 側と比べ、古ければ明示的なコマンド（ユーザーの確認あり）でフィルタを作り直す（`RemoveSourceFilter` → `CreateSourceFilter` → 順序を先頭に戻す）。websocket で本文を書き換えても再コンパイルされないため（P0）。作成後は `last_error` を確認し、エラーがあれば中断する（失敗は素通しになるため） |
| 4 | GUI での四隅の手動微調整 | **決定:** Phase 3 に含める |
| 5 | 着手時期 | **決定:** 基礎技術確認（P0〜P3）を Phase 1 に加える |

---

## 付録A: ディレクトリ構成

```
obs-autocrop/
├── pyproject.toml
├── config.example.toml
├── PLAN.md
├── src/obs_autocrop/
│   ├── config.py
│   ├── app/              {settings, store, session, measure, apply, verify, adjust, run, interaction, errors}.py   # Phase 2（docs/DESIGN_phase2.md）
│   │                     {corners, live, markers}.py   # Phase 3 で追加（四隅の編集の計算、カメラのライブプレビュー、マーカーの生成。Qt なし）
│   ├── cli/              {main, commands, console, render}.py   # Phase 2
│   ├── models.py         # CameraIdentity, CameraSourceConfig, CropRect など（OS 非依存）
│   ├── obsctl/           {scene_file.py, ws_client.py, device_id.py, layout.py, launcher.py, shader_filter.py}   # OS 非依存（shader_filter.py は 15章）
│   ├── platforms/
│   │   ├── __init__.py   # get_platform()、UnsupportedPlatform
│   │   ├── base.py       # インターフェース（typing.Protocol）
│   │   ├── mock.py       # テスト用
│   │   └── linux/        {camera.py, controls.py, formats.py, capture.py, obs_paths.py, obs_process.py, v4l2_source.py}
│   ├── vision/           {markers.py, capture.py, detect.py, homography.py}   # OS 非依存（homography.py は 15章）
│   └── gui/              {app, main_window, controller, state, preview, dialogs, workers, interaction, mock}.py   # Phase 3（docs/DESIGN_phase3.md）
├── experiments/  {e0_inspect.py, e1_websocket.py, e2_scene_file.py, e3_devices.py, e4_aruco.py, e5_layout.py}
├── tools/        # 単独で使える検証・保守用ツール
│   ├── rtmp_sink.py      # ローカル RTMP 受信と映像ファイルの欠落検査（標準ライブラリ + ffmpeg、E1）
│   ├── fix_scale_ref.py  # キャンバス変更後のシーンアイテムの scale_ref 修正（E2）
│   ├── corner_sheets.py  # 範囲の四隅にマーカーを置いた印刷用 PDF
│   └── make_icon.py      # アプリのアイコンを assets/ の SVG から作る
├── shaders/      {perspective.shader}   # 射影補正（15章）
├── assets/       {aruco-corners.svg}   # アプリのアイコンの編集用の元ファイル（Inkscape。tools/make_icon.py で gui/resources/ に書き出す）
├── markers/      # 生成済みの印刷用マーカー（PDF・PNG。4 枚、A4 横・B4 横の四隅に置いたシート）
├── docs/         {manual-test.md, manual-test-gui.md, manual-test-phase1.md, PLAN_perspective.md, install-shaderfilter.md, DESIGN_phase2.md, DESIGN_phase3.md, UI_FLOW_phase3.md}   # 手動テスト手順（CLI・GUI）、射影補正の拡張企画、obs-shaderfilter の導入手順、設計
├── tests/        {fixtures/, test_*.py}
├── backups/      # .gitignore に追加
└── logs/         # .gitignore に追加
```

## 付録B: config.example.toml

```toml
[platform]
obs_flavor = "native"                    # native | flatpak（Linux 実装が解釈する）

[obs]
config_dir  = "~/.config/obs-studio"      # Flatpak 版: ~/.var/app/com.obsproject.Studio/config/obs-studio
launch_cmd  = ["obs"]                     # Flatpak 版: ["flatpak", "run", "com.obsproject.Studio"]
extra_args  = []                          # 例: ["--disable-shutdown-check"]
collection  = ""                          # 空の場合は現在のコレクションを使う
scene       = ""                          # 起動時のシーン（任意）
ready_timeout_s = 30

[obs.websocket]
host = "localhost"
port = 4455
password = ""                             # 空の場合は plugin_config から読む

[target]
source_name = "Camera"
source_uuid = ""                          # 任意。指定した場合はこちらを優先する
filter_name = "Crop/Pad"

[camera]
by_id = ""
by_path = ""
vendor_id = ""
product_id = ""
serial = ""                               # 同一機種が複数ある場合に指定する
name = ""
device_id_mode = "resolved"               # resolved | link | none

[camera.format]                           # OBS 側が -1 の場合に使う
width = 3840
height = 2160
fourcc = "MJPG"
fps = 30

[camera.controls]                         # 名前は devices controls で確認する
# focus_automatic_continuous = 0
# focus_absolute = 0
# zoom_absolute = 0
# pan_absolute = 0
# tilt_absolute = 0

[markers]
dictionary = "DICT_4X4_50"
ids = [0, 1, 2, 3]                        # 左上, 右上, 右下, 左下
target_px = 50
quiet_zone_cells = 2

[measure]
warmup_frames = 30
measure_frames = 10
min_valid = 5
margin_px = 0
skew_tol_ratio = 0.01
adaptive_win_max = 103                    # ArUco 適応的二値化の窓の最大（OpenCV 既定 23。大きいマーカー向け、E4）
adaptive_win_step = 10

[perspective]                             # 射影補正（15章、docs/PLAN_perspective.md 8章）
enabled = true
filter_name = "Perspective"
shader_path = "shaders/perspective.shader"  # 本文を shader_text にインラインで書き込む
aspect_source = "markers"                 # markers（既定。マーカーから推定、実寸の測定は不要）| target_mm
# target_mm = [250, 174]                  # 任意。対象面の実寸（W, H、mm）。target_mm モードでは必須。比だけを使う
aspect_verify = true                      # target_mm があるとき、マーカーからの推定値と照合して警告する
aspect_verify_tol = 0.01
aspect_residual_warn = 0.01
outside = "transparent"                   # transparent | black
max_skew_warn_deg = 25

[layout]                                  # シーンアイテムの自動配置（14章）
enabled = true                            # apply / run のあとに自動配置する（--no-layout で省略）
anchor = "top-center"                     # top-left | top-right | top-center

[verify]                                  # 補正後の確認（docs/DESIGN_phase2.md 6.1）
tol = 1.0                                 # 四隅の許容差（px）
scale_tol = 0.005                         # 一様な倍率差の許容（オートフォーカスによる。0.5%）
residual_tol = 2.0                        # 倍率差を除いた残差の許容（px）。オートフォーカスで歪みも少し変わるため
```
