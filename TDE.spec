# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for TDE (TFT Decision Engine) Windows 64-bit Portable Edition."""
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve()

# Bundle RapidOCR config/yaml files + ONLY the PP-OCRv6 recognition model (~20MB),
# skipping unused detection/classification ONNX models to keep the zip lean.
rapidocr_datas = [
    (src, dst)
    for src, dst in collect_data_files("rapidocr", include_py_files=False)
    if not src.lower().endswith(".onnx") or Path(src).name == "PP-OCRv6_rec_small.onnx"
]

app_datas = [
    (str(ROOT / "tft_assistant" / "assets"), "tft_assistant/assets"),
    *rapidocr_datas,
]

app_binaries = [
    *collect_dynamic_libs("onnxruntime"),
]

hidden_imports = [
    *collect_submodules(
        "rapidocr",
        filter=lambda name: not any(
            bad in name for bad in (".torch", ".paddle", ".openvino", ".tensorrt", ".mnn")
        ),
    ),
    "onnxruntime",
    "onnxruntime.capi.onnxruntime_pybind11_state",
    "cv2",
    "yaml",
    "omegaconf",
    "pyclipper",
    "shapely",
]

excludes = [
    "tkinter",
    "_tkinter",
    "torch",
    "torchvision",
    "torchaudio",
    "paddle",
    "paddlepaddle",
    "openvino",
    "tensorrt",
    "tensorflow",
    "keras",
    "sklearn",
    "sympy",
    "triton",
    "numba",
    "llvmlite",
    "rapidocr.inference_engine.torch",
    "rapidocr.inference_engine.paddle",
    "rapidocr.inference_engine.openvino",
    "rapidocr.inference_engine.tensorrt",
    "rapidocr.inference_engine.mnn",
    "unittest",
    "pytest",
    "matplotlib",
    "scipy",
    "pandas",
    "IPython",
    "jupyter",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtCharts",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSensors",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSerialPort",
    "PySide6.QtWebSockets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
]

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    binaries=app_binaries,
    datas=app_datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# Prune large unused runtime DLLs forcefully collected by cv2 / PySide6 hooks:
# - opencv_videoio_ffmpeg*.dll (~39 MB): TDE only captures screenshots and runs 2D template/OCR matching.
# - opengl32sw.dll (~20 MB): Mesa software OpenGL fallback unused by pure 2D QtWidgets UI.
_PRUNED_BINARY_PREFIXES = (
    "opencv_videoio_ffmpeg",
    "opengl32sw.dll",
)
a.binaries = [
    entry
    for entry in a.binaries
    if not Path(entry[0]).name.lower().startswith(_PRUNED_BINARY_PREFIXES)
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TDE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "tft_assistant" / "assets" / "logo.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TDE",
)
