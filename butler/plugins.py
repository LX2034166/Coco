"""本地插件注册与指令分发；明确的录屏指令不交给语言模型执行。"""
from __future__ import annotations

import re

from .screen_recording import ScreenRecorder

PLUGIN_INFO = {
    "screen_recording": ("全屏录制", "录制全部显示器，保存 MP4；当前只录画面，不包含声音。"),
    "coco_desk": ("Coco 的书桌", "本地音乐、她的选曲草稿和双方留歌；不自动播放，不产生后台模型费用。"),
}
START_RECORDING = {"开始录屏", "开始屏幕录制", "开始录制屏幕", "帮我开始录屏", "请开始录屏"}
STOP_RECORDING = {"结束录屏", "停止录屏", "结束屏幕录制", "停止屏幕录制", "帮我结束录屏", "请停止录屏"}


class PluginManager:
    def __init__(self, events, settings=None, recorder=None, desk=None):
        config = settings if isinstance(settings, dict) else {}
        self.enabled = {name: config.get(name, True) is not False for name in PLUGIN_INFO}
        self.recorder = recorder or ScreenRecorder(events)
        self.events = events
        from .desk import DeskStore
        self.desk = desk if isinstance(desk, DeskStore) else None
        if self.desk is not None:
            self.desk.enabled = self.enabled["coco_desk"]

    def set_enabled(self, name, enabled):
        if name not in PLUGIN_INFO:
            raise ValueError("未知插件")
        self.enabled[name] = bool(enabled)
        if name == "screen_recording" and not enabled:
            self.recorder.request_stop()
        if name == "coco_desk" and self.desk is not None:
            self.desk.enabled = bool(enabled)
            self.events.put({"type": "desk_enabled", "enabled": bool(enabled)})

    def handle_text(self, text):
        command = re.sub(r"[\s，。！？、,.!?]+", "", text)
        if command.lower() in {"打开书桌", "打开你的书桌", "打开coco的书桌", "coco的书桌", "打开小电台"}:
            if not self.enabled["coco_desk"]:
                return "Coco 的书桌未启用，请在设置 → 插件中开启。"
            if self.desk is None:
                return "Coco 的书桌暂时不可用，请重启后再试；已有记录保留。"
            self.events.put({"type": "desk_open"})
            return "正在打开 Coco 的书桌。"
        if command in STOP_RECORDING or (command == "结束" and self.recorder.active):
            if self.recorder.request_stop():
                return "正在结束录屏并保存视频，请稍候。"
            return "当前没有正在进行的录屏。"
        if command not in START_RECORDING:
            return None
        if not self.enabled["screen_recording"]:
            return "全屏录制插件已关闭，请在右上角「设置 → 插件」中开启。"
        if self.recorder.active:
            return "已有录屏正在进行或保存中；输入「结束录屏」即可停止。"
        self.recorder.start()
        return "正在启动全屏录制，准备好后会显示录屏状态。输入「结束录屏」或「结束」停止。"

    def close(self):
        return self.recorder.close()
