# PyInstaller: one folder, Freefall.exe (windowed) with the brain, the UI and
# the Rust engine (freefall-windows.exe) next to it. Run from windows-app/.
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hidden = (
    collect_submodules("freefall")
    + collect_submodules("freefall_win")
    + collect_submodules("webview")
    + collect_submodules("pystray")
    + collect_submodules("keyring.backends")
    + collect_submodules("pyttsx3.drivers")
    + ["onnx_asr", "onnxruntime", "sounddevice"]
)
datas = (
    [("freefall_win/ui", "freefall_win/ui"), ("assets", "assets")]
    + collect_data_files("freefall")  # tested_models.json, update keys, prompts
    + collect_data_files("webview")
    + collect_data_files("onnx_asr")
)

a = Analysis(
    ["launcher.py"],
    pathex=[".", "../src"],
    binaries=[("../clients/target/release/freefall-windows.exe", ".")],
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter.test", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Freefall",
    icon="assets/icon.ico",
    console=False,
    version="version.txt",
)
coll = COLLECT(exe, a.binaries, a.datas, name="Freefall")
