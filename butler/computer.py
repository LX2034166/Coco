"""Windows 视觉操作：真实用户请求、任务授权、坐标和输入边界。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

from PIL import ImageGrab

from .knowledge import safe_text
from .logsetup import redact
from .preferences import read_settings

SCREEN_INTENT = re.compile(r"(?:看|读|检查|分析|截|识别).{0,8}(?:屏幕|桌面|当前窗口)|(?:屏幕|桌面|窗口).{0,8}(?:截图|内容)|截图|截屏", re.I)
ACTION_INTENT = re.compile(r"操作(?:电脑|软件|浏览器|窗口)|(?:打开|启动|切换|点击|双击|右键|滚动|拖动|输入|填写|关闭).{0,20}(?:程序|软件|窗口|浏览器|记事本|计算器|微信|QQ|钉钉|飞书|设置|画图|Word|Excel|WPS|Chrome|Edge|OBS|按钮|页面|电脑|文件|文本)|帮我(?:点击|双击|右键|拖动|输入|填写)|用鼠标|用键盘", re.I)
RISK_LABEL = re.compile(r"发送|发布|提交|支付|购买|转账|保存|安装|卸载|确认|确定|send|post|publish|submit|pay|buy|delete|remove|overwrite|save|install|confirm|\bok\b", re.I)
TERMINAL = re.compile(r"powershell|cmd\.exe|命令提示符|终端|terminal|pwsh|wsl|git bash|ConsoleWindowClass|CASCADIA_HOSTING", re.I)
# format 只在命令位并带盘符时代表格式化；Format-Table / -Format 都是普通显示。
RISK_COMMAND = re.compile(r"\b(?:remove-item|rm|del|erase|rmdir|rd|format-volume|shutdown|restart-computer|stop-computer|set-content|clear-content|out-file|export-csv|move-item|copy-item|set-itemproperty|remove-itemproperty)\b|(?:^|[|;&\n])\s*format(?:\.com)?\s+[a-z]:|git\s+push|(?:winget|choco|pip|npm)\s+(?:install|uninstall)|-verb\s+runas|(?:invoke-restmethod|invoke-webrequest|curl).*(?:-method\s+(?:post|put|patch|delete)|-X\s+(?:POST|PUT|PATCH|DELETE))|>{1,2}", re.I)
IMPORTANT_LABEL = re.compile(r"发送|发布|提交|上传|分享|共享|支付|付款|购买|转账|删除|移除|清空|回收站|覆盖|替换|保存|安装|卸载|重启|关机|恢复出厂|管理员|提权|授权|允许|防火墙|注册表|执行策略|(?:send|post|publish|submit|upload|share|recycle|pay|buy|delete|remove|overwrite|replace|save|install|uninstall|restart|shutdown|grant|elevate|allow)\b", re.I)
SUBMIT_CONTEXT = re.compile(r"微信|QQ|钉钉|飞书|邮件|消息|聊天|发送|支付|付款|订单|wechat|outlook|teams|slack|discord|telegram|message|chat|mail|checkout", re.I)
COMMAND_CONTEXT = re.compile(r"(?:^|\s)(?:运行|run)(?:\s|$)", re.I)


def important_reason(action, args, element, title):
    """重要确认模式的确定性拦截；无标签、回车或拖动本身不代表高影响。"""
    element = element or {}
    label = str(element.get("name", ""))
    kind = element.get("type", "").split(".")[-1]
    context = title + " " + str(element.get("context", ""))
    key = str(args.get("key", "")).lower()
    text = str(args.get("text", ""))
    if action in ("move", "scroll"):
        return ""
    if args.get("risk_reason"):
        return "模型识别到重要影响：" + str(args["risk_reason"])[:500]
    if action == "click" and IMPORTANT_LABEL.search(label):
        return "将触发重要控件：" + label[:100]
    if action == "click" and kind in ("CheckBox", "RadioButton", "Slider", "ComboBox") and IMPORTANT_LABEL.search(context):
        return "将修改重要设置：" + context[:300]
    if action == "click" and re.search(r"确定|确认|允许|继续|是|\b(?:ok|yes|confirm|allow|continue)\b", label, re.I) and IMPORTANT_LABEL.search(context):
        return "将确认重要变更：" + context[:300]
    if action == "key":
        if key in ("ctrl+s", "ctrl+shift+s", "ctrl+enter", "shift+delete"):
            return "此快捷键可能保存覆盖、提交内容或永久删除"
        if key == "delete" and element.get("type", "").split(".")[-1] != "Edit":
            return "删除选中对象"
    submits = (action == "key" and key == "enter") or (action == "type" and any(c in text for c in "\r\n"))
    if submits and (TERMINAL.search(context) or COMMAND_CONTEXT.search(context)):
        return "将执行终端命令或运行框内容"
    submits = submits or action == "key" and key == "space" and kind in ("Button", "CheckBox", "RadioButton")
    if submits and (IMPORTANT_LABEL.search(label) or IMPORTANT_LABEL.search(context) or SUBMIT_CONTEXT.search(context)):
        return "此输入可能提交、外发或确认重要变更"
    return ""


class ComputerDenied(RuntimeError):
    pass


class WinBackend:
    def __init__(self):
        self.u32 = ctypes.windll.user32
        self.u32.GetForegroundWindow.restype = wintypes.HWND
        self.u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    def displays(self):
        rectangles = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        def visit(_monitor, _dc, rectangle, _data):
            r = rectangle.contents
            rectangles.append((r.left, r.top, r.right, r.bottom))
            return True
        if not self.u32.EnumDisplayMonitors(None, None, callback_type(visit), 0):
            raise ComputerDenied("无法枚举显示器")
        return sorted(rectangles)

    def foreground(self):
        hwnd = self.u32.GetForegroundWindow()
        title = ctypes.create_unicode_buffer(512)
        self.u32.GetWindowTextW(hwnd, title, 512)
        class_name = ctypes.create_unicode_buffer(256)
        self.u32.GetClassNameW(wintypes.HWND(hwnd), class_name, 256)
        return int(hwnd or 0), title.value + " " + class_name.value

    def focus(self, hwnd):
        if not self.u32.IsWindow(wintypes.HWND(hwnd)):
            raise ComputerDenied("目标窗口已关闭")
        target = wintypes.HWND(hwnd)
        self.u32.SetForegroundWindow(target)
        if self.foreground()[0] != hwnd:
            foreground = self.u32.GetForegroundWindow()
            thread = self.u32.GetWindowThreadProcessId(wintypes.HWND(foreground), None) if foreground else 0
            current = ctypes.windll.kernel32.GetCurrentThreadId()
            attached = bool(thread and thread != current and self.u32.AttachThreadInput(current, thread, True))
            try:
                self.u32.ShowWindow(target, 9)
                self.u32.BringWindowToTop(target)
                self.u32.SetForegroundWindow(target)
            finally:
                if attached:
                    self.u32.AttachThreadInput(current, thread, False)
        if self.foreground()[0] != hwnd:
            raise ComputerDenied("系统未允许切回目标窗口，请手动切回后再截图")

    def identity(self, hwnd):
        process_id = wintypes.DWORD()
        self.u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(process_id))
        return process_id.value

    def modifiers_down(self):
        return any(self.u32.GetAsyncKeyState(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C))

    def windows(self):
        from .desktop_tools import _visible_windows
        result = []
        displays = self.displays()
        for hwnd, title in _visible_windows()[:100]:
            rectangle = wintypes.RECT()
            if self.u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rectangle)):
                center = ((rectangle.left + rectangle.right) // 2, (rectangle.top + rectangle.bottom) // 2)
                display = next((i + 1 for i, r in enumerate(displays) if r[0] <= center[0] < r[2] and r[1] <= center[1] < r[3]), 0)
                result.append({"title": title, "display": display, "rectangle": [rectangle.left, rectangle.top, rectangle.right, rectangle.bottom]})
        return result

    def idle_seconds(self):
        class LastInput(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        info = LastInput()
        info.cbSize = ctypes.sizeof(info)
        if not self.u32.GetLastInputInfo(ctypes.byref(info)):
            return 0
        return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000

    def grab(self, rectangle):
        return ImageGrab.grab(bbox=tuple(rectangle), all_screens=True)

    def element(self, point=None):
        # 只读可访问性标签和密码标记，不读输入框的 Value 或剪贴板。
        choose = ("[System.Windows.Automation.AutomationElement]::FromPoint([System.Windows.Point]::new(%d,%d))" % point
                  if point else "[System.Windows.Automation.AutomationElement]::FocusedElement")
        script = ("[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); "
                  "Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes; "
                  "Add-Type -AssemblyName WindowsBase; $element=" + choose + "; "
                  "if($null -eq $element){exit 1}; $c=$element.Current; "
                  "$names=@(); $p=$element; for($i=0;$i -lt 4;$i++){"
                  "$p=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($p); "
                  "if($null -eq $p){break}; $names+=([string]$p.Current.Name).Substring(0,[Math]::Min(160,([string]$p.Current.Name).Length))}; "
                  "@{name=$c.Name;type=$c.ControlType.ProgrammaticName;password=$c.IsPassword;context=($names -join ' / ')}|ConvertTo-Json -Compress")
        try:
            result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                    capture_output=True, timeout=3, creationflags=subprocess.CREATE_NO_WINDOW)
            data = json.loads(result.stdout.decode("utf-8-sig", "replace"))
            return data if result.returncode == 0 and isinstance(data, dict) else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    def _send(self, events):
        from .win_input import _INPUT, u32
        array = (_INPUT * len(events))(*events)
        if u32.SendInput(len(events), array, ctypes.sizeof(_INPUT)) != len(events):
            raise ComputerDenied("系统未接受完整输入，已停止；若确认目标需管理员权限，可在电脑操作设置中申请管理员重启，否则请手动核对窗口和焦点")

    def key_event(self, vk, release=False, scan=0):
        from .win_input import _INPUT, _KEYBDINPUT
        event = _INPUT(type=1)
        event.ki = _KEYBDINPUT(vk, scan, (2 if release else 0) | (4 if scan else 0), 0, 0)
        return event

    def mouse_event(self, flag, data=0):
        from .win_input import _INPUT, _MOUSEINPUT
        event = _INPUT(type=0)
        event.mi = _MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flag, 0, 0)
        return event

    def click(self, point, button="left", clicks=1):
        self.u32.SetCursorPos(*point)
        down, up = {"left": (2, 4), "right": (8, 16), "middle": (32, 64)}[button]
        for _ in range(clicks):
            try:
                self._send([self.mouse_event(down), self.mouse_event(up)])
            finally:
                self._send([self.mouse_event(up)])

    def move(self, point):
        if not self.u32.SetCursorPos(*point):
            raise ComputerDenied("鼠标位置设置失败")

    def drag(self, start, end, abort):
        self.move(start)
        try:
            self._send([self.mouse_event(2)])
            for step in range(1, 16):
                if abort.wait(0.02):
                    raise ComputerDenied("拖动已停止，鼠标已松开")
                self.move(tuple(round(a + (b - a) * step / 15) for a, b in zip(start, end)))
        finally:
            self._send([self.mouse_event(4)])

    def scroll(self, point, amount):
        self.move(point)
        self._send([self.mouse_event(0x0800, -amount * 120)])

    def type_text(self, text, abort):
        expected = self.foreground()[0]
        for char in text:
            if abort.is_set():
                raise ComputerDenied("输入已停止，已输入的文字不会撤回")
            if self.foreground()[0] != expected:
                raise ComputerDenied("输入期间窗口发生变化，已停止；请核对已输入的文字")
            if char == "\n":
                self.key("enter")
                continue
            for offset in range(0, len(char.encode("utf-16-le")), 2):
                code = int.from_bytes(char.encode("utf-16-le")[offset:offset + 2], "little")
                self._send([self.key_event(0, scan=code), self.key_event(0, True, code)])

    def key(self, combo):
        keys = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D,
                "escape": 0x1B, "tab": 9, "backspace": 8, "delete": 0x2E,
                "left": 0x25, "right": 0x27, "up": 0x26, "down": 0x28, "home": 0x24, "end": 0x23, "space": 0x20}
        parts = combo.lower().split("+")
        if not 1 <= len(parts) <= 4:
            raise ValueError("一次只能发送一个按键或组合键")
        codes = []
        for part in parts:
            code = keys.get(part)
            if code is None:
                code = ord(part.upper()) if len(part) == 1 and part.isascii() and part.isalnum() else None
            if code is None and re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])", part):
                code = 0x6F + int(part[1:])
            if code is None:
                raise ValueError("不支持的按键名称")
            codes.append(code)
        try:
            self._send([self.key_event(v) for v in codes] + [self.key_event(v, True) for v in reversed(codes)])
        finally:
            self._send([self.key_event(v, True) for v in reversed(codes)])


class ComputerService:
    def __init__(self, vision, preferences, events, ask, backend=None, prepare=None):
        self.vision, self.preferences, self.events, self.ask = vision, preferences, events, ask
        self.backend = backend or WinBackend()
        self.prepare = prepare or (lambda: None)
        self.abort_event = threading.Event()
        self.active = False
        self.task_id = ""
        self.snapshots = {}
        self.request = ""
        self.authorized = False
        self.screen_allowed = False
        self.operation_allowed = False
        self.steps = 0
        self.excluded_windows = set()

    def begin(self, request, task_id, source="desktop", screen=False):
        self.abort_event.clear()
        self.task_id, self.request = task_id, request[:2000]
        self.authorized, self.active, self.steps = False, False, 0
        self.snapshots = {}
        trusted = source == "desktop"
        self.trusted = trusted
        self.operation_allowed = trusted and bool(ACTION_INTENT.search(request))
        self.screen_allowed = trusted and (screen or self.operation_allowed or bool(SCREEN_INTENT.search(request)))
        if re.search(r"(?:不要|别|禁止|不允许|不需要|不).{0,3}操作", request):
            self.operation_allowed = False
        if re.search(r"(?:不要|别|禁止|不允许).{0,3}(?:截图|截屏|看屏幕)", request):
            self.screen_allowed = False
            self.operation_allowed = False
        self.deadline = time.monotonic() + 600

    def stop(self):
        self.abort_event.set()
        self.active = False
        self.authorized = False
        self.events.put({"type": "computer_status", "active": False, "message": "电脑操作已停止"})

    def finish(self):
        self.active = False
        self.authorized = False
        self.screen_allowed = False
        self.operation_allowed = False
        self.events.put({"type": "computer_status", "active": False, "message": "本次电脑操作授权已结束"})

    def enabled(self):
        return read_settings(self.preferences.path).get("computer_enabled", False)

    def confirm(self, reason):
        answer = self.ask([{"id": "computer", "header": "电脑操作", "question": redact(reason),
                            "options": [{"label": "允许"}, {"label": "拒绝"}]}])
        return bool(answer and str(answer.get("computer", "")).strip() in ("允许", "1", "同意"))

    def check(self, interact=False):
        if self.abort_event.is_set() or time.monotonic() > getattr(self, "deadline", 0) or self.steps >= 60:
            raise ComputerDenied("电脑操作已停止或达到本任务上限（10 分钟／60 步）")
        if not self.enabled() or not self.screen_allowed:
            raise ComputerDenied("本轮没有看屏幕授权。请明确要求看屏幕或操作电脑；网页、附件和主动消息不能授权")
        if interact and not self.operation_allowed:
            raise ComputerDenied("本轮仅允许看屏幕，没有操作鼠标键盘的授权")

    def wait_idle(self):
        for _ in range(100):
            self.check(True)
            if self.backend.idle_seconds() >= 1.0:
                return
            if self.abort_event.wait(0.1):
                raise ComputerDenied("操作已停止")
        raise ComputerDenied("你仍在操作电脑，Coco 已让位；停手后重新截图再继续")

    def capture(self, display=1, region=None):
        self.check()
        self.prepare()
        if self.backend.foreground()[0] in self.excluded_windows:
            raise ComputerDenied("目标仍是 Coco 窗口，请先切到要查看的软件再重试")
        displays = self.backend.displays()
        if not 1 <= int(display) <= len(displays):
            raise ValueError("显示器编号不存在")
        rectangle = displays[int(display) - 1]
        if region is not None:
            x, y, width, height = map(int, region)
            if min(x, y) < 0 or min(width, height) <= 0 or x + width > rectangle[2] - rectangle[0] or y + height > rectangle[3] - rectangle[1]:
                raise ValueError("放大区域越出显示器")
            rectangle = (rectangle[0] + x, rectangle[1] + y, rectangle[0] + x + width, rectangle[1] + y + height)
        image = self.backend.grab(rectangle)
        image.thumbnail((1600, 1600) if region is None else (2048, 2048))
        asset = self.vision.save(image, "screen", self.task_id)
        snapshot = dict(asset, rectangle=rectangle, displays=displays, display=display, foreground=self.backend.foreground()[0], at=time.monotonic(), readonly=region is not None)
        snapshot["owner"] = self.backend.identity(snapshot["foreground"])
        self.snapshots = {asset["id"]: snapshot}  # 只接受最新截图的坐标。
        self.steps += 1
        self.events.put({"type": "computer_capture", "path": asset["path"]})
        return "截图 %s，%dx%d，显示器%d/%d；坐标以此图像像素为准。%s\n[[BUTLER_IMAGE:%s]]" % (
            asset["id"], asset["width"], asset["height"], display, len(displays),
            "仅供阅读，操作前请重截完整显示器。" if region else "原始显示器分辨率 %dx%d。" % (rectangle[2]-rectangle[0], rectangle[3]-rectangle[1]), asset["id"])

    def windows(self):
        self.check()
        self.steps += 1
        return redact(json.dumps(self.backend.windows(), ensure_ascii=False))

    def point(self, snapshot, x, y):
        x, y = int(x), int(y)
        if not (0 <= x < snapshot["width"] and 0 <= y < snapshot["height"]):
            raise ValueError("坐标越出最近截图")
        left, top, right, bottom = snapshot["rectangle"]
        return (left + round(x * (right - left) / snapshot["width"]), top + round(y * (bottom - top) / snapshot["height"]))

    def act(self, action, args):
        self.check(True)
        snapshot = self.snapshots.get(args.get("snapshot"))
        if snapshot is None or snapshot["readonly"] or time.monotonic() - snapshot["at"] > 120:
            raise ComputerDenied("截图已失效或只用于放大阅读，请先重新截屏")
        if snapshot["displays"] != self.backend.displays():
            raise ComputerDenied("显示器布局已变化，请重新截屏")
        if self.backend.identity(snapshot["foreground"]) != snapshot["owner"]:
            raise ComputerDenied("原窗口所属程序已变化，请重新截屏")
        mode = read_settings(self.preferences.path).get("computer_permission", "task")
        if mode != "important" and (not self.authorized or mode == "step"):
            if not self.confirm("允许 Coco 为本次任务操作电脑吗？\n用户要求：%s\n普通操作在本任务内连续执行，可用停止浮窗或已注册的全局停止键中断。删除、覆盖或对外发送会另行询问。" % self.request):
                raise ComputerDenied("用户未允许本次电脑操作")
            self.authorized = True
        self.wait_idle()
        self.prepare()
        self.backend.focus(snapshot["foreground"])
        point = self.point(snapshot, args.get("x", 0), args.get("y", 0)) if action in ("click", "move", "scroll", "drag") else None
        element = self.backend.element(point)
        title = self.backend.foreground()[1]
        if element and element.get("password"):
            raise ComputerDenied("密码输入区域请由用户手动处理")
        key = str(args.get("key", "")).lower()
        label = str((element or {}).get("name", ""))
        safe_control = (element or {}).get("type", "").split(".")[-1] in (
            "Button", "Edit", "Hyperlink", "MenuItem", "ComboBox", "ListItem", "TreeItem", "TabItem", "CheckBox", "RadioButton", "Slider")
        risky = (not safe_control or not label or TERMINAL.search(title) or RISK_LABEL.search(label)
                 or action == "drag" or (action == "type" and any(c in args.get("text", "") for c in "\r\n"))
                 or action == "key" and (key in ("enter", "delete") or key.startswith("f")
                    or ("+" in key and key not in ("ctrl+a", "ctrl+c", "ctrl+f", "alt+d", "shift+tab"))))
        reason = important_reason(action, args, element, title)
        if not reason and mode != "important" and risky:
            reason = "此步骤可能提交、覆盖、删除、发送内容或进入终端"
        destination = target = None
        if action == "drag" and mode == "important":
            destination = self.point(snapshot, args["to_x"], args["to_y"])
            target = self.backend.element(destination) or {}
            if target.get("password"):
                raise ComputerDenied("密码输入区域请由用户手动处理")
            target_context = str(target.get("name", "")) + " " + str(target.get("context", ""))
            if IMPORTANT_LABEL.search(target_context) or SUBMIT_CONTEXT.search(title + " " + target_context):
                reason = "拖动目标可能删除、覆盖、上传或外发内容：" + target_context[:300]
        if reason and action != "move":
            if not self.confirm("此步骤需要单独确认：%s\n本次请求：%s\n窗口：%s\n操作：%s\n控件：%s\n内容：%s" % (reason, self.request[:500], title[:200], action, label[:100] or "无法可靠识别", str(args.get("text") or key or point)[:1000])):
                raise ComputerDenied("用户拒绝此步骤，未执行")
        self.wait_idle()
        self.prepare()
        self.backend.focus(snapshot["foreground"])
        self.check(True)
        if self.backend.foreground()[0] != snapshot["foreground"]:
            raise ComputerDenied("前台窗口已变化，请切回目标窗口并重新截图")
        self.wait_idle()
        if self.backend.foreground()[0] != snapshot["foreground"]:
            raise ComputerDenied("等待期间窗口已变化，请重新截图")
        if self.backend.modifiers_down():
            raise ComputerDenied("请松开 Ctrl、Alt、Shift、Win 等按键，再继续")
        if self.backend.identity(snapshot["foreground"]) != snapshot["owner"] or self.backend.element(point) != element:
            raise ComputerDenied("目标程序或控件已经变化，请重新截图核对")
        if destination is not None and (self.backend.element(destination) or {}) != target:
            raise ComputerDenied("拖动目标已经变化，请重新截图核对")
        self.active = True
        self.events.put({"type": "computer_status", "active": True, "message": "Coco 正在操作 · " + action})
        if action == "click":
            button, clicks = args.get("button", "left"), int(args.get("clicks", 1))
            if button not in ("left", "right", "middle") or not 1 <= clicks <= 3:
                raise ValueError("无效鼠标按钮或点击次数")
            self.backend.click(point, button, clicks)
        elif action == "move":
            self.backend.move(point)
        elif action == "drag":
            self.backend.drag(point, self.point(snapshot, args["to_x"], args["to_y"]), self.abort_event)
        elif action == "scroll":
            amount = int(args.get("amount", 1))
            if not -20 <= amount <= 20:
                raise ValueError("单次最多滚动 20 格")
            self.backend.scroll(point, amount)
        elif action == "type":
            text = safe_text(str(args.get("text", "")))
            if len(text) > 2000:
                raise ValueError("单次输入最多 2000 字")
            self.backend.type_text(text, self.abort_event)
        elif action == "key":
            self.backend.key(key)
        else:
            raise ValueError("不支持的操作")
        self.steps += 1
        self.snapshots = {}
        if self.abort_event.wait(0.2):
            raise ComputerDenied("此步骤已执行，随后被中断；请手动核对结果")
        return "步骤已执行，附带实际结果截图。必须核对图像，输入和点击不等于任务成功。\n" + self.capture(snapshot["display"])

    def legacy(self, name, args):
        target = str(args.get("target", ""))
        stem = Path(target).stem.lower()
        if (not self.operation_allowed and self.trusted and name == "open_app" and len(stem) >= 2
                and stem in self.request.lower() and re.search("打开|启动", self.request)):
            self.operation_allowed = self.screen_allowed = True
        self.check(True)
        mode = read_settings(self.preferences.path).get("computer_permission", "task")
        if mode != "important" and (not self.authorized or mode == "step"):
            if not self.confirm("允许 Coco 为本次任务打开程序、切换窗口并按需截图核对吗？\n用户要求：" + self.request):
                raise ComputerDenied("用户未允许本次电脑操作")
            self.authorized = True
        launch_risk = (args.get("args") or TERMINAL.search(target) or Path(target).suffix.lower() in (".bat", ".cmd", ".ps1", ".vbs"))
        if mode == "important":
            launch_risk = (Path(target).suffix.lower() in (".bat", ".cmd", ".ps1", ".vbs")
                           or TERMINAL.search(target) and args.get("args")
                           or IMPORTANT_LABEL.search(target) or re.search(r"setup|installer", stem, re.I)
                           or RISK_COMMAND.search(str(args.get("args", ""))))
        if name == "open_app" and launch_risk:
            if not self.confirm("启动程序带有参数或脚本，需要单独确认：\n" + redact(target + " " + str(args.get("args", "")))):
                raise ComputerDenied("用户未允许启动此程序")
        self.wait_idle()
        self.prepare()
        self.check(True)
        self.steps += 1
        self.snapshots = {}
