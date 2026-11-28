# 印刷用マーカー（生成済み）

ArUco `DICT_4X4_50`、ID 0〜3、黒枠の 1 辺 29.97mm（要求 30mm、300dpi）。どれも等倍（100%、ページに合わせない）で印刷し、スケールを定規で確認する。

| ファイル | 用紙 | 内容 |
|---|---|---|
| `aruco-30.0mm.pdf` | A4 縦 | 4 枚のマーカー（切り取って対象の範囲の四隅に置く）。ページ下に 50mm のスケール |
| `aruco-30.0mm-id0.png`〜`id3.png` | — | マーカー 1 枚ずつ（白い余白付き、300dpi の情報付き） |
| `aruco-corners-A4-landscape-on-A3-30.0mm.pdf` | A3 横 | A4 横（297×210mm）の範囲の四隅にマーカー。黒枠の外側の角 = 範囲の角。縦横に 100mm のスケール |
| `aruco-corners-B4-landscape-on-A3-30.0mm.pdf` | A3 横 | B4 横（JIS、364×257mm）の範囲の四隅にマーカー。同上 |

- 四隅に置いたシートは、マーカーの白い余白が範囲の外にはみ出すため、範囲より大きな用紙に印刷する。
- 範囲の実寸がわかるので、`config.toml` の `[perspective] target_mm` に `[297, 210]` または `[364, 257]` を入れると、マーカーから推定した縦横比の照合に使える（任意）。

作り直し:

```sh
.venv/bin/obs-autocrop markers generate --size-mm 30 --out markers
.venv/bin/python tools/corner_sheets.py --out markers          # --area A4|B4、--page A3|B3、--size-mm N
```
