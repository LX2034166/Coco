"""保留原 Entry 调用接口的多行输入框。"""
import tkinter as tk


class Composer(tk.Text):
    def __init__(self, *args, **kwargs):
        kwargs.pop("insertbackground", None)
        kwargs.setdefault("padx", 0)
        kwargs.setdefault("pady", 0)
        super().__init__(*args, height=1, wrap="word", undo=True, insertbackground="#6cb6ff", **kwargs)
        self._resize_job = None
        self.bind("<Shift-Return>", self._newline)
        self.bind("<Control-a>", self._select_all)
        self.bind("<<Modified>>", self._modified, add="+")
        self.bind("<Configure>", self._schedule_resize, add="+")

    def _modified(self, _event=None):
        if self.edit_modified():
            self.edit_modified(False)
            self._schedule_resize()

    def _schedule_resize(self, _event=None):
        if self._resize_job is None:
            self._resize_job = self.after_idle(self._resize)

    def _resize(self):
        self._resize_job = None
        if self.winfo_width() > 20:
            count = self.count("1.0", "end-1c", "displaylines")
            rows = (count[0] if count else 0) + 1
        else:
            rows = self.get().count("\n") + 1
        rows = min(4, max(1, rows))
        if int(self.cget("height")) != rows:
            self.configure(height=rows)
        self.see("insert")

    def _select_all(self, _event):
        self.tag_add("sel", "1.0", "end-1c")
        return "break"

    @staticmethod
    def _at(index):
        if index == "end":
            return "end-1c"
        if isinstance(index, int) or str(index).isdigit():
            return "1.0+%dc" % int(index)
        return index

    def get(self, first=None, last=None):
        if first is None:
            return super().get("1.0", "end-1c")
        return super().get(self._at(first), self._at(last) if last is not None else None)

    def delete(self, first, last=None):
        result = super().delete(self._at(first), self._at(last) if last is not None else None)
        self._schedule_resize()
        return result

    def insert(self, index, text, *tags):
        result = super().insert(self._at(index), text, *tags)
        self._schedule_resize()
        return result

    def select_range(self, first, last):
        self.tag_add("sel", self._at(first), self._at(last))

    def _newline(self, _event):
        self.insert("insert", "\n")
        return "break"
