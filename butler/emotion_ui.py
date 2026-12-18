"""情绪查看和即时设置，沿用能力与管理的控件风格。"""
import tkinter as tk
from tkinter import ttk
from datetime import datetime

from .emotion import EXPRESSION, SHANGHAI
from .preferences import update_settings


class EmotionUI:
    def __init__(self, helper, page):
        self.h, self.store = helper, helper.engine.emotion
        options = self.store.options()
        self.enabled = tk.BooleanVar(value=options['enabled'])
        self.expression = tk.StringVar(value=options['expression'])
        helper.label(page, '心情随相处和任务经历变化，重启后继续，并随时间自然恢复。\n情绪只影响表达，不影响工作、权限和准确性。手机与电脑使用同一份心情。').pack(fill='x', padx=10, pady=10)
        row = tk.Frame(page, bg='#12161c')
        row.pack(fill='x', padx=10)
        tk.Checkbutton(row, text='启用持续情绪', variable=self.enabled, bg='#12161c',
                       fg='#e6e9ee', selectcolor='#171d25', command=lambda: helper.report(self.save)).pack(side='left')
        combo = ttk.Combobox(row, textvariable=self.expression, values=EXPRESSION, state='readonly', width=14)
        combo.pack(side='left', padx=8)
        combo.bind('<<ComboboxSelected>>', lambda _: helper.report(self.save))
        helper.button(row, '刷新心情', lambda: helper.report(self.refresh)).pack(side='left', padx=5)
        helper.button(row, '恢复平静', lambda: helper.report(self.reset)).pack(side='left')
        self.detail = helper.editor(page, height=16)
        self.detail.pack(fill='both', expand=True, padx=10, pady=10)
        self.refresh()

    def save(self):
        try:
            update_settings({'emotion': dict(enabled=self.enabled.get(), expression=self.expression.get())}, self.h.preferences.path)
        finally:
            options = self.store.options()
            self.enabled.set(options['enabled'])
            self.expression.set(options['expression'])
        self.refresh()

    def reset(self):
        self.store.reset()
        self.refresh()

    def refresh(self):
        state = self.store.snapshot()
        lines = ['当前状态：' + ('启用' if state['enabled'] else '关闭（原有人设继续生效）'),
                 '表达：' + state['expression'], '', '当前感受（接近 0 表示平静；不是用户情绪评分）：']
        lines += ['%s：%+.1f' % pair for pair in state['values'].items()]
        lines += ['', '近期影响来源（恢复平静会保留这些历史记录）：']
        lines += ['%s  %s · %s' % (datetime.fromtimestamp(at, SHANGHAI).strftime('%m-%d %H:%M'), kind, source)
                  for kind, source, at in state['recent']]
        self.detail.configure(state='normal')
        self.detail.delete('1.0', 'end')
        self.detail.insert('1.0', '\n'.join(lines))
        self.detail.configure(state='disabled')
