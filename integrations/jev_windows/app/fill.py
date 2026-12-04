# -*- coding: utf-8 -*-
"""把选中的候选填进聊天输入框：写剪贴板 → 点输入框 → Ctrl+V。绝不发回车、绝不点发送。"""
import ctypes
import ctypes.wintypes as w
import threading
import time

from app import profiles

# 填入后多久还原剪贴板。太短：聊天软件还没把 Ctrl+V 的内容读走；
# 太长：用户已经复制了别的东西，还原就会把他刚复制的内容顶掉。
RESTORE_DELAY = 1.2

u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
u32.GetForegroundWindow.restype = ctypes.c_void_p
u32.IsWindow.argtypes = [ctypes.c_void_p]
u32.IsWindowVisible.argtypes = [ctypes.c_void_p]
u32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
u32.SetFocus.argtypes = [ctypes.c_void_p]
u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
u32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.RECT)]
ctypes.windll.dwmapi.DwmGetWindowAttribute.argtypes = [
    ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]

# 64 位下 ctypes.windll 默认 restype 是 32 位 c_int，而 GlobalAlloc 返回 64 位 HGLOBAL——
# 不声明类型句柄会被截断成垃圾值，GlobalLock(垃圾) 返回 NULL，memmove(NULL,…) 就是
# "access violation writing 0x0"。所有带句柄/指针的函数必须显式声明。
k32.GlobalAlloc.restype = ctypes.c_void_p
k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalLock.argtypes = [ctypes.c_void_p]
k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
k32.GlobalFree.argtypes = [ctypes.c_void_p]
u32.SetClipboardData.restype = ctypes.c_void_p
u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]


def set_clipboard(text):
    """写剪贴板。剪贴板可能被别的程序占着（剪贴板管理器、截图工具），重试几次。"""
    data = text.encode("utf-16-le") + b"\0\0"
    for attempt in range(10):
        if not u32.OpenClipboard(None):
            time.sleep(0.05)
            continue
        try:
            u32.EmptyClipboard()
            h = k32.GlobalAlloc(0x2, len(data))  # GMEM_MOVEABLE
            if not h:
                raise RuntimeError("GlobalAlloc 失败")
            p = k32.GlobalLock(h)
            if not p:
                k32.GlobalFree(h)
                raise RuntimeError("GlobalLock 失败")
            ctypes.memmove(p, data, len(data))
            k32.GlobalUnlock(h)
            if not u32.SetClipboardData(13, h):  # CF_UNICODETEXT；成功后句柄归系统，不能 Free
                k32.GlobalFree(h)
                raise RuntimeError(f"SetClipboardData 失败 (attempt {attempt})")
            return
        finally:
            u32.CloseClipboard()
    raise RuntimeError("OpenClipboard 连续失败，剪贴板被其他程序占用")


def get_clipboard():
    """读剪贴板里的纯文本；没有文本（空/图片/文件）返回空串。"""
    for _ in range(10):
        if not u32.OpenClipboard(None):
            time.sleep(0.05)
            continue
        try:
            handle = u32.GetClipboardData(13)  # CF_UNICODETEXT
            if not handle:
                return ""
            pointer = k32.GlobalLock(handle)
            if not pointer:
                return ""
            try:
                return ctypes.wstring_at(pointer)
            finally:
                k32.GlobalUnlock(handle)
        finally:
            u32.CloseClipboard()
    return ""


def _should_restore(now, previous, own=""):
    """现在的剪贴板内容要不要还回 previous。纯判断，方便离线单测。

    own 非空时，只有剪贴板还停在我们写进去的那句才还原——用户中途自己
    复制了别的东西，就一个字都别碰。own 为空时退回旧判据（只比 previous）。
    """
    now = (now or "").strip()
    if own:
        return now == own.strip()
    return now != (previous or "").strip()


