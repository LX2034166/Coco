"""设置页纵向导航，保留 Notebook 的常用查询和切换接口。"""
import tkinter as tk


class VerticalTabs(tk.Frame):
    def __init__(self, parent, *, bg="#171d25", width=16):
        super().__init__(parent, bg=bg)
        sidebar = tk.Frame(self, bg=bg)
        sidebar.pack(side="left", fill="y", padx=(0, 8))
        self.listbox = tk.Listbox(sidebar, width=width, bg="#12161c", fg="#e6e9ee",
                                  selectbackground="#294a67", selectforeground="#ffffff",
                                  activestyle="none", exportselection=False, relief="flat",
                                  highlightthickness=0)
        scrollbar = tk.Scrollbar(sidebar, command=self.listbox.yview, width=8)
        self.listbox.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="y", expand=True)
        self.body = tk.Frame(self, bg=bg)
        self.body.pack(side="left", fill="both", expand=True)
        self._pages, self._labels, self._current = [], [], None
        self.listbox.bind("<<ListboxSelect>>", self._choose)

    def add(self, page, *, text):
        if page.master is not self:
            raise ValueError("设置页面必须属于对应导航")
        self._pages.append(page)
        self._labels.append(text)
        self.listbox.insert("end", text)
        if self._current is None:
            self.select(page)

    def tabs(self):
        return tuple(str(page) for page in self._pages)

    def tab(self, page, option=None):
        index = self.tabs().index(str(page))
        data = {"text": self._labels[index]}
        return data if option is None else data[option]

    def select(self, page=None):
        if page is None:
            return str(self._current) if self._current is not None else ""
        index = page if isinstance(page, int) else self.tabs().index(str(page))
        target = self._pages[index]
        if target is self._current:
            return
        if self._current is not None:
            self._current.pack_forget()
        self._current = target
        target.pack(in_=self.body, fill="both", expand=True)
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.see(index)
        self.event_generate("<<NotebookTabChanged>>", when="tail")

    def _choose(self, _event):
        selected = self.listbox.curselection()
        if selected:
            self.select(selected[0])
