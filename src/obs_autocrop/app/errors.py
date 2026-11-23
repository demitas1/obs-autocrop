"""アプリ層の例外と終了コード（docs/DESIGN_phase2.md 3.5）。

既存の例外（models・vision・obsctl）はそのまま使い、exit_code() で終了コードに対応付ける。
"""

from __future__ import annotations

from enum import IntEnum

from obs_autocrop.models import CameraError, ObsRunning


class ExitCode(IntEnum):
    OK = 0
    FAILED = 1          # 判定が不合格（verify、計測の再現性）
    CONFIG = 2          # 設定の誤り・不足
    OBS_STATE = 3       # OBS の状態が手順の前提と違う（起動中・未起動・接続できない）
    CONSISTENCY = 4     # 整合チェックの失敗（PLAN.md 9.2）、射影補正のフィルタの問題
    MEASUREMENT = 5     # カメラ・計測・計算の失敗
    CANCELLED = 6       # ユーザーが確認で中止


class AppError(Exception):
    exit_code: ExitCode = ExitCode.FAILED


class ConfigError(AppError):
    exit_code = ExitCode.CONFIG


class ObsNotRunning(AppError):
    exit_code = ExitCode.OBS_STATE


class ObsTimeout(AppError):
    exit_code = ExitCode.OBS_STATE


class ConsistencyError(AppError):
    exit_code = ExitCode.CONSISTENCY

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


class VerifyFailed(AppError):
    exit_code = ExitCode.FAILED


class Cancelled(AppError):
    exit_code = ExitCode.CANCELLED


def exit_code(exc: BaseException) -> ExitCode:
    """例外 → 終了コード。アプリ層の例外は自身の exit_code、既存の例外は種類で決める。"""
    # 循環 import を避けるため、既存の例外はここで読み込む
    from obs_autocrop.obsctl.layout import LayoutUnsupported
    from obs_autocrop.obsctl.shader_filter import ShaderFilterError
    from obs_autocrop.vision.capture import CaptureError
    from obs_autocrop.vision.detect import MeasurementFailed
    from obs_autocrop.vision.homography import PerspectiveError

    if isinstance(exc, AppError):
        return exc.exit_code
    if isinstance(exc, ObsRunning):
        return ExitCode.OBS_STATE
    if isinstance(exc, (ShaderFilterError, LayoutUnsupported)):
        return ExitCode.CONSISTENCY
    if isinstance(exc, (CameraError, CaptureError, MeasurementFailed, PerspectiveError)):
        return ExitCode.MEASUREMENT
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return ExitCode.OBS_STATE
    if isinstance(exc, KeyboardInterrupt):
        return ExitCode.CANCELLED
    return ExitCode.FAILED
