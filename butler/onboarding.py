"""First-run model setup. Opening the window and saving a profile never send a request."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from .paths import ROOT
from .preferences import ModelPreferences, check_key, validate_endpoint

# Editable suggestions. Users can enter any model ID available to their account.
PRESETS = {
    "DeepSeek": ("openai", "https://api.deepseek.com/v1", ("deepseek-v4-flash", "deepseek-v4-pro")),
    "通义千问 · 百炼": ("openai", "https://dashscope.aliyuncs.com/compatible-mode/v1", ("qwen-plus", "qwen-flash")),
    "OpenAI": ("openai", "https://api.openai.com/v1", ("gpt-4.1-mini", "gpt-4.1")),
    "Anthropic · Claude": ("anthropic", "https://api.anthropic.com/v1", ("claude-sonnet-4-6",)),
    "Ollama · 本机": ("openai", "http://127.0.0.1:11434/v1", ("qwen3:8b", "gemma3:4b")),
    "自定义 · OpenAI 兼容": ("openai", "", ()),
    "自定义 · Anthropic 兼容": ("anthropic", "", ()),
}


def connection(provider, model, endpoint, key):
    if provider not in PRESETS:
        raise ValueError("请选择服务商")
    protocol, preset, _ = PRESETS[provider]
    url = validate_endpoint(endpoint)
    model = model.strip()
    if not model or any(not c.isprintable() or c.isspace() for c in model):
        raise ValueError("请填写服务商提供的模型 ID，不能含空白字符")
    if preset and url != preset:
        raise ValueError("其他服务地址请使用自定义连接")
    return {"name": provider + " · " + model, "model": model, "protocol": protocol,
            "base_url": url, "api_key": check_key(url, key.strip())}


def configured(preferences=None):
    prefs = preferences or ModelPreferences()
    try:
        profile = prefs.profiles().get(prefs.active())
        if not profile or profile.get("protocol") not in ("openai", "anthropic"):
            return False
        check_key(validate_endpoint(profile["base_url"]), profile["api_key"])
        return bool(profile["model"].strip() and profile["name"].strip()
                    and 4000 <= int(profile["context_char_budget"]) <= 4000000)
    except (KeyError, AttributeError, TypeError, ValueError):
        return False


def probe(cfg):
    """Return only fixed UI messages. Never surface provider bodies or headers."""
    from .model_client import stream_chat
    try:
        result = stream_chat(dict(cfg, max_tokens=64, request_timeout_sec=20),
                             [{"role": "user", "text": "只回复 OK"}], [], lambda *_: None)
        if result.get("text", "").strip():
            return True, "已收到模型回复，可以保存连接。"
    except Exception as exc:
        code = getattr(exc, "status", 0)
        if code in (401, 403):
            return False, "授权失败，请检查密钥、账户和模型权限。"
        if code == 429 or getattr(exc, "balance", False):
            return False, "当前服务限流或额度不足，请稍后再试。"
        if code == 404:
            return False, "找不到模型或接口，请核对模型 ID 和基础地址。"
    return False, "未收到有效回复，请核对网络、接口协议和模型 ID。"


class SetupWindow:
    def __init__(self, root, preferences, setup_only=False):
        self.root = root
        self.preferences = preferences
        self.saved = False
        self.generation = 0
        self.pending = queue.Queue()
        self.provider = tk.StringVar(root, next(iter(PRESETS)))
        self.endpoint = tk.StringVar(root)
        self.model = tk.StringVar(root)
        self.key = tk.StringVar(root)
        self.status = tk.StringVar(root)
        self.hint = tk.StringVar(root)
        root.withdraw()
        root.title("Coco  ·  模型连接")
        root.configure(bg="#f3f6fa")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda event: self.close())
        icon = tk.PhotoImage(master=root, data=(ROOT / "assets" / "coco-256.png").read_bytes())
        root.iconphoto(False, icon)
        face = "Microsoft YaHei UI"
        font = (face, 10)
        title = "#102c48"
        subtle = "#4e657c"
        accent = "#116761"
        root.option_add("*TCombobox*Listbox.font", font)
        hero = tk.Frame(root, bg=title, padx=26, pady=17)
        hero.pack(fill="x")
        self.logo = icon.subsample(5)
        tk.Label(hero, image=self.logo, bg=title).pack(side="left", padx=(0, 12))
        tk.Label(hero, text="连接新模型" if setup_only else "欢迎使用 Coco",
                 fg="white", bg=title, font=(face, 16, "bold")).pack(anchor="w")
        tk.Label(hero, text="选择一个对话模型，之后可在设置中添加或切换。",
                 fg="#c4dce9", bg=title, font=font).pack(anchor="w")
        card = tk.Frame(root, bg="white", padx=24, pady=16)
        card.pack(fill="both", expand=True, padx=18, pady=(16, 0))
        card.columnconfigure(1, weight=1)

        def row(i, name, widget):
            tk.Label(card, text=name, bg="white", fg=title, font=(face, 10, "bold"),
                     anchor="w").grid(row=i, column=0, sticky="w", padx=(0, 18), pady=8)
            widget.grid(row=i, column=1, sticky="ew", ipady=4)

        self.selector = ttk.Combobox(card, state="readonly", values=tuple(PRESETS),
                                     textvariable=self.provider, font=font, width=40)
        row(0, "服务商", self.selector)
        self.model_box = ttk.Combobox(card, textvariable=self.model, font=font)
        row(1, "模型 ID", self.model_box)
        self.address = ttk.Entry(card, textvariable=self.endpoint, font=font)
        row(2, "基础地址", self.address)
        self.secret = ttk.Entry(card, show="●", textvariable=self.key, font=font, exportselection=False)
        self.secret.bind("<<Copy>>", lambda event: "break")
        self.secret.bind("<<Cut>>", lambda event: "break")
        row(3, "API Key", self.secret)
        tk.Label(card, textvariable=self.hint, fg=accent, bg="white", font=(face, 9),
                 anchor="w").grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        foot = tk.Frame(root, bg="#f3f6fa", padx=24, pady=14)
        foot.pack(fill="x")
        tk.Label(foot, text="密钥以明文保存在本机 settings.json，请勿分享该文件。\n"
                 "测试会向所选地址发送一条短消息，可能计费。直接保存不会发起测试。",
                 fg=subtle, bg="#f3f6fa", justify="left", font=(face, 9)).pack(anchor="w")
        self.notice = tk.Label(foot, textvariable=self.status, fg="#a63a2e", bg="#f3f6fa",
                               anchor="w", font=font)
        self.notice.pack(fill="x", pady=(7, 10))

        def button(text, command, side, bg, fg):
            btn = tk.Button(foot, text=text, font=(face, 10, "bold"), command=command,
                            bg=bg, fg=fg, activebackground="#cee3ea", activeforeground=title,
                            relief="flat", borderwidth=0, padx=17, pady=8, cursor="hand2")
            btn.pack(side=side, padx=3)
            return btn

        self.test_button = button("测试连接", self.test, "left", "#e1ecf3", title)
        self.save_button = button("保存并启用" if setup_only else "保存并进入",
                                  self.save, "right", accent, "white")
        button("取消", self.close, "right", "#f3f6fa", subtle)
        self.provider.trace_add("write", self.choose)
        self.endpoint.trace_add("write", self.endpoint_changed)
        self.model.trace_add("write", self.changed)
        self.key.trace_add("write", self.changed)
        self.choose()
        self.selector.focus_set()
        root.update_idletasks()
        x = max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)
        y = max(0, (root.winfo_screenheight() - root.winfo_reqheight()) // 2 - 20)
        root.geometry(f"+{x}+{y}")
        root.resizable(False, False)
        root.deiconify()

    def changed(self, *_):
        self.generation += 1
        self.status.set("")

    def endpoint_changed(self, *_):
        self.key.set("")

    def choose(self, *_):
        protocol, endpoint, models = PRESETS[self.provider.get()]
        self.endpoint.set(endpoint)
        self.address.configure(state="readonly" if endpoint else "normal")
        self.model_box.configure(values=models)
        self.model.set(models[0] if models else "")
        if endpoint.startswith("http://"):
            self.hint.set("填入本机已经安装的模型名称。本机无鉴权时密钥可以留空。")
        elif not endpoint:
            self.hint.set("填写可信接口的基础地址，例如以 /v1 结尾。更改地址会清空密钥。")
        else:
            kind = "Messages" if protocol == "anthropic" else "Chat Completions"
            self.hint.set(kind + " 协议  ·  模型 ID 可直接编辑，请使用账户已开通的模型。")

    def form(self):
        self.notice.configure(fg="#a63a2e")
        try:
            return connection(self.provider.get(), self.model.get(), self.endpoint.get(), self.key.get())
        except ValueError as exc:
            self.status.set(str(exc))
            return None

    def test(self):
        cfg = self.form()
        if not cfg or self.test_button["state"] == "disabled":
            return
        generation = self.generation
        self.test_button.configure(state="disabled")
        self.notice.configure(fg="#4e657c")
        self.status.set("正在等待模型回复…")

        def worker():
            try:
                result = probe(cfg)
            except Exception:
                result = False, "无法启动测试，请检查依赖安装。"
            self.pending.put((generation, result))

        threading.Thread(target=worker, name="coco-setup-test", daemon=True).start()
        self.root.after(80, self.poll)

    def poll(self):
        try:
            generation, (ok, message) = self.pending.get_nowait()
        except queue.Empty:
            self.root.after(80, self.poll)
            return
        self.test_button.configure(state="normal")
        if self.generation == generation:
            self.notice.configure(fg="#116761" if ok else "#a63a2e")
            self.status.set(message)

    def save(self):
        cfg = self.form()
        if not cfg:
            return
        try:
            self.preferences.save(cfg, api_key=cfg["api_key"], activate=True)
        except (OSError, ValueError, TypeError, AttributeError):
            self.status.set("无法保存。请检查 settings.json 的格式和目录写入权限。")
            return
        self.saved = True
        self.close()

    def close(self):
        self.key.set("")
        self.root.destroy()


def ensure_setup(*, force=False, preferences=None):
    prefs = preferences or ModelPreferences()
    try:
        ready = configured(prefs)
        if ready and not force:
            return True
        if not isinstance(prefs.profiles(), dict):
            raise ValueError
    except (OSError, ValueError, AttributeError, TypeError):
        messagebox.showerror("Coco", "无法读取 settings.json。请先检查文件格式和权限，原文件已保留。")
        return False
    root = tk.Tk()
    panel = SetupWindow(root, prefs, setup_only=force)
    root.mainloop()
    return panel.saved
