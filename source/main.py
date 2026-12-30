"""Nebula Compress — Windows desktop video compressor."""
import io
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

from PIL import Image, ImageTk
from engine import (Cancelled, FPS_LIMITS, Job, LEVELS, MediaError, VIDEO_EXTS,
                    encode, probe_video, thumbnail)
from view import ASSETS, BG, H, W, Renderer, State, mascot, tr

APP_NAME = "Nebula Compress"
APP_VERSION = "1.1.0"


def dpi_aware():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except (OSError, AttributeError):
            pass


def drop_path(tcl, data):
    try:
        paths = tcl.splitlist(data) if isinstance(data, str) else tuple(data)
    except (tk.TclError, TypeError):
        paths = (data,)
    files = [Path(p) for p in paths if isinstance(p, str) and Path(p).is_file()]
    return next((p for p in files if p.suffix.lower() in VIDEO_EXTS), files[0] if files else None)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()
        self.title(APP_NAME)
        self.configure(background=BG)
        self.model = State()
        self.layout = Renderer()
        self.events = queue.Queue()
        self.job = None
        self.closing = False
        self.redraw = None
        self.pressed = ""
        self._icon = ImageTk.PhotoImage(mascot(128), master=self)
        self.iconphoto(True, self._icon)
        if os.name == "nt":
            try:
                self.iconbitmap(default=str(ASSETS / "icon.ico"))
            except tk.TclError:
                pass
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        scale = max(.65, min(max(1, self.winfo_fpixels("1i")/96), (sw-32)/W, (sh-108)/H))
        w, h = round(W*scale), round(H*scale)
        self.geometry(f"{w}x{h}+{max(0,(sw-w)//2)}+{max(0,(sh-h-50)//2)}")
        self.minsize(min(700,w), min(520,h))
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, background=BG,
                                takefocus=1)
        self.canvas.pack(fill="both", expand=True)
        self.canvas_item = self.canvas.create_image(0,0,anchor="nw")
        self._enable_drop()
        self.canvas.bind("<Configure>", self.refresh)
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.canvas.bind("<Motion>", self.motion)
        self.canvas.bind("<B1-Motion>", self.motion)
        self.canvas.bind("<Leave>", self.leave)
        self.bind("<KeyPress>", self.key)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.deiconify()
        self.canvas.focus_set()
        self.after_idle(self._titlebar)
        self.refresh()
        self.after(60,self.poll)

    def _titlebar(self):
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            hwnd = user32.GetParent(wintypes.HWND(self.winfo_id()))
            dark = ctypes.c_int(1)
            for key in (20, 19):
                result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    wintypes.HWND(hwnd), key, ctypes.byref(dark), ctypes.sizeof(dark))
                if not result:
                    break
        except (OSError, AttributeError):
            pass

    def _enable_drop(self):
        try:
            import tkinterdnd2 as dnd
            from tkinterdnd2.TkinterDnD import _require
            self.TkdndVersion = _require(self)
            self.canvas.drop_target_register(dnd.DND_FILES)
            self.canvas.dnd_bind("<<DropEnter>>", self.drag_enter)
            self.canvas.dnd_bind("<<DropPosition>>", self.drag_enter)
            self.canvas.dnd_bind("<<DropLeave>>", self.drag_leave)
            self.canvas.dnd_bind("<<Drop>>", self.drop)
            self.model.dnd = True
        except (ImportError, OSError, RuntimeError, tk.TclError, AttributeError):
            # The file chooser remains fully functional without the optional extension.
            self.model.dnd = False

    def t(self, key):
        return tr(self.model.lang, key)

    def drag_enter(self, event):
        if self.model.busy:
            return "refuse_drop"
        if not self.model.dropping:
            self.model.dropping = True
            self.refresh()
        return "copy"

    def drag_leave(self, event):
        self.model.dropping = False
        self.refresh()
        return "copy"

    def drop(self, event):
        self.drag_leave(event)
        if self.model.busy:
            return "refuse_drop"
        path = drop_path(self.tk, event.data)
        if path:
            self.load(path)
            return "copy"
        return "refuse_drop"

    def refresh(self, event=None):
        if self.redraw is None:
            self.redraw = self.after_idle(self.paint)

    def paint(self):
        self.redraw = None
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width < 100 or height < 100:
            return
        frame = self.layout.render(self.model, width, height)
        self._photo = ImageTk.PhotoImage(frame, master=self)
        self.canvas.itemconfigure(self.canvas_item, image=self._photo)

    def press(self, event):
        self.canvas.focus_set()
        self.model.focus = ""
        self.pressed = self.layout.hit(event.x,event.y)
        if self.pressed == "slider":
            self.slide(event.x)
        self.refresh()

    def release(self, event):
        hit, self.pressed = self.pressed, ""
        if hit == "slider":
            self.slide(event.x)
        elif hit and hit == self.layout.hit(event.x,event.y):
            self.activate(hit)

    def motion(self, event):
        if self.pressed == "slider":
            self.slide(event.x)
            return
        hit = self.layout.hit(event.x,event.y)
        if hit != self.model.hover:
            self.model.hover = hit
            self.canvas.configure(cursor="hand2" if hit else "")
            self.refresh()

    def leave(self, event):
        self.model.hover = ""
        self.refresh()

    def slide(self, x):
        coord = self.layout.point(x,0)[0]
        self.set_strength(round((coord-61)/448*100))

    def set_strength(self, n):
        if self.model.busy:
            return
        self.model.strength = max(0,min(100,n))
        self.reset_result()

    def key(self, event):
        key = event.keysym
        state = self.model
        if key in ("Tab","ISO_Left_Tab"):
            actions = list(self.layout.hot)
            step = -1 if key=="ISO_Left_Tab" or event.state & 1 else 1
            if actions:
                idx = actions.index(state.focus) if state.focus in actions else (-1 if step>0 else 0)
                state.focus = actions[(idx+step)%len(actions)]
                self.refresh()
        elif key in ("space","Return","KP_Enter"):
            if state.focus in self.layout.hot:
                self.activate(state.focus)
            elif not state.busy:
                self.activate("start" if state.info else "browse")
        elif key=="Escape":
            self.cancel()
        elif event.state & 4 and (key.lower() in ("o","cyrillic_shcha") or event.keycode==79):
            self.activate("browse")
        elif key in ("Left","Right","Home","End","Up","Down") and not state.busy:
            state.focus = "slider"
            n = state.strength + (5 if event.state & 1 else 1) * (1 if key in ("Right","Up") else -1)
            self.set_strength(0 if key=="Home" else 100 if key=="End" else n)
        else:
            return None
        return "break"

    def reset_result(self):
        self.model.phase = "idle"
        self.model.result = None
        self.model.actual_size = 0
        self.model.notice = ""
        self.refresh()

    def activate(self, key):
        state = self.model
        if key=="lang":
            state.lang = "en" if state.lang=="ru" else "ru"
            self.refresh()
        elif key=="cancel":
            self.cancel()
        elif state.busy or self.closing:
            return
        elif key=="browse":
            exts = " ".join("*"+ext for ext in VIDEO_EXTS)
            path = filedialog.askopenfilename(parent=self, title=self.t("open"),
                        filetypes=[(self.t("files"),exts), (self.t("all"),"*.*")])
            if path:
                self.load(path)
        elif key=="destination":
            start = state.folder
            folder = filedialog.askdirectory(parent=self, title=self.t("pick_folder"),
                            initialdir=str(start) if start and start.exists() else str(Path.home()))
            if folder:
                dest = Path(folder)
                state.directory = None if state.info and dest == state.info.path.parent else dest
                self.reset_result()
        elif key.startswith("level"):
            self.set_strength(LEVELS[int(key[-1])])
        elif key.startswith("speed"):
            state.speed = int(key[-1])
            self.reset_result()
        elif key.startswith("fps"):
            state.fps_limit = FPS_LIMITS[int(key[-1])]
            self.reset_result()
        elif key=="start" and state.info:
            self.start()
        elif key=="show" and state.result:
            try:
                if os.name == "nt":
                    os.startfile(str(state.result.parent))
                else:
                    subprocess.Popen(["open" if sys.platform=="darwin" else "xdg-open",
                                      str(state.result.parent)])
            except OSError as exc:
                self.error("bad_dir",str(exc))

    def load(self, path):
        if self.model.busy or self.closing:
            return
        self.reset_result()
        self.model.info = self.model.preview = None
        def read(job):
            info = probe_video(path,job)
            preview = thumbnail(info,job)
            job.check()
            return info,preview
        self.run("reading", read)

    def start(self):
        state = self.model
        if state.busy or not state.info:
            return
        info, settings, folder = state.info, state.settings(), state.folder
        self.reset_result()
        state.elapsed, state.multiplier = 0.0,0.0
        def compress(job):
            def progress(seconds, speed):
                self.events.put(("progress", (seconds,speed)))
            out = encode(info,settings,folder,job,progress)
            return out,out.stat().st_size
        self.run("working", compress)

    def run(self, phase, task):
        self.model.phase = phase
        self.model.focus = self.model.hover = self.pressed = ""
        self.canvas.configure(cursor="")
        self.job = job = Job()
        self.refresh()
        def worker():
            try:
                value = task(job)
            except Cancelled:
                self.events.put(("cancelled", None))
            except MediaError as e:
                self.events.put(("error", (e.key,str(e))))
            except OSError as e:
                self.events.put(("error", ("io_error",str(e))))
            except Exception as e:
                self.events.put(("error", ("bad_file" if phase=="reading" else "encode_error",str(e))))
            else:
                self.events.put((phase, value))
        threading.Thread(target=worker, daemon=False).start()

    def poll(self):
        state = self.model
        while True:
            try:
                key,value = self.events.get_nowait()
            except queue.Empty:
                break
            if key == "progress":
                state.elapsed, state.multiplier = value
                self.refresh()
                continue
            self.job = None
            if self.closing:
                self.destroy()
                return
            state.phase = "idle"
            state.focus = state.hover = ""
            self.canvas.configure(cursor="")
            if key == "reading":
                state.info, data = value
                if data:
                    try:
                        with Image.open(io.BytesIO(data)) as frame:
                            state.preview = frame.convert("RGB")
                    except (OSError,ValueError):
                        state.preview = None
            elif key == "working":
                state.result, state.actual_size = value
                state.phase = "done"
            elif key == "cancelled":
                state.notice = "cancelled"
            elif key == "error":
                self.refresh()
                self.error(*value)
            self.refresh()
        self.after(75,self.poll)

    def error(self, key, details):
        msg = self.t(key)
        if details:
            msg += "\n\n"+details[-900:]
        messagebox.showerror(self.t("error"), msg, parent=self)

    def cancel(self):
        if self.job is not None and not self.job.stopped.is_set():
            if self.model.phase == "working":
                self.model.phase = "stopping"
            self.job.cancel()
            self.refresh()

    def close(self):
        if self.closing:
            return
        if self.model.phase == "working":
            if not messagebox.askyesno(APP_NAME,self.t("close"),parent=self):
                return
        if self.job is None:
            self.destroy()
        else:
            self.closing = True
            self.cancel()
            self.withdraw()


def main():
    dpi_aware()
    app = App()
    if len(sys.argv)>1 and Path(sys.argv[1]).is_file():
        app.after(100, app.load, sys.argv[1])
    app.mainloop()


if __name__ == "__main__":
    main()
