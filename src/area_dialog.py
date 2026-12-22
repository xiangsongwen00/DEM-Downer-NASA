import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from src.vector import polygon_layers


class AreaDialog:
    def __init__(self, parent, initial, accept):
        self.accept = accept
        self.layers = ()
        self.path = None
        self.finished = queue.Queue()
        self.window = tk.Toplevel(parent)
        self.window.title("导入自定义下载区域")
        self.window.transient(parent)
        self.window.minsize(560, 360)
        body = ttk.Frame(self.window, padding=14)
        body.pack(fill="both", expand=True)
        sources = ttk.Frame(body)
        sources.pack(fill="x")
        self.choose_file = ttk.Button(sources, text="选择矢量文件", command=self.browse_file)
        self.choose_gdb = ttk.Button(sources, text="选择 .gdb 文件夹", command=self.browse_gdb)
        self.choose_file.pack(side="left", padx=(0, 8))
        self.choose_gdb.pack(side="left")
        self.source = tk.StringVar(value="支持 KML、SHP、GeoJSON、GeoPackage 和 FileGDB")
        ttk.Label(body, textvariable=self.source, wraplength=525).pack(anchor="w", pady=(8, 5))
        ttk.Label(body, text="点击选择面图层，可多选。所选图层合并为一个下载范围。").pack(anchor="w")
        table = ttk.Frame(body)
        table.pack(fill="both", expand=True, pady=5)
        self.listbox = tk.Listbox(table, selectmode="multiple", exportselection=False, height=8)
        self.listbox.bind("<<ListboxSelect>>", lambda _: self.update_actions())
        bar = ttk.Scrollbar(table, orient="vertical", command=self.listbox.yview)
        bar.pack(side="right", fill="y")
        self.listbox.configure(yscrollcommand=bar.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        form = ttk.Frame(body)
        form.pack(fill="x")
        ttk.Label(form, text="区域名称").pack(side="left", padx=(0, 8))
        self.name = tk.StringVar()
        ttk.Entry(form, textvariable=self.name).pack(side="left", fill="x", expand=True)
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(10, 0))
        ttk.Button(actions, text="取消", command=self.window.destroy).pack(side="right", padx=(8, 0))
        self.confirm = ttk.Button(actions, text="确认范围", command=self.confirm_area, state="disabled")
        self.confirm.pack(side="right")
        self.window.bind("<Escape>", lambda _: self.window.destroy())
        self.window.grab_set()
        if initial:
            self.read_layers(initial)

    def browse_file(self):
        source = filedialog.askopenfilename(
            parent=self.window,
            filetypes=[("矢量文件", ("*.kml", "*.shp", "*.geojson", "*.json", "*.gpkg"))],
        )
        if source:
            self.read_layers(Path(source))

    def browse_gdb(self):
        source = filedialog.askdirectory(parent=self.window, mustexist=True, title="选择 .gdb 文件夹")
        if source:
            self.read_layers(Path(source))

    def read_layers(self, path):
        self.layers = ()
        self.listbox.delete(0, "end")
        self.source.set(f"正在读取图层：{path}")
        self.choose_file.state(["disabled"])
        self.choose_gdb.state(["disabled"])
        self.update_actions()

        def work():
            try:
                result = polygon_layers(path)
            except Exception as error:
                self.finished.put((path, (), str(error)))
            else:
                self.finished.put((path, result, ""))

        threading.Thread(target=work, daemon=True).start()
        self.window.after(80, self.receive_layers)

    def receive_layers(self):
        try:
            path, layers, error = self.finished.get_nowait()
        except queue.Empty:
            self.window.after(80, self.receive_layers)
            return
        self.choose_file.state(["!disabled"])
        self.choose_gdb.state(["!disabled"])
        if error or not layers:
            self.source.set(str(path))
            messagebox.showwarning("无法选择面图层", error or "文件中没有可用面图层。", parent=self.window)
            return
        self.path = path
        self.layers = layers
        self.source.set(str(path))
        self.name.set(path.stem)
        for name in layers:
            self.listbox.insert("end", name)
        if len(layers) == 1:
            self.listbox.selection_set(0)
        self.update_actions()

    def update_actions(self):
        self.confirm.configure(state="normal" if self.layers and self.listbox.curselection() else "disabled")

    def confirm_area(self):
        chosen = [self.layers[i] for i in self.listbox.curselection()]
        if chosen:
            name, path = self.name.get(), self.path
            self.window.destroy()
            self.accept(path, chosen, name)
