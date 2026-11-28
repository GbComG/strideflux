"""Native startup progress and lifecycle controls for Windows."""
import queue
from pathlib import Path
from threading import Event, Thread
import tkinter as tk
from tkinter import ttk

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
        self.garmin_dialog = None
        self.garmin_cancelled = None
        self.garmin_field = None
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
        if self.garmin_cancelled is not cancelled:
            self.close_garmin_prompt()
            dialog = tk.Toplevel(self.root)
            dialog.title("Garmin Connect 授权")
            dialog.resizable(False, False)
            page = ttk.Frame(dialog, padding=20)
            page.pack(fill="both", expand=True)
            self.garmin_label = ttk.Label(page)
            self.garmin_label.pack(anchor="w")
            self.garmin_entry = ttk.Entry(page, width=38)
            self.garmin_entry.pack(fill="x", pady=(12, 12))
            buttons = ttk.Frame(page)
            buttons.pack(anchor="e")
            self.garmin_dialog = dialog
            self.garmin_cancelled = cancelled
            self.cancel_garmin_prompt = self.close_garmin_prompt
            dialog.protocol("WM_DELETE_WINDOW", self.close_garmin_prompt)
            dialog.bind("<Escape>", lambda _event: self.close_garmin_prompt())
            dialog.bind("<Return>", lambda _event: self.submit_garmin_field())
            ttk.Button(buttons, text="取消", command=self.close_garmin_prompt).pack(side="left", padx=(0, 6))
            self.garmin_continue = ttk.Button(buttons, text="继续", command=self.submit_garmin_field)
            self.garmin_continue.pack(side="left")
            dialog.lift()
        self.garmin_field = response
        self.garmin_label.configure(text=labels[field])
        self.garmin_entry.configure(state="normal", show="*" if field != "email" else "")
        self.garmin_continue.state(["!disabled"])
        self.garmin_entry.focus_set()

    def submit_garmin_field(self):
        if self.garmin_field is None or not self.garmin_entry.get():
            return
        response = self.garmin_field
        self.garmin_field = None
        response.put_nowait(self.garmin_entry.get())
        self.garmin_entry.delete(0, "end")
        self.garmin_entry.configure(state="disabled")
        self.garmin_continue.state(["disabled"])
        self.garmin_label.configure(text="正在等待 Garmin 响应…")

    def close_garmin_prompt(self):
        if self.garmin_dialog is None:
            return
        self.garmin_cancelled.set()
        if self.garmin_field is not None:
            self.garmin_field.put_nowait(None)
            self.garmin_field = None
        self.garmin_dialog.destroy()
        self.garmin_dialog = None
        self.garmin_cancelled = None
        self.cancel_garmin_prompt = None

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
            elif kind == "garmin_closed" and self.garmin_cancelled is message:
                self.close_garmin_prompt()
        self.root.after(50, self.tick)