def restore_clipboard(previous, own="", *, delay=RESTORE_DELAY):
    """过一会儿把剪贴板还回去，但只在它还是我们写进去的那句时才还。

    任何一次填入都要先把候选塞进剪贴板，这一步会顶掉用户原有内容；
    不还回去，用户复制的东西就永远没了。用后台线程是为了不卡住界面。

    own 是我们刚写进去的那句。还原前先看一眼现在剪贴板里是什么：
    - 还是 own：用户没动过，还回原来那句；
    - 既不是 own 也不是 previous：用户在这 1.2 秒里自己复制了新东西，
      一个字都别碰——覆盖它比不还原更让人恼火；
    - 已经是 previous：本来就还着，不用再写。
    不传 own 时退回旧判据（只比 previous），留给将来别的调用方。
    """
    if not previous:
        return  # 原来就没有文本（空或图片），没有可还原的东西

    def _later():
        time.sleep(delay)
        try:
            if not _should_restore(get_clipboard(), previous, own):
                return  # 用户已经复制了别的内容，或本来就还着，别动
            set_clipboard(previous)
        except (RuntimeError, OSError):
            pass  # 还原失败不该干扰填入结果，用户顶多重新复制一次

    threading.Thread(target=_later, daemon=True).start()


def _ctrl(vk):
    u32.keybd_event(0x11, 0, 0, 0)  # Ctrl 按下
    u32.keybd_event(vk, 0, 0, 0)
    u32.keybd_event(vk, 0, 2, 0)
    u32.keybd_event(0x11, 0, 2, 0)  # Ctrl 抬起
    time.sleep(0.05)


def offset_from_point(hwnd, area, screen_x, screen_y):
    """把屏幕上的一个点换算成 (side, drop)：离消息区左缘和底边各多远。

    设置页校准就靠它：用户把鼠标放进输入框文字区，这里算出相对偏移存起来，
    以后窗口缩放、换 DPI、换皮肤，点击落点都跟着同一套相对关系走。
    换算不出来（点在窗口外/消息区外）返回 None，由调用方说清为什么没校准成。
    """
    r = w.RECT()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        u32.GetWindowRect(hwnd, ctypes.byref(r))
    frame_w = int(area[6]) if len(area) >= 8 else 0
    frame_h = int(area[7]) if len(area) >= 8 else 0
    px, py = screen_x - r.left, screen_y - r.top
    if frame_w > 0 and frame_h > 0:
        # 采集帧和窗口像素可能不是 1:1（Flutter 纹理缩放），先折回帧坐标再算偏移
        px = int(px * frame_w / max(1, r.right - r.left))
        py = int(py * frame_h / max(1, r.bottom - r.top))
    side, drop = px - int(area[0]), py - int(area[3])
    return profiles.clamp_offset((side, drop))


