"""GUI の状態と、状態ごとに押せる操作（docs/DESIGN_phase3.md 4章）。Qt に依存しない。

段階 3-1（モック）でレビューし、3-3 の Controller がそのまま使う。
"""

from __future__ import annotations

from enum import Enum


class State(str, Enum):
    IDLE = "idle"                       # 何もしていない（OBS 終了中）
    PREVIEWING = "previewing"           # カメラのライブプレビュー中
    MEASURING = "measuring"             # 計測中
    MEASURED = "measured"               # 計測済み（カメラは解放済み）
    LAUNCHING = "launching"             # OBS の起動・接続を待っている
    CONNECTED = "connected"             # OBS に接続済み（適用・確認・配置・微調整ができる）
    EDITING_CORNERS = "editing_corners"  # 台形補正の四隅を編集中
    WORKING = "working"                 # OBS への操作の実行中（適用・確認など）
    ERROR = "error"                     # エラー（理由を表示し、直前の状態に戻る）


LABELS = {
    State.IDLE: "待機中", State.PREVIEWING: "カメラのプレビュー中", State.MEASURING: "計測中",
    State.MEASURED: "計測済み", State.LAUNCHING: "OBS の起動を待っています", State.CONNECTED: "OBS に接続済み",
    State.EDITING_CORNERS: "台形補正を手動調整中", State.WORKING: "実行中", State.ERROR: "エラー",
}

# 操作（ボタン・メニュー）の名前
ACTIONS = ("preview", "measure", "launch_obs", "apply", "verify", "layout", "restore",
           "crop", "crop_reset", "crop_save", "corner_edit", "corner_reset", "corner_save", "markers", "scene_write",
           "perspective_filter")

_TABLE: dict[State, set[str]] = {
    State.IDLE: {"preview", "measure", "launch_obs", "markers", "scene_write"},
    State.PREVIEWING: {"preview", "measure", "markers"},
    State.MEASURING: set(),
    State.MEASURED: {"preview", "measure", "launch_obs", "markers", "scene_write"},
    State.LAUNCHING: set(),
    State.CONNECTED: {"apply", "verify", "layout", "restore", "crop", "crop_reset", "crop_save", "corner_edit",
                      "markers", "perspective_filter"},
    State.EDITING_CORNERS: {"verify", "layout", "corner_edit", "corner_reset", "corner_save"},
    State.WORKING: set(),
    State.ERROR: {"markers"},
}


def enabled_actions(state: State, *, perspective: bool, has_measurement: bool) -> set[str]:
    """状態で押せる操作。台形補正でなければ四隅の編集とフィルタの管理は押せない。計測結果がなければ適用・保存などは押せない。"""
    acts = set(_TABLE[state])
    if not perspective:
        acts -= {"corner_edit", "corner_reset", "corner_save", "perspective_filter"}
    if not has_measurement:
        acts -= {"apply", "verify", "crop_reset", "crop_save", "corner_edit", "corner_reset", "corner_save",
                 "scene_write"}
    return acts


# ---------------------------------------------------------------- 段階の表示（docs/UI_FLOW_phase3.md 7.3、段階 3-5b）

STEPS = (("preview", "プレビュー"), ("measure", "計測"), ("launch", "OBS 起動"), ("apply", "適用"),
         ("verify", "確認"), ("adjust", "微調整"))
# 表示の種類: done（済み）、current（実行中）、next（次にする）、ng（確認が NG）、todo（まだ）、optional（任意）


def steps(state: State, *, has_measurement: bool, connected: bool, applied: bool,
          verdict: str = "", adjusted: bool = False) -> list[tuple[str, str, str]]:
    """段階ごとの (名前, 表示名, 種類)。状態と、このセッションでの操作の記録から決める。"""
    done = {
        "preview": has_measurement,          # 計測結果があればプレビューは済んだものとする
        "measure": has_measurement,
        "launch": connected,
        "apply": applied,
        "verify": applied and verdict in ("OK", "OK_SCALED"),
        "adjust": adjusted,                  # 映す範囲の微調整（3-6）・四隅の編集（3-7）をした
    }
    current = {State.PREVIEWING: "preview", State.MEASURING: "measure", State.LAUNCHING: "launch",
               State.EDITING_CORNERS: "adjust"}.get(state)
    ng = applied and verdict == "NG"
    if ng:
        nxt = None                           # 確認が NG: 次の段階は示さない（取り消し・計測し直し・微調整はユーザーが選ぶ）
    elif state == State.PREVIEWING:
        nxt = "measure"
    elif current is not None:
        nxt = None
    else:
        nxt = next((k for k, _ in STEPS if not done[k]), None)
    out = []
    for key, label in STEPS:
        if key == current:
            kind = "current"
        elif key == "verify" and ng:
            kind = "ng"
        elif done[key]:
            kind = "done"
        elif key == nxt:
            kind = "next" if key != "adjust" else "optional"
        else:
            kind = "todo"
        out.append((key, label, kind))
    return out
