"""语音服务配置面板；不发起网络连接或启动模型。"""
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .realtime_voice_settings import public, save

BG, FG, PANEL, DIM = "#12161c", "#e6e9ee", "#171d25", "#8b98a9"
CHOICES = {
    "backend": {"本地": "local", "云端": "cloud"},
    "local_model": {"Qwen3-TTS 0.6B": "qwen3-tts-0.6b", "GPT-SoVITS": "gpt-sovits"},
    "cloud_provider": {"阿里云百炼": "bailian"},
    "review": {"沿用当前自检": "follow", "快速模式（跳过自检）": "fast"},
    "audio_mode": {"耳机（直接打断）": "headphones", "外放（WebRTC 回声消除）": "speakers"},
}


class RealtimeVoiceUI:
    def __init__(self, helper, parent):
        self.h, self.path = helper, helper.engine.preferences.path
        saved = public(self.path)
        def label(key):
            return next((title for title, value in CHOICES.get(key, {}).items() if value == saved[key]), str(saved[key]))
        self.fields = {key: tk.StringVar(value=label(key)) for key in (
            "backend", "local_model", "local_voice", "cloud_provider", "cloud_model", "cloud_asr_model", "cloud_url", "voice", "review", "silence_seconds", "audio_mode", "gpt_voice")}
        self.secret = tk.StringVar()
        self.status = tk.StringVar(value="在对话界面点击“开始通话”。云端需要百炼 API Key，本地模型尚待完成稳定性验证。")
        helper.label(parent, "语音输入 → Coco 的人设、记忆、工具和自检 → 语音输出。\n云端会将录入音频和需朗读的文字发送给百炼，按服务用量计费。\n快速模式跳过回复自检；外放启用回声消除，误打断时可改用耳机。").pack(fill="x", padx=10, pady=6)
        form = tk.Frame(parent, bg=BG)
        form.pack(fill="both", expand=True, padx=10)
        rows = (
            ("语音方式", "backend", tuple(CHOICES["backend"])),
            ("本地模型", "local_model", tuple(CHOICES["local_model"])),
            ("Qwen 音色", "local_voice", ("Vivian",)),
            ("GPT 音色配置", "gpt_voice", None),
            ("音频设备方式", "audio_mode", tuple(CHOICES["audio_mode"])),
            ("云端适配器", "cloud_provider", tuple(CHOICES["cloud_provider"])),
            ("云端 TTS 模型", "cloud_model", ("qwen3-tts-flash-realtime", "qwen3-tts-flash-realtime-2025-11-27")),
            ("云端 ASR 模型", "cloud_asr_model", ("qwen3-asr-flash-realtime", "qwen3-asr-flash-realtime-2026-02-10")),
            ("WSS 地址", "cloud_url", None),
            ("云端音色 ID", "voice", None),
            ("语音自检", "review", tuple(CHOICES["review"])),
            ("静音等待秒数", "silence_seconds", None),
        )
        for row, (label, key, choices) in enumerate(rows):
            tk.Label(form, text=label, bg=BG, fg=FG, anchor="w", width=13).grid(row=row, column=0, sticky="w", pady=3)
            if choices:
                field = ttk.Combobox(form, textvariable=self.fields[key], values=choices,
                                     state="normal" if key in ("cloud_model", "cloud_asr_model") else "readonly")
            else:
                field = helper.entry(form, self.fields[key])
            field.grid(row=row, column=1, sticky="ew", pady=3)
        row = len(rows)
        tk.Label(form, text="API Key", bg=BG, fg=FG, anchor="w", width=13).grid(row=row, column=0, sticky="w", pady=3)
        helper.entry(form, self.secret, show="•").grid(row=row, column=1, sticky="ew", pady=3)
        form.grid_columnconfigure(1, weight=1)
        hint = "已保存凭据；留空保持不变。WSS 留空使用北京节点。" if saved["has_api_key"] else "尚未保存凭据；WSS 留空使用北京节点，Key 需对应地域。"
        tk.Label(form, text=hint, bg=BG, fg=DIM, anchor="w").grid(row=row+1, column=1, sticky="w")
        actions = tk.Frame(parent, bg=BG)
        actions.pack(fill="x", padx=10, pady=6)
        helper.button(actions, "保存语音配置", self.save).pack(side="left")
        helper.button(actions, "检查本地模型", self.check_local).pack(side="left", padx=6)
        helper.button(actions, "设置 GPT 参考声音", self.choose_gpt_voice).pack(side="left", padx=6)
        tk.Label(parent, textvariable=self.status, bg=BG, fg=DIM, anchor="w", wraplength=550, justify="left").pack(fill="x", padx=10, pady=4)
        self.baseline = self.values()

    def values(self):
        return tuple(self.fields[key].get() for key in self.fields)

    def dirty(self):
        return self.values() != self.baseline or bool(self.secret.get())

    def save(self):
        values = {key: var.get().strip() for key, var in self.fields.items()}
        try:
            for key, mapping in CHOICES.items():
                values[key] = mapping.get(values[key], "")
            values["silence_seconds"] = float(values["silence_seconds"])
            save(self.path, values, api_key=self.secret.get() or None)
        except (ValueError, OSError):
            messagebox.showerror("未保存", "语音配置无效或无法保存，请检查地址、模型和静音等待时间。", parent=self.h.o.root)
            return
        self.secret.set("")
        self.baseline = self.values()
        self.status.set("已保存；下次开始通话时应用。云端连接成功后才会开启麦克风。")

    def check_local(self):
        if self.fields["local_model"].get() != "Qwen3-TTS 0.6B":
            from .paths import ROOT
            from .gpt_sovits_backend import GPTSoVITSBackend
            try:
                GPTSoVITSBackend(ROOT, self.fields["gpt_voice"].get()).check_available()
                self.status.set("GPT-SoVITS 资产齐全，开始通话时验证实际加载。")
            except (ValueError, RuntimeError):
                self.status.set("GPT-SoVITS 还缺音色配置或模型，请先完成本地准备。")
            return
        from .paths import ROOT
        from .realtime_voice_assets import qwen_status
        state = qwen_status(ROOT / "audio", ROOT / "audio" / "qwen-runtime-src")
        if not state["source_model"]:
            self.status.set("Qwen Base 权重未下载完成，暂时不能开始通话。")
        elif not state["ready"]:
            self.status.set("Qwen 原始权重已下载；仍缺转换资产或运行库，暂时不能开始通话。")
        else:
            self.status.set("检测到 Qwen 转换资产和参考音色；开始通话时验证实际加载。")

    def choose_gpt_voice(self):
        path = filedialog.askopenfilename(parent=self.h.o.root, title="选择 3～10 秒的参考声音", filetypes=[("PCM WAV", "*.wav")])
        if not path:
            return
        text = simpledialog.askstring("参考文字", "请输入这段音频实际说出的文字：", parent=self.h.o.root)
        if text is None:
            return
        from .paths import ROOT
        from .gpt_sovits_backend import create_profile
        try:
            name = create_profile(ROOT, path, text)
        except (ValueError, OSError):
            messagebox.showerror("未添加音色", "需要 3～10 秒的 PCM WAV 音频，以及对应的参考文字。", parent=self.h.o.root)
            return
        self.fields["gpt_voice"].set(name)
        self.status.set("已添加参考声音；点击“保存语音配置”后，在本地模型中选择 GPT-SoVITS。")