def fill(hwnd, area, text, app=profiles.WECHAT, replace=False, offset=None):
    """area = 消息区 (x0, y0, x1, y1)，可选第 7/8 位是原帧宽高；输入框点击点按应用偏移
    （见 profiles.fill_point，QQ/TT 要跳过图标行或只落单行输入区）。
    offset 是用户在设置页校准过的 (side, drop)；None 用标定默认值。
    WGC 拿到的纹理可能比窗口实际像素大（Flutter/TT 会缩放纹理），所以按原帧宽高折算到窗口矩形。

    返回 `{"state": "filled"/"unchanged"/"unknown", ...}`：粘贴之后会再拍一次输入框，
    确认像素真的变了（见 app/verify.py）。「没变化」不在这里报错，由调用方决定怎么说——
    有时候只是同一句已经在框里，不能替用户清空输入框。"""
    from app import verify
    from app.capture import unminimize

    name = profiles.app_name(app)
    if not u32.IsWindow(hwnd) or not u32.IsWindowVisible(hwnd):
        raise RuntimeError(f"{name}窗口已关闭或不可见")
    if unminimize(hwnd):
        time.sleep(0.15)  # 最小化时 DWM 给的是图标位置矩形：先还原，等布局铺好，再做坐标校验
    r = w.RECT()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:  # 扩展边界，跟 WGC 帧对齐
        u32.GetWindowRect(hwnd, ctypes.byref(r))
    px, py = profiles.fill_point(area, app, offset)
    frame_w = int(area[6]) if len(area) >= 8 else 0
    frame_h = int(area[7]) if len(area) >= 8 else 0
    if frame_w > 0 and frame_h > 0:
        px = int(px * (r.right - r.left) / frame_w)
        py = int(py * (r.bottom - r.top) / frame_h)
    cx, cy = r.left + px, r.top + py
    if not (r.left <= cx < r.right and r.top <= cy < r.bottom):
        raise RuntimeError(f"输入坐标不在{name}窗口内，已取消填入")

    # SetForegroundWindow 有前台窗口保护，普通后台进程会被拒；AttachThreadInput 绕过。
    # 从最小化还原后一次调用常不生效（实测），所以轮询；还不行就点一下窗口标题栏——
    # 鼠标点击是用户手势，系统必须放行激活（标题栏中段是拖动区，单击不触发按钮）。
    if u32.GetForegroundWindow() != hwnd:
        fg = u32.GetForegroundWindow()
        fg_tid = u32.GetWindowThreadProcessId(fg, None)
        our_tid = k32.GetCurrentThreadId()
        u32.AttachThreadInput(our_tid, fg_tid, True)
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
        u32.SetFocus(hwnd)
        u32.AttachThreadInput(our_tid, fg_tid, False)
        for _ in range(12):
            if u32.GetForegroundWindow() == hwnd:
                break
            time.sleep(0.1)
    if u32.GetForegroundWindow() != hwnd:
        old = w.POINT()
        u32.GetCursorPos(ctypes.byref(old))
        u32.SetCursorPos((r.left + r.right) // 2, r.top + 18)
        time.sleep(0.05)
        u32.mouse_event(0x2, 0, 0, 0, 0)
        u32.mouse_event(0x4, 0, 0, 0, 0)
        u32.SetCursorPos(old.x, old.y)
        for _ in range(6):
            if u32.GetForegroundWindow() == hwnd:
                break
            time.sleep(0.1)
    if u32.GetForegroundWindow() != hwnd:
        raise RuntimeError(f"{name}没有成为前台窗口，已取消填入")

    old = w.POINT()
    u32.GetCursorPos(ctypes.byref(old))
    u32.SetCursorPos(cx, cy)
    time.sleep(0.05)
    u32.mouse_event(0x2, 0, 0, 0, 0)  # 左键按下
    u32.mouse_event(0x4, 0, 0, 0, 0)  # 抬起
    time.sleep(0.05)
    u32.SetCursorPos(old.x, old.y)
    time.sleep(0.05)
    if u32.GetForegroundWindow() != hwnd:
        raise RuntimeError(f"填入前{name}失去焦点，已取消")
    # 拍「之前」放在点击之后、粘贴之前：点击本身会带来焦点框、占位提示消失、按钮按下这些
    # 画面变化，先拍就把它们算进基线，之后的变化才真的只可能是粘贴进来的文字。
    boxes = verify.plan((r.left, r.top, r.right, r.bottom), area, (cx, cy))
    shot = verify.union(boxes)  # 一次截外接框，窄带与大块各自切：四次截图会多花 130ms
    before = verify.sample(shot)
    previous = get_clipboard()  # 先记下用户原本复制的东西，粘贴完再还回去
    set_clipboard(text)
    if replace:
        # 用户明确选择“替换草稿”：全选后粘贴；默认不这么做，避免误删手打内容。
        _ctrl(0x41)  # Ctrl+A
    else:
        # 光标移到已有文本的绝对末尾：点击落在文字中间时 caret 会插在中间，
        # 连续多次填入就串行错乱；Ctrl+End 保证新内容永远追加在最后
        _ctrl(0x23)  # Ctrl+End
    _ctrl(0x56)  # Ctrl+V
    restore_clipboard(previous, text)  # 第二个参数：只有剪贴板还是这句时才还回去
    # 粘贴后等一小拍再核对：Flutter 输入框要一帧才重绘，立刻拍会拍到旧画面。
    time.sleep(0.15)
    after = verify.sample(shot)
    outcome = verify.judge([verify.crop(before, box, shot) for box in boxes],
                           [verify.crop(after, box, shot) for box in boxes])
    outcome["app"] = name
    return outcome
    # 到此为止。发不发、改不改，人来。
