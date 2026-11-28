import os

# GUI のテスト（pytest-qt）は画面なしで実行する（docs/DESIGN_phase3.md 6章）
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
