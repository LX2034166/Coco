"""Strict local phrases only. No model call, no remote camera activation."""
import re


def parse(text):
    text=re.sub(r'[\s，。！？、,.!?]','',text or'').lower()
    for prefix in ('coco','可可','请帮我','帮我','请'):
        if text.startswith(prefix):text=text[len(prefix):]
    groups={
        'camera_start':('打开摄像头控制','开启摄像头控制','打开摄像头控制模式','开启摄像头控制模式','打开手势控制','开启手势控制','进入摄像头控制模式'),
        'camera_stop':('关闭摄像头控制','关闭摄像头控制模式','关闭手势控制','退出摄像头控制模式'),
        'fullscreen':('进入全屏','打开全屏模式','进入全屏模式','变成大可可'),
        'desktop':('退出全屏','退出全屏模式','返回桌宠','变回桌宠'),
        'camera_preview':('显示摄像头画面','隐藏摄像头画面'),
        'calibrate':('校准起跳','校准跳跃'),
    }
    for command,phrases in groups.items():
        if text in phrases:return command
    actions={'挥手':'wave','打个招呼':'wave','比心':'heart','跳高高':'jump','跳一下':'jump','转圈圈':'spin','比耶':'peace','走路':'walk','跑步':'run','睡觉':'sleep','醒来':'wake'}
    return 'action:'+actions[text]if text in actions else None
