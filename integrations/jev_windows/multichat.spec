# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包定义，CI（.github/workflows/platform-build.yml）和 build.bat 共用这一份。
onedir 不是 onefile：PySide6 + onnxruntime 打出来 ~150MB，onefile 每次启动都要解压一遍，慢且占临时盘。
只在 Windows 上跑，下面的 collect_all 也只认 Windows 上装好的那几个包。"""
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

NAME = "multichat-ai-windows"
ICON = str(Path(SPECPATH).resolve() / "assets" / "icon.ico")
_REPO = Path(SPECPATH).resolve().parents[1]
sys.path.insert(0, str(_REPO))  # collect_submodules 要能 import multichat_core

hiddenimports = [
    # spawn 出来的采集子进程按名字 import app.worker，再顺着它拉 capture/ocr；
    # 父进程这边 engine 也是运行时才走到，一并钉死，别指望静态分析都能扫出来
    "app.worker", "app.capture", "app.ocr", "app.fill", "app.overlay", "app.settings",
    "app.version", "app.debugwin", "app.review", "app.ui",  # lazy windows
    # 桌面体验这批模块全是运行时才 import 的（托盘/热键/单实例/落点/原子配置），
    # 静态分析一样扫不到；漏一个就是打包后点托盘图标直接 ModuleNotFoundError
    "app.icon", "app.single", "app.jobobj", "app.device", "app.hotkey", "app.configio", "app.drafts",
    # 上手自检 / 落盘日志 / 开机自启：overlay 顶层 import，静态分析扫得到，
    # 但这一份清单是「打包后必须还在」的白名单，缺哪个都是运行期 ModuleNotFoundError
    "app.diagnostics", "app.logbook", "app.startup",
    # 专注时段（main 顶层 import）与「改一下再填」弹窗（overlay 里延迟 import 避开循环依赖）：
    # 后者静态扫不到，打包后点铅笔就是 ModuleNotFoundError
    "app.focus", "app.replyedit",
    # 填入后核对（fill.py 里运行时 import）：漏了就是「点填入直接崩在 ModuleNotFoundError」，
    # 而这恰好是唯一会碰真实输入框的动作，不能留这种坑
    "app.verify",
    # 分析只有一条路径：windows_runtime → multichat_bridge → multichat_core。
    # model_list 是设置页「获取模型」用的，experience 是详情/解释/改写用的。
    "core.providers", "core.model_list", "core.experience", "core.transcript",
    "core.windows_runtime", "core.multichat_bridge",
]
hiddenimports += collect_submodules("multichat_core")
# assets/ 里是 exe 和窗口共用的图标；不随包发出去，打包版的任务栏就没有图标
# （托盘那个图标是 app/overlay.py 的 _tray_icon() 现画的，不读文件）
datas, binaries = [("LICENSE", "."), ("NOTICE", "."), ("assets", "assets"),
                   (str(_REPO / "SKILL.md"), "."),
                   (str(_REPO / "references"), "references")], []
for pkg in (
    "rapidocr_onnxruntime",  # .onnx 模型 + config.yaml 是包数据，不收就是启动即炸
    "onnxruntime",           # capi 下面那堆 DLL
    "windows_capture",       # Rust 编译的 .pyd
    # 模型调用走 multichat_core/llm.py 的标准库 urllib，没有 SDK 要收；
    # certifi 留着是因为 rapidocr 的依赖链里有人用它校验证书
    "certifi",
):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

excludes = [
    # 确认没人用：rapidocr 只 import 了 cv2 / PIL / yaml / pyclipper / shapely（PIL 千万别排，读图要它）
    "tkinter", "matplotlib", "scipy", "pandas",
] + ["PySide6." + m for m in (
    # 留着 QtCore / QtGui / QtWidgets / QtSvg / QtSvgWidgets / QtXml —— app/ui.py 的图标靠 QtSvg 现画
    "QtWebEngineCore", "QtWebEngineWidgets", "QtWebEngineQuick", "QtWebChannel",
    "QtMultimedia", "QtMultimediaWidgets", "QtCharts", "QtDataVisualization",
    "QtQuick", "QtQuick3D", "QtQuickControls2", "QtQuickWidgets", "QtQuickTest", "QtQml",
    "QtPdf", "QtPdfWidgets", "QtBluetooth", "QtNfc", "QtSensors", "QtSerialPort",
    "QtTest", "QtDesigner", "QtHelp", "QtRemoteObjects", "QtScxml", "QtStateMachine",
    "QtTextToSpeech", "QtPositioning", "QtLocation", "QtSql",
    "Qt3DCore", "Qt3DRender", "Qt3DInput", "Qt3DLogic", "Qt3DAnimation", "Qt3DExtras",
)]

a = Analysis(
    ["main.py"],
    pathex=[str(_REPO)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # runner 上本来就没 upx，而且压 Qt / onnxruntime 的 DLL 是出了名的能压坏
    console=False,  # 不要黑框；print 也就跟着没了，状态界面上都有，聊天内容本来就不许落日志
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=NAME,
)
