"""アプリのアイコン（src/obs_autocrop/gui/resources/obs-autocrop.svg）を、Inkscape で編集した SVG から作る。

編集用の SVG（既定 assets/aruco-corners.svg）から図形（rect と、平行移動した g の中の rect）だけを取り出し、
Inkscape の編集情報・未使用の style・元のコメントを除いて書き出す。書き出した後、元の SVG と描画を比べて
画素の差が許容内か確かめる（Qt の QSvgRenderer、16〜512px）。

    .venv/bin/python tools/make_icon.py [SRC] [--out FILE]

扱えるのは rect（fill・stroke・stroke-width・stroke-linejoin・fill-opacity・opacity）と、translate だけの g。
それ以外の要素（path など）があれば止める（取り出し方を足す）。
"""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

NS = "{http://www.w3.org/2000/svg}"
REPO = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO / "src" / "obs_autocrop" / "gui" / "resources" / "obs-autocrop.svg"
HEADER = ("<!-- obs-autocrop のアイコン（四隅に ArUco マーカーを置いた対象の範囲）。"
          "このリポジトリと同じ GPL-3.0-or-later -->")
KEEP = ("fill", "fill-opacity", "opacity", "stroke", "stroke-width", "stroke-linejoin")
SKIP_TAGS = {NS + "defs", NS + "style", NS + "metadata", NS + "title", NS + "desc"}


def num(v: float | str) -> str:
    return f"{float(v):.7f}".rstrip("0").rstrip(".")


def style_of(el) -> dict[str, str]:
    st = dict(kv.split(":", 1) for kv in el.get("style", "").split(";") if ":" in kv)
    for k in KEEP:                       # 属性で書かれた値も拾う（style が優先）
        if el.get(k) is not None:
            st.setdefault(k, el.get(k))
    return st


def hidden(el) -> bool:
    return style_of(el).get("display") == "none" or el.get("display") == "none"


def rect(el, tx: float, ty: float, indent: str) -> str:
    st = style_of(el)
    attrs = [f'x="{num(float(el.get("x", 0)) + tx)}"', f'y="{num(float(el.get("y", 0)) + ty)}"',
             f'width="{num(el.get("width"))}"', f'height="{num(el.get("height"))}"']
    if "fill" in st:
        attrs.append(f'fill="{st["fill"]}"')
    for k in ("fill-opacity", "opacity"):
        if k in st and float(st[k]) != 1:
            attrs.append(f'{k}="{num(st[k])}"')
    if st.get("stroke", "none") != "none":
        attrs += [f'stroke="{st["stroke"]}"', f'stroke-width="{num(st.get("stroke-width", 1))}"']
        if "stroke-linejoin" in st:
            attrs.append(f'stroke-linejoin="{st["stroke-linejoin"]}"')
    return f"{indent}<rect {' '.join(attrs)}/>"


def translate(el) -> tuple[float, float]:
    t = el.get("transform", "").strip()
    if not t:
        return 0.0, 0.0
    m = re.fullmatch(r"translate\(\s*([-\d.e]+)\s*[, ]\s*([-\d.e]+)\s*\)", t)
    if not m:
        raise SystemExit(f"エラー: translate 以外の transform は扱えません: {el.get('id')} {t!r}")
    return float(m.group(1)), float(m.group(2))


def convert(src: Path) -> str:
    root = ET.parse(src).getroot()
    out = []

    def walk(parent, tx: float, ty: float, indent: str) -> None:
        for el in parent:
            if not isinstance(el.tag, str) or el.tag in SKIP_TAGS or not el.tag.startswith(NS) or hidden(el):
                continue                                   # コメント、Inkscape の要素（namedview など）、非表示
            if el.tag == NS + "rect":
                if el.get("transform"):
                    raise SystemExit(f"エラー: transform 付きの rect は扱えません: {el.get('id')}")
                out.append(rect(el, tx, ty, indent))
            elif el.tag == NS + "g":
                dx, dy = translate(el)
                out.append(f"{indent}<g>")
                walk(el, tx + dx, ty + dy, indent + "  ")
                out.append(f"{indent}</g>")
            else:
                raise SystemExit(f"エラー: 扱えない要素です: {el.tag.replace(NS, '')} {el.get('id')}（tools/make_icon.py に追加）")

    walk(root, 0.0, 0.0, "  ")
    vb = root.get("viewBox", "0 0 32 32")
    w, h = vb.split()[2:4]
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + HEADER + "\n"
            f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" viewBox="{vb}" width="{num(w)}" height="{num(h)}">\n'
            + "\n".join(out) + "\n</svg>\n")


def render_diff(a: Path, b: Path) -> dict[int, int]:
    """2 つの SVG を描いた画素の差の最大（大きさごと）。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import numpy as np
    from PyQt6.QtGui import QGuiApplication, QImage, QPainter
    from PyQt6.QtSvg import QSvgRenderer
    _app = QGuiApplication.instance() or QGuiApplication([])

    def render(path: Path, s: int):
        img = QImage(s, s, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        QSvgRenderer(str(path)).render(p)
        p.end()
        bits = img.constBits()
        bits.setsize(img.sizeInBytes())
        return np.frombuffer(bits, np.uint8).reshape(s, s, 4).astype(int)

    return {s: int(np.abs(render(a, s) - render(b, s)).max()) for s in (16, 32, 48, 128, 512)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", nargs="?", type=Path, default=REPO / "assets" / "aruco-corners.svg", help="編集用の SVG")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    svg = convert(args.src)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(svg, encoding="utf-8")
    diff = render_diff(args.src, args.out)
    print(f"書き出しました: {args.out}（{len(svg)} バイト）")
    print("元との描画の差（画素値の差の最大、0〜255）: " + "  ".join(f"{s}px {d}" for s, d in diff.items()))
    if max(diff.values()) > 2:
        print("エラー: 描画が元と違います（扱えない書き方がある可能性）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
