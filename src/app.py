import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from requests import HTTPError

from src.area_dialog import AreaDialog
from src.catalog import ASFSession, Cancelled, check_cancel, load_provinces, search_area
from src.config import DEFAULTS, read_settings, write_settings
from src.downloads import (
    InsufficientSpace, SceneUnavailable, available, completed, estimate, fetch_dem, pending_jobs, size_text,
)
from src.mosaic import compose, existing_result, make_grid
from src.products import PRODUCTS
from src.vector import load_custom_area


RESOURCES = Path(__file__).resolve().parents[1]
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else RESOURCES
if APP_DIR.name.lower() == "dist" and (APP_DIR.parent / "index.py").is_file():
    APP_DIR = APP_DIR.parent
SETTINGS = APP_DIR / "src" / "config.ini"
BOUNDARY = RESOURCES / "data" / "provinces.gpkg"


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("地形 DEM 下载")
        self.root.geometry("1060x720")
        self.root.minsize(820, 565)
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.worker = None
        self.plans = []
        self.query_errors = {}
        self.plan_rows = {}
        self.results = {}
        self.plan_selection = ()
        self.provinces = []
        self.areas = []
        self.vector_source = None
        self.custom_mode = False
        self.closing = False
        self.boundary = tk.StringVar()
        self.output = tk.StringVar()
        self.username = tk.StringVar()
        self.password = tk.StringVar()
        self.remember_password = tk.BooleanVar()
        self.skip_existing = tk.BooleanVar(value=True)
        self.clip_mosaic = tk.BooleanVar(value=True)
        self.summary = tk.StringVar()
        self.status = tk.StringVar(value="选择产品和下载范围后查询覆盖")
        self.space = tk.StringVar(value="查询完成后显示磁盘空间预估")
        self.images = self.load_images()
        self.make_widgets()
        self.reload_settings()
        self.output.trace_add("write", lambda *_: self.refresh_space())
        self.skip_existing.trace_add("write", lambda *_: self.refresh_space())
        self.clip_mosaic.trace_add("write", lambda *_: self.output_mode_changed())
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(80, self.process_events)

    def load_images(self):
        names = {
            "logo": "logo.png", "terrain": "地形.png", "province": "省份.png",
            "search": "搜索.png", "download": "下载.png", "settings": "设置.png",
            "help": "帮助与说明.png", "detail": "详情.png",
        }
        images = {}
        for key, filename in names.items():
            image = tk.PhotoImage(file=RESOURCES / "src" / "img" / filename)
            images[key] = image.subsample(5 if key in {"logo", "terrain"} else 9)
        self.root.iconphoto(True, images["logo"])
        return images

    def make_widgets(self):
        body = ttk.Frame(self.root, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="地形 DEM 下载", image=self.images["terrain"], compound="left",
                  font=("Microsoft YaHei UI", 19, "bold")).pack(anchor="w")
        product_bar = ttk.Frame(body)
        product_bar.pack(fill="x", pady=(4, 0))
        ttk.Label(product_bar, text="地形产品").pack(side="left", padx=(0, 8))
        self.product_input = ttk.Combobox(product_bar, state="readonly", width=27,
                                         values=tuple(product.label for product in PRODUCTS))
        self.product_input.current(0)
        self.product_input.pack(side="left")
        self.product_input.bind("<<ComboboxSelected>>", self.product_changed)
        ttk.Button(product_bar, text="产品说明", image=self.images["help"], compound="left",
                   command=self.show_products).pack(side="left", padx=8)
        ttk.Label(body, textvariable=self.summary, wraplength=780).pack(anchor="w", pady=(4, 10))
        self.summary.set(f"{self.product.resolution} · {self.product.description}")

        options = ttk.LabelFrame(body, text="下载设置", padding=8)
        options.pack(fill="x")
        options.columnconfigure(1, weight=1)
        self.controls = []
        for row, name, variable, action in (
            (0, "输出目录", self.output, self.choose_output),
            (1, "省界文件（留空使用内置）", self.boundary, self.choose_boundary),
        ):
            ttk.Label(options, text=name).grid(row=row, column=0, sticky="w", padx=(0, 8))
            entry = ttk.Entry(options, textvariable=variable, state="readonly")
            entry.grid(row=row, column=1, columnspan=4, sticky="ew", pady=3)
            button = ttk.Button(options, text="浏览", command=action)
            button.grid(row=row, column=5, padx=(8, 0))
            self.controls.append(button)
        ttk.Label(options, text="Earthdata 用户名").grid(row=2, column=0, sticky="w")
        username = ttk.Entry(options, textvariable=self.username)
        username.grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Label(options, text="密码").grid(row=2, column=2, padx=(12, 8))
        password = ttk.Entry(options, textvariable=self.password, show="•")
        password.grid(row=2, column=3, sticky="ew")
        remember = ttk.Checkbutton(
            options, text="将密码写入 INI", variable=self.remember_password,
        )
        remember.grid(row=2, column=4, columnspan=2, padx=(8, 0))
        self.controls.extend([username, password, remember])
        settings_bar = ttk.Frame(options)
        settings_bar.grid(row=3, column=0, columnspan=6, sticky="w", pady=(6, 0))
        for text, action, icon in (
            ("保存设置", self.save_settings, "settings"),
            ("编辑 INI", self.edit_settings, None),
            ("重读配置", self.reload_settings, None),
            ("恢复默认", self.reset_settings, None),
        ):
            button = ttk.Button(settings_bar, text=text, command=action,
                                image=self.images[icon] if icon else "", compound="left")
            button.pack(side="left", padx=(0, 6))
            self.controls.append(button)

        skip = ttk.Checkbutton(options, text="跳过已存在 DEM", variable=self.skip_existing)
        skip.grid(row=4, column=0, sticky="w", pady=(5, 0))
        ttk.Label(options, text="勾选复用已有瓦片、可续跑进度及可用成果；取消勾选重新下载并覆盖。").grid(
            row=4, column=1, columnspan=5, sticky="w", pady=(5, 0),
        )
        self.controls.append(skip)
        mosaic = ttk.Checkbutton(options, text="按所选范围镶嵌裁剪", variable=self.clip_mosaic)
        mosaic.grid(row=5, column=0, sticky="w", pady=(5, 0))
        ttk.Label(options, text="勾选输出裁剪后的 DEM；取消勾选保留原始景幅或瓦片和优先顺序清单。").grid(
            row=5, column=1, columnspan=5, sticky="w", pady=(5, 0),
        )
        self.controls.append(mosaic)

        content = ttk.Frame(body)
        content.pack(fill="both", expand=True, pady=10)
        self.range_panel = ttk.LabelFrame(content, text="下载范围", padding=8)
        self.range_panel.pack(side="left", fill="y", padx=(0, 10))
        modes = ttk.Frame(self.range_panel)
        modes.pack(fill="x", pady=(0, 5))
        for label, action in (("省级区划", self.use_provinces), ("导入矢量", self.import_vector)):
            button = ttk.Button(modes, text=label, command=action)
            button.pack(side="left", padx=(0, 4))
            self.controls.append(button)
        selections = ttk.Frame(self.range_panel)
        selections.pack(fill="x", pady=(0, 5))
        for label, mode in (("川渝", "priority"), ("全选", "all"), ("清空", "none")):
            button = ttk.Button(
                selections, text=label, width=5, command=lambda mode=mode: self.select(mode),
                image=self.images["province"] if mode == "priority" else "", compound="left",
            )
            button.pack(side="left", padx=(0, 4))
            self.controls.append(button)
        self.listbox = tk.Listbox(self.range_panel, selectmode="multiple", exportselection=False, width=22)
        self.listbox.bind("<<ListboxSelect>>", lambda _: self.update_actions())
        self.scrollable(self.range_panel, self.listbox)
        self.controls.append(self.listbox)

        right = ttk.LabelFrame(content, text="覆盖与下载计划", padding=8)
        right.pack(side="left", fill="both", expand=True)
        self.table = ttk.Treeview(right, columns=("year", "count", "coverage", "transfer"), height=8)
        self.table.bind("<Double-1>", lambda _: self.show_detail())
        for key, title, width in (
            ("#0", "区域", 125), ("year", "采集年 / 版本", 95), ("count", "预计文件", 68),
            ("coverage", "覆盖预估", 92), ("transfer", "ZIP 预计流量", 110),
        ):
            self.table.heading(key, text=title)
            self.table.column(key, width=width, minwidth=48, anchor="w" if key == "#0" else "center")
        self.scrollable(right, self.table)
        ttk.Label(body, textvariable=self.space, wraplength=775).pack(anchor="w")
        self.progress = ttk.Progressbar(body)
        self.progress.pack(fill="x", pady=(8, 4))
        ttk.Label(body, textvariable=self.status, wraplength=775).pack(anchor="w")
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(8, 0))
        self.query_button = ttk.Button(buttons, text="查询覆盖", image=self.images["search"],
                                       compound="left", command=self.query)
        self.download_button = ttk.Button(buttons, text="下载并拼接", image=self.images["download"],
                                          compound="left", command=self.download)
        self.cancel_button = ttk.Button(buttons, text="取消任务", command=self.cancel)
        detail = ttk.Button(buttons, text="覆盖详情", image=self.images["detail"],
                            compound="left", command=self.show_detail)
        for button in (self.query_button, self.download_button, detail, self.cancel_button):
            button.pack(side="left", padx=(0, 8))

    @staticmethod
    def scrollable(parent, widget):
        bar = ttk.Scrollbar(parent, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)

    def load_boundary(self):
        try:
            provinces = load_provinces(self.boundary.get() or BOUNDARY)
        except Exception as error:
            messagebox.showerror("省界读取失败", str(error), parent=self.root)
            self.update_actions()
            return False
        self.provinces = provinces
        if not self.custom_mode:
            self.use_provinces()
        return True

    def show_areas(self, areas, selection):
        self.areas = areas
        saved_state = self.listbox.cget("state")
        self.listbox.configure(state="normal")
        self.listbox.delete(0, "end")
        for area in areas:
            self.listbox.insert("end", area.name)
        self.select(selection)
        self.listbox.configure(state=saved_state)
        self.clear_plan()
        self.update_actions()

    def use_provinces(self):
        self.custom_mode = False
        self.range_panel.configure(text="下载范围 · 省级区划")
        self.show_areas(self.provinces, "priority")

    def import_vector(self):
        AreaDialog(self.root, self.vector_source, self.confirm_vector)

    def confirm_vector(self, path, layers, name):
        def work():
            self.emit("status", "正在合并所选面图层…")
            area = load_custom_area(path, layers, name, self.stop)
            self.emit("custom_area", area, path, len(layers))

        self.start(work)

    def select(self, mode):
        self.listbox.selection_clear(0, "end")
        if mode == "priority" and self.custom_mode:
            self.use_provinces()
            return
        for index, area in enumerate(self.areas):
            if mode == "all" or (mode == "priority" and area.name in {"四川省", "重庆市"}):
                self.listbox.selection_set(index)
        self.update_actions()

    def choose_boundary(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("GeoPackage", "*.gpkg")])
        if path:
            prior = self.boundary.get()
            self.boundary.set(path)
            if not self.load_boundary():
                self.boundary.set(prior)

    def choose_output(self):
        path = filedialog.askdirectory(parent=self.root, initialdir=str(Path(self.output.get()).parent))
        if path:
            self.output.set(path)

    def save_settings(self):
        try:
            write_settings(SETTINGS, {
                "username": self.username.get(),
                "password": self.password.get() if self.remember_password.get() else "",
                "output_dir": self.output.get(),
                "boundary_file": self.boundary.get(),
                "skip_existing": "yes" if self.skip_existing.get() else "no",
                "product": self.product.code,
                "clip_mosaic": "yes" if self.clip_mosaic.get() else "no",
            })
        except Exception as error:
            messagebox.showerror("设置保存失败", str(error), parent=self.root)
        else:
            self.status.set(f"设置已保存到 {SETTINGS}")

    def apply_settings(self, settings):
        boundary = settings["boundary_file"]
        boundary = str(APP_DIR / boundary) if boundary else ""
        if boundary != self.boundary.get() or not self.provinces:
            prior = self.boundary.get()
            self.boundary.set(boundary)
            if not self.load_boundary():
                self.boundary.set(prior)
                if not self.provinces:
                    self.load_boundary()
        self.output.set(str(APP_DIR / (settings["output_dir"] or DEFAULTS["output_dir"])))
        self.username.set(settings["username"])
        self.password.set(settings["password"])
        self.remember_password.set(bool(settings["password"]))
        self.skip_existing.set(settings["skip_existing"].lower() not in {"no", "false", "0", "off"})
        self.clip_mosaic.set(settings["clip_mosaic"].lower() not in {"no", "false", "0", "off"})
        self.output_mode_changed()
        for index, product in enumerate(PRODUCTS):
            if product.code == settings["product"] and product != self.product:
                self.product_input.current(index)
                self.product_changed(None)
                break

    def reload_settings(self):
        try:
            if not SETTINGS.exists():
                write_settings(SETTINGS, DEFAULTS)
            settings = read_settings(SETTINGS)
        except Exception as error:
            messagebox.showerror("配置读取失败", str(error), parent=self.root)
            if not self.provinces:
                self.apply_settings(DEFAULTS)
        else:
            self.apply_settings(settings)
            self.status.set(f"已读取 {SETTINGS}")

    def edit_settings(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("编辑下载设置")
        dialog.transient(self.root)
        dialog.resizable(True, False)
        dialog.columnconfigure(1, weight=1)
        username = tk.StringVar(value=self.username.get())
        password = tk.StringVar(value=self.password.get())
        output = tk.StringVar(value=self.output.get())
        boundary = tk.StringVar(value=self.boundary.get())
        remember = tk.BooleanVar(value=self.remember_password.get())
        ttk.Label(dialog, text=str(SETTINGS), wraplength=540).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=12, pady=10,
        )
        for row, (label, value) in enumerate((
            ("Earthdata 用户名", username), ("密码", password),
            ("输出目录", output), ("省界文件", boundary),
        ), 1):
            ttk.Label(dialog, text=label).grid(row=row, column=0, sticky="w", padx=12, pady=4)
            entry = ttk.Entry(dialog, textvariable=value, width=44, show="•" if row == 2 else "")
            entry.grid(row=row, column=1, sticky="ew", padx=(0, 8), pady=4)
            if row == 1:
                entry.focus_set()

        def browse(value, picker, **options):
            path = picker(parent=dialog, **options)
            if path:
                value.set(path)

        ttk.Button(dialog, text="浏览", command=lambda: browse(output, filedialog.askdirectory)).grid(
            row=3, column=2, padx=(0, 12),
        )
        ttk.Button(dialog, text="浏览", command=lambda: browse(
            boundary, filedialog.askopenfilename, filetypes=[("GeoPackage", "*.gpkg")],
        )).grid(row=4, column=2, padx=(0, 12))
        ttk.Label(dialog, text="省界文件留空时使用内置省界").grid(
            row=5, column=1, sticky="w",
        )
        ttk.Checkbutton(dialog, text="将密码写入 INI", variable=remember).grid(
            row=6, column=1, sticky="w", pady=6,
        )

        def save():
            settings = {
                "username": username.get().strip(),
                "password": password.get() if remember.get() else "",
                "output_dir": output.get().strip() or DEFAULTS["output_dir"],
                "boundary_file": boundary.get().strip(),
                "skip_existing": "yes" if self.skip_existing.get() else "no",
                "product": self.product.code,
                "clip_mosaic": "yes" if self.clip_mosaic.get() else "no",
            }
            try:
                selected_boundary = settings["boundary_file"]
                if selected_boundary and str(APP_DIR / selected_boundary) != self.boundary.get():
                    load_provinces(APP_DIR / selected_boundary)
                write_settings(SETTINGS, settings)
            except Exception as error:
                messagebox.showerror("设置保存失败", str(error), parent=dialog)
                return
            self.apply_settings(settings)
            if not remember.get():
                self.password.set(password.get())
            self.status.set(f"设置已保存到 {SETTINGS}")
            dialog.destroy()

        actions = ttk.Frame(dialog)
        actions.grid(row=7, column=0, columnspan=3, sticky="e", padx=12, pady=12)
        ttk.Button(actions, text="取消", command=dialog.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(actions, text="保存", command=save).pack(side="right")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.grab_set()

    def reset_settings(self):
        if not messagebox.askyesno(
            "恢复默认设置", "将恢复默认账号、输出目录和省界。继续？", parent=self.root,
        ):
            return
        try:
            defaults = read_settings(SETTINGS, "defaults") if SETTINGS.exists() else DEFAULTS
            write_settings(SETTINGS, defaults)
        except Exception as error:
            messagebox.showerror("恢复默认失败", str(error), parent=self.root)
            return
        self.apply_settings(defaults)
        self.select("priority")
        self.status.set("已恢复默认设置")

    def close(self):
        if self.worker:
            self.closing = True
            self.cancel()
            return
        self.root.destroy()

    def clear_plan(self):
        self.plans.clear()
        self.query_errors.clear()
        self.plan_rows.clear()
        self.results.clear()
        self.plan_selection = ()
        self.table.delete(*self.table.get_children())
        self.refresh_space()

    @property
    def product(self):
        return PRODUCTS[self.product_input.current()]

    def product_changed(self, _):
        self.summary.set(f"{self.product.resolution} · {self.product.description}")
        self.clear_plan()
        self.status.set("产品已切换，请查询覆盖范围。")
        self.update_actions()

    def output_mode_changed(self):
        label = "下载并裁剪" if self.clip_mosaic.get() else "下载原始景幅"
        self.download_button.configure(text=label)
        self.refresh_space()

    def show_products(self):
        messagebox.showinfo("产品说明", "\n\n".join(
            f"{product.label} · {product.resolution}\n{product.description}" for product in PRODUCTS
        ), parent=self.root)

    def show_detail(self):
        selection = self.table.selection()
        if not selection:
            self.status.set("在结果表中选择一个区域查看详情。")
            return
        row = selection[0]
        if row in self.query_errors:
            province, detail = self.query_errors[row]
            messagebox.showwarning(f"{province}查询失败", detail, parent=self.root)
            return
        plan = self.plan_rows[row]
        actual = self.results.get(plan.name)
        message = (f"{plan.product.label} · {plan.period}\n"
                   f"景幅覆盖约 {plan.coverage:.2%}，首轮预计 {len(plan.scenes)} 个文件，"
                   f"共 {len(plan.candidates)} 个目录候选。")
        if actual:
            output, coverage = actual
            message += f"\n\n有效像元覆盖 {coverage:.4%}\n{output}"
        messagebox.showinfo(f"{plan.name}覆盖详情", message, parent=self.root)

    def update_actions(self):
        selection = self.listbox.curselection()
        usable = bool(selection) and self.plan_selection == selection and any(p.scenes for p in self.plans)
        self.query_button.configure(state="normal" if selection and not self.worker else "disabled")
        self.download_button.configure(state="normal" if usable and not self.worker else "disabled")
        self.cancel_button.configure(state="normal" if self.worker and not self.stop.is_set() else "disabled")

    def refresh_space(self):
        if not self.plans or not any(p.scenes for p in self.plans):
            self.space.set("查询完成后显示磁盘空间预估")
            return
        try:
            root = Path(self.output.get())
            skipped, plans = self.download_selection(root, self.skip_existing.get(), self.clip_mosaic.get())
            jobs = pending_jobs(plans, root, self.skip_existing.get())
            transfer, peak, unknown = estimate(jobs)
            storage = [make_grid(plan).storage for plan in plans]
            peak += sum(storage) if self.clip_mosaic.get() else max(storage, default=0)
            free = available(root)
            line = (f"预计 {len(jobs)} 个新文件 · ZIP 流量约 {size_text(transfer)} · "
                    f"需预留 {size_text(peak)} · 可用 {size_text(free)}。补洞可能需要额外下载。")
            if unknown:
                line += f" · {unknown} 景按 1 GiB/景估算"
            if skipped:
                line += f" · 已有 {len(skipped)} 个拼接成果将跳过"
            if peak > free:
                line = "空间不足，建议更换输出盘。 " + line
            self.space.set(line)
        except (OSError, ValueError) as error:
            self.space.set(f"无法检查输出目录：{error}")

    def emit(self, event, *values):
        self.events.put((event, values))

    def start(self, work):
        self.stop.clear()
        self.progress.configure(value=0)
        for control in self.controls:
            control.configure(state="disabled")
        self.product_input.configure(state="disabled")

        def run():
            try:
                work()
            except Cancelled:
                self.emit("status", "任务已取消。已保存的 DEM 可以继续使用。")
            except Exception as error:
                self.emit("error", str(error))
            finally:
                self.emit("done")

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()
        self.update_actions()

    def cancel(self):
        self.stop.set()
        self.status.set("正在取消，等待当前网络请求结束…")
        self.update_actions()

    def query(self):
        selection = self.listbox.curselection()
        areas = [self.areas[index] for index in selection]
        self.clear_plan()
        self.plan_selection = selection
        product = self.product

        def work():
            failures = 0
            with ASFSession() as session:
                for index, area in enumerate(areas, 1):
                    check_cancel(self.stop)
                    self.emit("status", f"查询 {area.name}（{index}/{len(areas)}）…")
                    try:
                        plan = search_area(area, self.stop, session, product)
                    except Cancelled:
                        raise
                    except Exception as error:
                        failures += 1
                        self.emit("query_error", area.name, str(error))
                    else:
                        self.emit("plan", plan)
                    self.emit("progress", 100 * index / len(areas))
            usable = len(areas) - failures
            detail = " 双击失败行查看原因。" if failures else ""
            self.emit("status", f"查询结束。成功 {usable} 个区域，失败 {failures} 个。{detail}")

        self.start(work)

    def download(self):
        root = Path(self.output.get())
        skip_existing = self.skip_existing.get()
        clip_mosaic = self.clip_mosaic.get()
        try:
            skipped, pending = self.download_selection(root, skip_existing, clip_mosaic)
            jobs = pending_jobs(pending, root, skip_existing)
            transfer, peak, _ = estimate(jobs)
            plans = [(plan, make_grid(plan)) for plan in pending]
            storage = [grid.storage for _, grid in plans]
            peak += sum(storage) if clip_mosaic else max(storage, default=0)
            free = available(root)
        except (OSError, ValueError) as error:
            messagebox.showerror("输出目录不可用", str(error), parent=self.root)
            return
        for plan, result in skipped:
            self.emit("result", plan.name, *result)
        if not plans:
            self.status.set(f"已跳过 {len(skipped)} 个现有拼接成果。")
            return
        if peak > free:
            messagebox.showwarning(
                "磁盘空间不足",
                f"需要预留约 {size_text(peak)}，当前可用 {size_text(free)}。请选择空间充足的输出目录。",
                parent=self.root,
            )
            return
        username, password = self.username.get().strip(), self.password.get()
        if jobs and (not username or not password):
            messagebox.showwarning("需要 Earthdata 账号", "请填写 Earthdata 用户名和密码。", parent=self.root)
            return
        if not messagebox.askokcancel(
            "下载并裁剪" if clip_mosaic else "下载原始景幅",
            f"预计下载 {len(jobs)} 个新文件，ZIP 流量约 {size_text(transfer)}。"
            f"\n补洞时可能追加下载。\n输出目录：{root}",
            parent=self.root,
        ):
            return

        def work():
            failed = []
            partial = []
            unavailable = []
            with ASFSession() as session:
                authenticated = False
                for index, (plan, grid) in enumerate(plans):
                    check_cancel(self.stop)

                    def progress(current, count, name):
                        self.emit("status", f"{plan.name} · 处理候选景 {current + 1}/{count} · {name}")
                        self.emit("progress", 100 * (index + current / count) / len(plans))

                    def get_scene(scene):
                        nonlocal authenticated
                        destination = scene.output(plan.directory(root))
                        if skip_existing and completed(destination):
                            return destination
                        if not authenticated:
                            if not username or not password:
                                raise ValueError("补洞需要下载额外瓦片，请填写 Earthdata 用户名和密码。")
                            self.emit("status", "正在登录 Earthdata…")
                            try:
                                session.login_for(plan.product, username, password)
                            except Exception:
                                raise ValueError("Earthdata 登录失败，请检查网络、账号和数据授权。") from None
                            authenticated = True
                        self.emit("status", f"{plan.name} · 下载 {scene.name}")
                        def retry(attempt, delay):
                            self.emit("status", f"{plan.name} · {scene.name} · {delay} 秒后第 {attempt}/3 次尝试")

                        try:
                            fetch_dem(scene, destination, session, self.stop, lambda *_: None, retry)
                        except SceneUnavailable as error:
                            unavailable.append(f"{plan.name} · {scene.name}：{error}")
                            raise
                        return destination

                    try:
                        output, coverage = compose(
                            plan, root, grid, get_scene, self.stop, progress,
                            clip_mosaic=clip_mosaic, resume=skip_existing,
                        )
                    except (Cancelled, InsufficientSpace):
                        raise
                    except HTTPError as error:
                        code = error.response.status_code
                        if code in (401, 403):
                            raise ValueError(f"数据服务拒绝下载（HTTP {code}），请在 Earthdata 中确认产品访问授权。") from None
                        failed.append(f"{plan.name}：HTTP {code}")
                    except Exception as error:
                        failed.append(f"{plan.name}：{error}")
                    else:
                        self.emit("result", plan.name, output, coverage)
                        if coverage < 1:
                            partial.append(f"{plan.name} {coverage:.4%}")
                    self.emit("progress", 100 * (index + 1) / len(plans))
            if failed or partial or unavailable:
                details = failed[:8] + [f"仍有 NoData：{item}" for item in partial[:8]]
                if unavailable:
                    details += [f"{len(unavailable)} 景网络下载失败；使用其他景继续拼接，请保留缓存后重试。"]
                    details += unavailable[:8]
                self.emit("warning", "拼接结果", "\n".join(details))
            output_label = "区域 DEM" if clip_mosaic else "区域景幅清单"
            self.emit("status", f"已输出 {len(plans) - len(failed)} 个{output_label} · "
                      f"{len(skipped)} 个跳过 · {len(partial)} 个存在空洞 · "
                      f"{len(unavailable)} 景下载失败 · {len(failed)} 个区域失败。")

        self.start(work)

    def download_selection(self, root, skip_existing, clip_mosaic):
        skipped, pending = [], []
        for plan in self.plans:
            if plan.scenes:
                result = existing_result(plan, root) if skip_existing and clip_mosaic else None
                if result:
                    skipped.append((plan, result))
                else:
                    pending.append(plan)
        return skipped, pending

    def process_events(self):
        while True:
            try:
                event, values = self.events.get_nowait()
            except queue.Empty:
                break
            if event == "done":
                self.worker = None
                if self.closing:
                    self.close()
                    return
                for control in self.controls:
                    control.configure(state="normal")
                self.product_input.configure(state="readonly")
                self.update_actions()
                self.refresh_space()
            elif event == "status":
                self.status.set(values[0])
            elif event == "progress":
                self.progress.configure(value=values[0])
            elif event == "custom_area":
                area, self.vector_source, count = values
                self.custom_mode = True
                self.range_panel.configure(text="下载范围 · 自定义区域")
                self.show_areas([area], "all")
                self.status.set(f"已合并 {count} 个面图层为「{area.name}」，可查询覆盖。")
            elif event == "plan":
                plan = values[0]
                self.plans.append(plan)
                transfer, _, missing = estimate([(scene, None) for scene in plan.scenes])
                row = self.table.insert("", "end", text=plan.name, values=(
                    plan.period, len(plan.scenes), f"{plan.coverage:.2%}",
                    size_text(transfer) + (" *" if missing else ""),
                ))
                self.plan_rows[row] = plan
            elif event == "result":
                province, output, coverage = values
                self.results[province] = output, coverage
                for row, plan in self.plan_rows.items():
                    if plan.name == province:
                        self.table.set(row, "coverage", f"实测 {coverage:.4%}")
                        break
            elif event == "query_error":
                province, detail = values
                row = self.table.insert("", "end", text=province, values=("查询失败", "—", "—", "—"))
                self.query_errors[row] = (province, detail)
            elif event == "warning" and not self.closing:
                messagebox.showwarning(*values, parent=self.root)
            elif event == "error":
                self.status.set("任务中止")
                if not self.closing:
                    messagebox.showerror("任务中止", values[0], parent=self.root)
        self.root.after(80, self.process_events)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
