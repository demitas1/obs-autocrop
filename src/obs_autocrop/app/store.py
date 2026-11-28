"""計測結果と適用前の状態の保存（docs/DESIGN_phase2.md 3.2、PLAN.md 7.5）。

保存先は AppPaths.state_dir()（Linux は ~/.local/state/obs-autocrop）:

    last_measurement.json        最新の計測結果（apply --from-last が使う）
    history/<時刻>.json          計測結果の履歴
    snapshots/<時刻>.json        適用前の OBS の状態（restore が使う）
    log.jsonl                    操作の記録（1 行 1 件）

書き込みは一時ファイルに書いてから置き換える（途中で止まっても壊れたファイルを残さない）。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from obs_autocrop.app.errors import AppError
from obs_autocrop.app.settings import CropMode
from obs_autocrop.models import CropRect

SCHEMA = 1


class StoreError(AppError):
    pass


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _rect(d: dict | None) -> CropRect | None:
    return CropRect(int(d["x"]), int(d["y"]), int(d["w"]), int(d["h"])) if d else None


# ---------------------------------------------------------------- 計測結果

@dataclass
class MeasurementRecord:
    """1 回の計測の結果。外接矩形（補正なし）と射影補正の結果（R・行列）の両方を持つ。"""

    timestamp: str
    camera: dict                  # {"identity": {...}, "node": "/dev/video0"}
    format: dict                  # {"width", "height", "fourcc", "fps"}
    markers: dict                 # ids, positions, corners, corner_std, frames_valid, frames_total
    bbox: CropRect                # 補正なしのクロップ（外接矩形）
    perspective: dict | None      # vision.homography.PerspectiveResult.to_dict()。計算できなければ None
    prediction: dict | None = None
    warnings: list[str] = field(default_factory=list)
    label: str = ""
    schema: int = SCHEMA
    images: dict = field(default_factory=dict)   # 画像のパス（frame: 計測時の生のフレーム、overlay、rectified_sim）

    @property
    def frame_size(self) -> tuple[int, int]:
        return int(self.format["width"]), int(self.format["height"])

    @property
    def perspective_rect(self) -> CropRect | None:
        return _rect(self.perspective["rect"]) if self.perspective else None

    @property
    def perspective_matrix(self) -> np.ndarray | None:
        return np.array(self.perspective["matrix"], float) if self.perspective else None

    def crop_for(self, mode: CropMode) -> CropRect:
        """モードに応じたクロップ（補正なしは外接矩形、台形補正は R）。"""
        if mode == CropMode.BBOX:
            return self.bbox
        r = self.perspective_rect
        if r is None:
            raise StoreError("この計測結果には台形補正の結果がありません（計算に失敗しています）。"
                             "補正なし（--mode bbox）で適用するか、計測し直してください")
        return r

    @property
    def measured_rect(self) -> CropRect | None:
        """計測で求めた R（微調整してもこちらは変わらない。verify の期待値に使う）。"""
        if not self.perspective:
            return None
        return _rect(self.perspective.get("rect_measured") or self.perspective["rect"])

    def with_crop(self, mode: CropMode, rect: CropRect, label: str | None = None) -> "MeasurementRecord":
        """クロップを微調整した計測結果（2-5）。台形補正は R を rect_measured に残し、rect を差し替える。"""
        from dataclasses import replace
        if mode == CropMode.BBOX:
            new = replace(self, bbox=rect)
        else:
            if not self.perspective:
                raise StoreError("この計測結果には台形補正の結果がありません")
            p = dict(self.perspective)
            p.setdefault("rect_measured", p["rect"])
            p["rect"] = {"x": rect.x, "y": rect.y, "w": rect.w, "h": rect.h}
            new = replace(self, perspective=p)
        return replace(new, timestamp=now_iso(), label=label if label is not None else (self.label + "+adjusted"),
                       warnings=list(self.warnings))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["bbox"] = asdict(self.bbox)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "MeasurementRecord":
        schema = d.get("schema")
        if schema != SCHEMA:
            raise StoreError(f"計測結果の形式の版が {schema!r} です（このバージョンが読めるのは {SCHEMA}）")
        try:
            return cls(d["timestamp"], d["camera"], d["format"], d["markers"], _rect(d["bbox"]),
                       d.get("perspective"), d.get("prediction"), list(d.get("warnings", [])),
                       d.get("label", ""), schema, dict(d.get("images") or {}))
        except (KeyError, TypeError) as e:
            raise StoreError(f"計測結果の形式が正しくありません: {e}") from e


# ---------------------------------------------------------------- 適用前の状態

@dataclass
class Snapshot:
    """適用前の OBS の状態（射影補正・Crop/Pad・シーンアイテムの配置）。restore で戻す。"""

    timestamp: str
    source: str
    crop: dict                         # {"name", "enabled", "settings"}
    perspective: dict | None = None    # {"name", "enabled", "matrix"}。フィルタがなければ None
    item: dict | None = None           # {"scene", "item_id", "transform": {alignment, positionX, ...}}
    schema: int = SCHEMA

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Snapshot":
        if d.get("schema") != SCHEMA:
            raise StoreError(f"スナップショットの形式の版が {d.get('schema')!r} です（読めるのは {SCHEMA}）")
        try:
            return cls(d["timestamp"], d["source"], d["crop"], d.get("perspective"), d.get("item"), d["schema"])
        except (KeyError, TypeError) as e:
            raise StoreError(f"スナップショットの形式が正しくありません: {e}") from e


# ---------------------------------------------------------------- 保存先

def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, default=str)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise StoreError(f"ファイルがありません: {path}") from e
    except json.JSONDecodeError as e:
        raise StoreError(f"JSON を読めません: {path}: {e}") from e


def _new_path(directory: Path) -> Path:
    """<時刻>.json（ミリ秒まで）。同じ名前があれば -1、-2 … を付けて重複を避ける（上書きしない）。"""
    stem = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    p, n = directory / f"{stem}.json", 0
    while p.exists():
        n += 1
        p = directory / f"{stem}-{n}.json"
    return p


class StateStore:
    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser()

    @property
    def last_path(self) -> Path:
        return self.root / "last_measurement.json"

    def save_measurement(self, rec: MeasurementRecord) -> Path:
        """履歴に保存し、最新としても保存する。履歴のパスを返す。"""
        data = rec.to_dict()
        hist = _new_path(self.root / "history")
        _write_json(hist, data)
        _write_json(self.last_path, data)
        return hist

    def load_measurement(self, path: Path | str | None = None) -> MeasurementRecord:
        p = Path(path) if path else self.last_path
        if not path and not p.exists():
            raise StoreError("保存された計測結果がありません。先に measure を実行してください")
        return MeasurementRecord.from_dict(_read_json(p))

    def history(self) -> list[Path]:
        """計測結果の履歴（新しい順）。"""
        return sorted((self.root / "history").glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True)

    def save_snapshot(self, snap: Snapshot) -> Path:
        p = _new_path(self.root / "snapshots")
        _write_json(p, snap.to_dict())
        return p

    def load_snapshot(self, path: Path | str) -> Snapshot:
        return Snapshot.from_dict(_read_json(Path(path)))

    def snapshots(self) -> list[Path]:
        return sorted((self.root / "snapshots").glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True)

    def log(self, event: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        rec = {"timestamp": now_iso(), **event}
        with (self.root / "log.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
