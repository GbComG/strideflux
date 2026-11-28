"""Native startup progress and lifecycle controls for Windows."""
import queue
from pathlib import Path
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, ttk

from app.desktop_brand import BRAND_EN, BRAND_NAME, BRAND_ZH


INK = "#090f1c"
TEXT = "#f2f6fb"
SUBTLE = "#adbdcf"
TRACK = "#213149"
ACCENT = "#46e1ef"


class DesktopWindow:
    def __init__(self, assets: Path, log_path: Path, start):
        self.events = queue.SimpleQueue()
        self.stopping = Event()
        self.start = start
        self.log_path = log_path
        self.root = tk.Tk(className="RunnerData")
        self.root.withdraw()
        self.root.title(BRAND_NAME)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.resizable(False, False)
        self.root.iconbitmap(default=str(assets / "RunnerData.ico"))
        self.root.configure(background=INK)
        self.scale = max(1, self.root.winfo_fpixels("1i") / 96)
        self.status = tk.StringVar(value=f"正在启动{BRAND_ZH}")
        self.progress = 5
        self.percent = tk.StringVar(value="5%")
        self.mode = "opening"
        self.result = 1
        self.finished = False
        self.cancel_garmin_prompt = None
        page = tk.Frame(self.root, background=INK)
        pad = self.pixels(24)
        page.pack(fill="both", expand=True, padx=pad, pady=pad)
        size = min((72, 96, 120, 144, 180, 216), key=lambda n: abs(n - self.pixels(72)))
        self.logo = tk.PhotoImage(file=assets / f"logo-{size}.png")
        tk.Label(page, image=self.logo, bg=INK, borderwidth=0).pack()
        tk.Label(page, text=BRAND_ZH, bg=INK, fg=TEXT,
                 font=("Microsoft YaHei UI", 20, "bold")).pack(pady=(self.pixels(9), 0))
        tk.Label(page, text=BRAND_EN, bg=INK, fg=SUBTLE,
                 font=("Segoe UI", 12)).pack()
        self.track = tk.Canvas(page, width=self.pixels(320), height=self.pixels(8),
                               background=TRACK, highlightthickness=0)
        self.track.pack(fill="x", pady=(self.pixels(18), self.pixels(8)))
        self.fill = self.track.create_rectangle(0, 0, self.pixels(16), self.pixels(8),
                                                fill=ACCENT, width=0)
        self.percent_label = tk.Label(page, textvariable=self.percent, bg=INK, fg=TEXT,
                                      font=("Segoe UI", 10, "bold"))
        self.percent_label.pack()
        self.status_label = tk.Label(page, textvariable=self.status, bg=INK, fg=SUBTLE,
                                     wraplength=self.pixels(320), font=("Segoe UI", 10),
                                     justify="center")
        self.status_label.pack(fill="x")
        self.details = tk.Label(page, text=str(self.log_path), bg=INK, fg=SUBTLE,
                                wraplength=self.pixels(320), font=("Segoe UI", 9),
                                justify="center")
        self.button = ttk.Button(page, text=f"退出{BRAND_ZH}", command=self.close)

    def pixels(self, amount):
        return round(self.scale * amount)

    def run(self):
        self.root.update_idletasks()
        width, height = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        x = max(0, (self.root.winfo_screenwidth() - width) // 2)
        y = max(0, (self.root.winfo_screenheight() - height) // 2)
        self.root.geometry(f"+{x}+{y}")
        self.root.deiconify()
        self.root.update_idletasks()
        self.worker = Thread(target=self.work, name="RunnerData service")
        self.worker.start()
        self.tick()
        self.root.mainloop()
        self.stopping.set()
        self.worker.join()
        return self.result

    def work(self):
        try:
            self.result = self.start(self.events.put, self.stopping)
        finally:
            self.events.put(("finished", ""))

    def close(self):
        if self.finished:
            self.root.destroy()
            return
        if self.cancel_garmin_prompt:
            self.cancel_garmin_prompt()
        self.stopping.set()
        self.status.set("正在关闭本地服务…")
        self.button.state(["disabled"])

    def set_progress(self, value, message):
        if value < self.progress:
            return
        self.progress = value
        self.percent.set(f"{value}%")
        self.status.set(message)
        self.track.coords(self.fill, 0, 0, self.pixels(320 * value / 100), self.pixels(8))

    def minimize(self):
        if self.mode != "running" or self.stopping.is_set():
            return
        self.track.pack_forget()
        self.percent_label.pack_forget()
        self.status.set("本地服务正在运行")
        self.button.pack(pady=(self.pixels(14), 0))
        self.root.iconify()

    def show_garmin_prompt(self, field, response, cancelled):
        labels = {"email": "请输入 Garmin Connect 邮箱。",
                  "password": "请输入 Garmin Connect 密码。",
                  "mfa": "请输入 Garmin Connect 发给你的验证码。"}
        self.root.deiconify()
        self.root.lift()
        dialog = tk.Toplevel(self.root)
        dialog.title("Garmin Connect 授权")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        page = ttk.Frame(dialog, padding=20)
        page.pack(fill="both", expand=True)
        ttk.Label(page, text=labels[field]).pack(anchor="w")
        entry = ttk.Entry(page, width=36, show="*" if field != "email" else "")
        entry.pack(fill="x", pady=(12, 12))
        buttons = ttk.Frame(page)
        buttons.pack(anchor="e")

        def finish(submit=False):
            if self.cancel_garmin_prompt is None:
                return
            self.cancel_garmin_prompt = None
            response.put(entry.get() if submit else None)
            entry.delete(0, "end")
            dialog.destroy()
            if self.mode == "running" and not self.stopping.is_set():
                self.minimize()

        def check_cancelled():
            if cancelled.is_set() or self.stopping.is_set():
                finish()
            else:
                dialog.after(100, check_cancelled)

        self.cancel_garmin_prompt = finish
        dialog.protocol("WM_DELETE_WINDOW", finish)
        dialog.bind("<Escape>", lambda _event: finish())
        dialog.bind("<Return>", lambda _event: finish(True))
        ttk.Button(buttons, text="取消", command=finish).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="继续", command=lambda: finish(True)).pack(side="left")
        dialog.grab_set()
        entry.focus_set()
        dialog.after(100, check_cancelled)

    def tick(self):
        while True:
            try:
                kind, message = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "finished":
                self.finished = True
                if self.mode != "error":
                    self.root.destroy()
                    return
            elif kind == "error":
                self.mode = "error"
                self.root.attributes("-alpha", 1)
                self.root.deiconify()
                self.status.set(message)
                self.details.pack(fill="x", pady=(self.pixels(8), 0))
                self.button.configure(text="关闭")
                self.button.state(["!disabled"])
                self.button.pack(pady=(self.pixels(14), 0))
                self.button.focus_set()
            elif kind == "running" and not self.stopping.is_set():
                self.mode = "running"
                self.root.after(100, self.minimize)
            elif kind == "stage" and not self.stopping.is_set():
                self.status.set(message)
            elif kind == "progress" and not self.stopping.is_set():
                self.set_progress(*message)
            elif kind == "garmin_prompt":
                field, response, cancelled = message
                if cancelled.is_set() or self.stopping.is_set():
                    response.put(None)
                    continue
                self.show_garmin_prompt(field, response, cancelled)
            elif kind == "garmin_result" and not self.stopping.is_set():
                success, hint = message
                if self.cancel_garmin_prompt:
                    self.cancel_garmin_prompt()
                self.root.deiconify()
                alert = messagebox.showinfo if success else messagebox.showerror
                alert(BRAND_NAME, "Garmin 授权已完成。可以在数据源页面启动 Garmin 服务。"
                      if success else f"{hint} 请查看日志。\n{self.log_path}", parent=self.root)
                if self.mode == "running":
                    self.minimize()
        self.root.after(50, self.tick)
