"""wwwimco (World Wide Web Image Converter) - convert images to WebP / AVIF for web sites.

(c) Gérard Kieffer

Engine (top of file) is GUI-free so it can be tested headlessly.
GUI (bottom of file) is a minimal tkinter window.
Needs only Pillow (WebP + AVIF support built in). ImageMagick is an
optional fallback for formats Pillow cannot read (HEIC, PSD, ...).
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps

APP_NAME = "wwwimco"
APP_LONG_NAME = "World Wide Web Image Converter"
APP_VERSION = "1.0"
COPYRIGHT = "© Gérard Kieffer"

# ---------------------------------------------------------------- configuration
# Resize presets: (label, max width in px). Aspect ratio is kept, images are
# never enlarged.  Edit freely.
PRESETS: list[tuple[str, object]] = [
    ("Original size (no resize)", None),
    ("Featured image – 1200 px wide", 1200),
    ("Full article width – 800 px wide", 800),
    ("Full page width – 1920 px wide", 1920),
    ("Custom width…", "custom"),
]
QUALITY_HIGH = 80
QUALITY_VERY_HIGH = 85

# AVIF's "quality" number is not comparable to WebP's: the same number gives a much
# bigger AVIF. The user-facing quality is the WebP scale; for AVIF it is mapped
# through this table (piecewise linear) so the AVIF comes out about 10 % smaller than
# the WebP at the same setting. Calibrated on a 1920x1080 test image for WebP q60..90
# (AVIF measured at 0.88-0.89 x the WebP size); values outside 60..90 are extrapolated.
AVIF_QUALITY_MAP = [(0, 0), (60, 47), (65, 49), (70, 50), (75, 54), (80, 60),
                    (85, 67), (90, 78), (95, 87), (100, 100)]


def avif_quality(q: int) -> int:
    pts = AVIF_QUALITY_MAP
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if q <= x1:
            return round(y0 + (y1 - y0) * (q - x0) / (x1 - x0))
    return pts[-1][1]


MODERN_FORMATS = {"WEBP": "webp", "AVIF": "avif"}  # PIL format name -> extension
NATIVE_EXTS = {".jpg", ".jpeg", ".jfif", ".png", ".bmp", ".tif", ".tiff", ".gif", ".webp", ".avif"}
MAGICK_EXTS = {".heic", ".heif", ".psd", ".jxl", ".jp2", ".ico", ".svg"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- helpers
def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


def find_magick(configured: str = "") -> str:
    """Locate ImageMagick: configured path, next to the app, then PATH. '' if none."""
    if configured and Path(configured).is_file():
        return configured
    for cand in (app_dir() / "magick.exe", app_dir() / "ImageMagick" / "magick.exe"):
        if cand.is_file():
            return str(cand)
    return shutil.which("magick") or ""


def _run_magick(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=120)


# ---------------------------------------------------------------- settings
def settings_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home()))
    return base / "wwwimco" / "settings.json"


DEFAULT_SETTINGS = {
    "magick_path": "",
    "threads": max(1, min(4, os.cpu_count() or 2)),
    "webp": True,
    "avif": True,
    "quality_choice": "high",  # high | very | custom
    "quality_custom": 82,
    "preset": PRESETS[0][0],
    "custom_width": 1000,
    "out_dir": "",
}


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    try:
        s.update(json.loads(settings_path().read_text(encoding="utf-8")))
    except Exception:
        pass
    return s


def save_settings(s: dict) -> None:
    try:
        p = settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- engine
@dataclass
class Source:
    path: Path
    fmt: str = ""          # PIL format name, e.g. "JPEG"
    width: int = 0
    height: int = 0
    animated: bool = False
    modern: bool = False   # already WebP / AVIF
    via_magick: bool = False
    size: int = 0
    error: str = ""


@dataclass
class Plan:
    action: str            # "convert" | "skip" | "error"
    outputs: list[str] = field(default_factory=list)  # output extensions
    resize_to: int | None = None
    note: str = ""


@dataclass
class Result:
    status: str            # "done" | "skipped" | "error" | "cancelled"
    outputs: list[tuple[str, Path, int]] = field(default_factory=list)  # (ext, path, bytes)
    message: str = ""


def probe(path: str | Path, magick: str = "") -> Source:
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as e:
        return Source(p, error=f"Cannot read: {e.strerror or e}")
    try:
        with Image.open(p) as im:
            return Source(
                p, im.format or "", im.width, im.height,
                animated=bool(getattr(im, "is_animated", False)),
                modern=(im.format in MODERN_FORMATS), size=size,
            )
    except Exception:
        pass
    if p.suffix.lower() in MAGICK_EXTS:
        if not magick:
            return Source(p, size=size, error="Needs ImageMagick (File ▸ Settings)")
        try:
            r = _run_magick([magick, "identify", "-format", "%w %h", f"{p}[0]"])
            w, h = (int(x) for x in r.stdout.split()[:2])
            return Source(p, p.suffix.lstrip(".").upper(), w, h, via_magick=True, size=size)
        except Exception:
            return Source(p, size=size, error="ImageMagick could not read this file")
    return Source(p, size=size, error="Unsupported or unreadable image")


def make_plan(src: Source, formats: list[str], target_w: int | None) -> Plan:
    """Decide what will happen to this file for the current options."""
    if src.error:
        return Plan("error", note=src.error)
    if src.animated:
        return Plan("skip", note="Animated image – skipped")
    needs_resize = bool(target_w) and src.width > target_w
    smaller = bool(target_w) and src.width <= target_w
    if src.modern:
        name = MODERN_FORMATS[src.fmt].upper()
        if needs_resize:
            return Plan("convert", [MODERN_FORMATS[src.fmt]], target_w,
                        f"{name} – already web format, resize only → {target_w} px")
        if smaller:
            return Plan("skip", note=f"{name} – already web format and smaller than target ({src.width} px)")
        return Plan("skip", note=f"{name} – already web format; choose a size to resize")
    if not formats:
        return Plan("skip", note="No output format selected")
    if needs_resize:
        return Plan("convert", list(formats), target_w, f"Resize → {target_w} px")
    if smaller:
        return Plan("convert", list(formats), None,
                    f"Smaller than target – kept at {src.width} px (not enlarged)")
    return Plan("convert", list(formats), None, "Original size")


class PathClaims:
    """Thread-safe: makes sure two files of one batch never write the same output."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._claimed: set[str] = set()

    def claim(self, outdir: Path, stem: str, ext: str, source: Path) -> Path:
        with self._lock:
            n = 0
            while True:
                suffix = "" if n == 0 else (f"-resized" if n == 1 else f"-resized{n}")
                cand = outdir / f"{stem}{suffix}.{ext}"
                key = str(cand).lower()
                same_as_source = cand.exists() and _same_file(cand, source)
                if key not in self._claimed and not same_as_source:
                    self._claimed.add(key)
                    return cand
                n += 1


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return False


def _load(src: Source, magick: str):
    """Open the image fully, return (RGB/RGBA image, icc profile)."""
    tmp_dir = None
    try:
        if src.via_magick:
            tmp_dir = tempfile.mkdtemp(prefix="wic_")
            tmp = Path(tmp_dir) / "in.png"
            r = _run_magick([magick, f"{src.path}[0]", "-auto-orient", str(tmp)])
            if r.returncode != 0 or not tmp.exists():
                raise RuntimeError("ImageMagick conversion failed")
            im = Image.open(tmp)
        else:
            im = Image.open(src.path)
        im.load()
        icc = im.info.get("icc_profile")
        if im.mode == "CMYK":
            icc = None  # CMYK profile would be wrong for the RGB output
        im = ImageOps.exif_transpose(im)
        if im.mode in ("I;16", "I;16L", "I;16B", "I"):
            try:
                im = im.point(lambda i: i * (1 / 256)).convert("L")
            except Exception:
                pass
        has_alpha = im.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in im.info
        im = im.convert("RGBA" if has_alpha else "RGB")
        return im, icc
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def convert_file(src: Source, plan: Plan, outdir: Path, quality: int, claims: PathClaims,
                 magick: str = "", cancel: threading.Event | None = None) -> Result:
    if cancel is not None and cancel.is_set():
        return Result("cancelled", message="Cancelled")
    if plan.action != "convert":
        return Result("skipped", message=plan.note)
    try:
        im, icc = _load(src, magick)
        if plan.resize_to and im.width > plan.resize_to:
            h = max(1, round(im.height * plan.resize_to / im.width))
            im = im.resize((plan.resize_to, h), Image.LANCZOS)
        outdir.mkdir(parents=True, exist_ok=True)
        outputs = []
        for ext in plan.outputs:
            path = claims.claim(outdir, src.path.stem, ext, src.path)
            kw = {"icc_profile": icc} if icc else {}
            if ext == "webp":
                im.save(path, "WEBP", quality=quality, method=6, **kw)
            else:
                im.save(path, "AVIF", quality=avif_quality(quality), speed=6, **kw)
            outputs.append((ext, path, path.stat().st_size))
        return Result("done", outputs)
    except Exception as e:  # report per file, keep the batch going
        return Result("error", message=f"{type(e).__name__}: {e}")


# ---------------------------------------------------------------- GUI
def run_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    try:  # crisp text on high-DPI Windows screens
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    class SettingsDialog(tk.Toplevel):
        def __init__(self, app: "App"):
            super().__init__(app)
            self.app = app
            self.title("Settings")
            self.transient(app)
            self.resizable(False, False)
            self.v_path = tk.StringVar(value=app.settings["magick_path"])
            self.v_threads = tk.IntVar(value=app.settings["threads"])
            f = ttk.Frame(self, padding=12)
            f.grid()
            ttk.Label(f, text="ImageMagick (optional – only needed for HEIC, PSD, …):").grid(
                row=0, column=0, columnspan=3, sticky="w")
            ttk.Entry(f, textvariable=self.v_path, width=52).grid(row=1, column=0, columnspan=2, sticky="we", pady=4)
            ttk.Button(f, text="Browse…", command=self.browse).grid(row=1, column=2, padx=(6, 0))
            self.lbl = ttk.Label(f, text="", foreground="#555")
            self.lbl.grid(row=2, column=0, columnspan=2, sticky="w")
            ttk.Button(f, text="Test", command=self.test).grid(row=2, column=2, padx=(6, 0))
            ttk.Label(f, text="Parallel conversions:").grid(row=3, column=0, sticky="w", pady=(10, 0))
            ttk.Spinbox(f, from_=1, to=16, width=4, textvariable=self.v_threads).grid(
                row=3, column=1, sticky="w", pady=(10, 0))
            bt = ttk.Frame(f)
            bt.grid(row=4, column=0, columnspan=3, sticky="e", pady=(14, 0))
            ttk.Button(bt, text="Save", command=self.save).pack(side="left", padx=4)
            ttk.Button(bt, text="Cancel", command=self.destroy).pack(side="left")
            self.test(quiet=True)
            self.grab_set()

        def browse(self):
            p = filedialog.askopenfilename(parent=self, title="Locate magick.exe",
                                           filetypes=[("magick.exe", "magick.exe"), ("Programs", "*.exe")])
            if p:
                self.v_path.set(p)
                self.test()

        def test(self, quiet=False):
            m = find_magick(self.v_path.get().strip())
            if not m:
                self.lbl.config(text="Not found – not required for JPG/PNG/WebP/AVIF/TIFF/BMP/GIF.")
                return
            try:
                out = _run_magick([m, "-version"]).stdout.splitlines()[0]
                self.lbl.config(text=out[:60])
            except Exception as e:
                self.lbl.config(text=f"Failed: {e}")

        def save(self):
            self.app.settings["magick_path"] = self.v_path.get().strip()
            try:
                self.app.settings["threads"] = max(1, min(16, int(self.v_threads.get())))
            except (tk.TclError, ValueError):
                pass
            save_settings(self.app.settings)
            self.destroy()

    class App(tk.Tk):
        COLS = ("dims", "type", "plan", "result")

        def __init__(self):
            super().__init__()
            self.title(f"{APP_NAME} – {APP_LONG_NAME}")
            self.geometry("940x600")
            self.minsize(780, 480)
            self.settings = load_settings()
            self.sources: dict[str, Source] = {}
            self.q: queue.Queue = queue.Queue()
            self.cancel = threading.Event()
            self.running = False
            self.done_count = 0
            self.total = 0
            self._build()
            self.protocol("WM_DELETE_WINDOW", self.on_close)

        # ---- layout
        def _build(self):
            s = self.settings
            m = tk.Menu(self)
            fm = tk.Menu(m, tearoff=0)
            fm.add_command(label="Settings…", command=lambda: SettingsDialog(self))
            fm.add_separator()
            fm.add_command(label="Exit", command=self.on_close)
            m.add_cascade(label="File", menu=fm)
            hm = tk.Menu(m, tearoff=0)
            hm.add_command(label="About", command=self.about)
            m.add_cascade(label="Help", menu=hm)
            self.config(menu=m)

            self.v_webp = tk.BooleanVar(value=s["webp"])
            self.v_avif = tk.BooleanVar(value=s["avif"])
            self.v_qc = tk.StringVar(value=s["quality_choice"])
            self.v_qcustom = tk.StringVar(value=str(s["quality_custom"]))
            self.v_preset = tk.StringVar(value=s["preset"])
            self.v_width = tk.StringVar(value=str(s["custom_width"]))
            self.v_out = tk.StringVar(value=s["out_dir"])

            root = ttk.Frame(self, padding=10)
            root.pack(fill="both", expand=True)
            root.columnconfigure(0, weight=1)
            root.rowconfigure(1, weight=1)

            bar = ttk.Frame(root)
            bar.grid(row=0, column=0, sticky="we", pady=(0, 6))
            ttk.Button(bar, text="Add files…", command=self.add_files).pack(side="left")
            ttk.Button(bar, text="Add folder…", command=self.add_folder).pack(side="left", padx=6)
            ttk.Button(bar, text="Remove", command=self.remove_selected).pack(side="left")
            ttk.Button(bar, text="Clear", command=self.clear).pack(side="left", padx=6)

            tf = ttk.Frame(root)
            tf.grid(row=1, column=0, sticky="nsew")
            tf.columnconfigure(0, weight=1)
            tf.rowconfigure(0, weight=1)
            self.tree = ttk.Treeview(tf, columns=self.COLS, selectmode="extended", height=10)
            self.tree.heading("#0", text="File")
            self.tree.heading("dims", text="Size (px)")
            self.tree.heading("type", text="Type")
            self.tree.heading("plan", text="Plan")
            self.tree.heading("result", text="Result")
            self.tree.column("#0", width=230)
            self.tree.column("dims", width=90, anchor="center")
            self.tree.column("type", width=60, anchor="center")
            self.tree.column("plan", width=290)
            self.tree.column("result", width=220)
            self.tree.tag_configure("skip", foreground="#777")
            self.tree.tag_configure("error", foreground="#b00020")
            self.tree.tag_configure("done", foreground="#0a7a2f")
            vs = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
            self.tree.configure(yscrollcommand=vs.set)
            self.tree.grid(row=0, column=0, sticky="nsew")
            vs.grid(row=0, column=1, sticky="ns")
            self.tree.bind("<Delete>", lambda e: self.remove_selected())

            opt = ttk.Frame(root)
            opt.grid(row=2, column=0, sticky="we", pady=(10, 0))
            opt.columnconfigure(1, weight=1)

            ttk.Label(opt, text="Formats").grid(row=0, column=0, sticky="w")
            f1 = ttk.Frame(opt)
            f1.grid(row=0, column=1, sticky="w", pady=2)
            ttk.Checkbutton(f1, text="WebP", variable=self.v_webp).pack(side="left")
            ttk.Checkbutton(f1, text="AVIF", variable=self.v_avif).pack(side="left", padx=12)

            ttk.Label(opt, text="Quality").grid(row=1, column=0, sticky="w")
            f2 = ttk.Frame(opt)
            f2.grid(row=1, column=1, sticky="w", pady=2)
            ttk.Radiobutton(f2, text=f"High ({QUALITY_HIGH})", value="high", variable=self.v_qc).pack(side="left")
            ttk.Radiobutton(f2, text=f"Very high ({QUALITY_VERY_HIGH})", value="very",
                            variable=self.v_qc).pack(side="left", padx=12)
            ttk.Radiobutton(f2, text="Custom", value="custom", variable=self.v_qc).pack(side="left")
            self.sp_q = ttk.Spinbox(f2, from_=1, to=100, width=4, textvariable=self.v_qcustom)
            self.sp_q.pack(side="left", padx=4)

            ttk.Label(opt, text="Size").grid(row=2, column=0, sticky="w")
            f3 = ttk.Frame(opt)
            f3.grid(row=2, column=1, sticky="w", pady=2)
            self.cb = ttk.Combobox(f3, textvariable=self.v_preset, state="readonly", width=34,
                                   values=[p[0] for p in PRESETS])
            self.cb.pack(side="left")
            self.sp_w = ttk.Spinbox(f3, from_=16, to=20000, width=7, textvariable=self.v_width)
            self.sp_w.pack(side="left", padx=6)
            self.lbl_px = ttk.Label(f3, text="px wide")
            self.lbl_px.pack(side="left")

            ttk.Label(opt, text="Output folder").grid(row=3, column=0, sticky="w")
            f4 = ttk.Frame(opt)
            f4.grid(row=3, column=1, sticky="we", pady=2)
            f4.columnconfigure(0, weight=1)
            ttk.Entry(f4, textvariable=self.v_out).grid(row=0, column=0, sticky="we")
            ttk.Button(f4, text="Browse…", command=self.browse_out).grid(row=0, column=1, padx=(6, 0))
            ttk.Label(opt, text="(empty = an “output” folder next to each image)",
                      foreground="#666").grid(row=4, column=1, sticky="w")

            bot = ttk.Frame(root)
            bot.grid(row=3, column=0, sticky="we", pady=(10, 0))
            bot.columnconfigure(1, weight=1)
            self.btn = ttk.Button(bot, text="Convert", command=self.start, width=12)
            self.btn.grid(row=0, column=0)
            self.prog = ttk.Progressbar(bot, mode="determinate")
            self.prog.grid(row=0, column=1, sticky="we", padx=10)
            self.status = ttk.Label(root, text="Add images to begin.")
            self.status.grid(row=4, column=0, sticky="w", pady=(6, 0))

            for v in (self.v_webp, self.v_avif, self.v_preset, self.v_width, self.v_qc):
                v.trace_add("write", lambda *a: self.on_option_change())
            self.on_option_change()

        # ---- option helpers
        def target_width(self) -> int | None:
            val = dict(PRESETS).get(self.v_preset.get())
            if val == "custom":
                try:
                    w = int(self.v_width.get())
                    return w if w >= 16 else None
                except ValueError:
                    return None
            return val  # type: ignore[return-value]

        def quality(self) -> int:
            c = self.v_qc.get()
            if c == "high":
                return QUALITY_HIGH
            if c == "very":
                return QUALITY_VERY_HIGH
            try:
                return max(1, min(100, int(self.v_qcustom.get())))
            except ValueError:
                return QUALITY_HIGH

        def formats(self) -> list[str]:
            return [e for e, v in (("webp", self.v_webp), ("avif", self.v_avif)) if v.get()]

        def magick(self) -> str:
            return find_magick(self.settings["magick_path"])

        def on_option_change(self):
            custom = dict(PRESETS).get(self.v_preset.get()) == "custom"
            st = "normal" if custom else "disabled"
            self.sp_w.config(state=st)
            self.lbl_px.config(state=st)
            self.sp_q.config(state="normal" if self.v_qc.get() == "custom" else "disabled")
            self.refresh_plans()

        def refresh_plans(self):
            if self.running:
                return
            tw, fm = self.target_width(), self.formats()
            for iid, src in self.sources.items():
                plan = make_plan(src, fm, tw)
                self.tree.set(iid, "plan", plan.note)
                tag = {"skip": "skip", "error": "error"}.get(plan.action, "")
                self.tree.item(iid, tags=(tag,) if tag else ())

        # ---- file list
        def add_paths(self, paths):
            magick = self.magick()
            added = 0
            for p in paths:
                try:
                    key = str(Path(p).resolve())
                except OSError:
                    continue
                if key in self.sources:
                    continue
                src = probe(key, magick)
                self.sources[key] = src
                dims = f"{src.width} × {src.height}" if src.width else "–"
                typ = (src.fmt or "?").replace("JPEG", "JPG")
                self.tree.insert("", "end", iid=key, text=src.path.name, values=(dims, typ, "", ""))
                added += 1
            self.refresh_plans()
            self.status.config(text=f"{len(self.sources)} image(s) in list.")
            return added

        def add_files(self):
            exts = " ".join(f"*{e}" for e in sorted(NATIVE_EXTS | (MAGICK_EXTS if self.magick() else set())))
            paths = filedialog.askopenfilenames(
                title="Select images", filetypes=[("Images", exts), ("All files", "*.*")])
            if paths:
                self.add_paths(paths)

        def add_folder(self):
            d = filedialog.askdirectory(title="Select a folder of images")
            if not d:
                return
            ok = NATIVE_EXTS | (MAGICK_EXTS if self.magick() else set())
            files = sorted(p for p in Path(d).iterdir() if p.is_file() and p.suffix.lower() in ok)
            if not self.add_paths(files):
                messagebox.showinfo(APP_NAME, "No new images found in that folder.")

        def remove_selected(self):
            if self.running:
                return
            for iid in self.tree.selection():
                self.sources.pop(iid, None)
                self.tree.delete(iid)

        def clear(self):
            if self.running:
                return
            self.sources.clear()
            self.tree.delete(*self.tree.get_children())
            self.prog["value"] = 0
            self.status.config(text="Add images to begin.")

        def browse_out(self):
            d = filedialog.askdirectory(title="Output folder")
            if d:
                self.v_out.set(d)

        # ---- conversion
        def start(self):
            if self.running:
                self.cancel.set()
                self.btn.config(state="disabled")
                self.status.config(text="Cancelling…")
                return
            fm, tw = self.formats(), self.target_width()
            if dict(PRESETS).get(self.v_preset.get()) == "custom" and tw is None:
                messagebox.showwarning(APP_NAME, "Enter a valid custom width (16 px or more).")
                return
            jobs = []
            for iid, src in self.sources.items():
                plan = make_plan(src, fm, tw)
                if plan.action == "convert":
                    jobs.append((iid, src, plan))
            if not jobs:
                messagebox.showinfo(APP_NAME, "Nothing to convert. Add images and select at least one output "
                                              "format (WebP/AVIF files only need a resize size).")
                return
            outdir = self.v_out.get().strip()
            quality, magick = self.quality(), self.magick()
            for iid, _, _ in jobs:
                self.tree.set(iid, "result", "waiting…")
            self.cancel.clear()
            self.running = True
            self.done_count, self.total = 0, len(jobs)
            self.prog.config(maximum=self.total, value=0)
            self.btn.config(text="Cancel")
            self.status.config(text=f"Converting 0 / {self.total}…")
            self.stats = {"done": 0, "skipped": 0, "error": 0, "cancelled": 0}
            threading.Thread(target=self._worker, args=(jobs, outdir, quality, magick), daemon=True).start()
            self.after(100, self._poll)

        def _worker(self, jobs, outdir, quality, magick):
            claims = PathClaims()

            def one(job):
                iid, src, plan = job
                od = Path(outdir) if outdir else src.path.parent / "output"
                return iid, convert_file(src, plan, od, quality, claims, magick, self.cancel)

            with ThreadPoolExecutor(max_workers=self.settings["threads"]) as ex:
                for fut in as_completed([ex.submit(one, j) for j in jobs]):
                    self.q.put(fut.result())
            self.q.put(None)

        def _poll(self):
            finished = False
            try:
                while True:
                    item = self.q.get_nowait()
                    if item is None:
                        finished = True
                        break
                    iid, res = item
                    self.stats[res.status] += 1
                    self.done_count += 1
                    if res.status == "done":
                        src = self.sources[iid]
                        txt = "  ·  ".join(f"{e.upper()} {fmt_size(sz)}" for e, _, sz in res.outputs)
                        best = min(sz for _, _, sz in res.outputs)
                        if src.size:
                            txt += f"   (−{max(0, 100 - best * 100 // src.size)}% vs {fmt_size(src.size)})"
                        self.tree.set(iid, "result", txt)
                        self.tree.item(iid, tags=("done",))
                    else:
                        self.tree.set(iid, "result", res.message)
                        self.tree.item(iid, tags=("error" if res.status == "error" else "skip",))
                    self.prog["value"] = self.done_count
                    self.status.config(text=f"Converting {self.done_count} / {self.total}…")
            except queue.Empty:
                pass
            if finished:
                self.running = False
                self.btn.config(text="Convert", state="normal")
                st = self.stats
                self.status.config(
                    text=f"Finished: {st['done']} converted, {st['error']} failed"
                         + (f", {st['cancelled']} cancelled" if st["cancelled"] else "") + ".")
            else:
                self.after(100, self._poll)

        # ---- misc
        def about(self):
            messagebox.showinfo(
                f"About {APP_NAME}",
                f"{APP_NAME} {APP_VERSION}\n{APP_LONG_NAME}\n\n{COPYRIGHT}\n\nConverts images to WebP and AVIF for the web.")

        def on_close(self):
            s = self.settings
            s.update(webp=self.v_webp.get(), avif=self.v_avif.get(), quality_choice=self.v_qc.get(),
                     preset=self.v_preset.get(), out_dir=self.v_out.get().strip())
            for k, v in (("quality_custom", self.v_qcustom), ("custom_width", self.v_width)):
                try:
                    s[k] = int(v.get())
                except ValueError:
                    pass
            save_settings(s)
            self.destroy()

    App().mainloop()


def selftest(report: str) -> int:
    """Convert a generated image to WebP+AVIF; write the outcome to `report`.
    Used to verify a frozen EXE (which has no console): wwwimco.exe --selftest out.txt"""
    try:
        d = Path(tempfile.mkdtemp(prefix="wic_self_"))
        Image.effect_noise((1600, 1000), 50).convert("RGB").save(d / "t.png")
        src = probe(d / "t.png")
        plan = make_plan(src, ["webp", "avif"], 800)
        res = convert_file(src, plan, d / "o", QUALITY_HIGH, PathClaims())
        ok = res.status == "done" and all(Image.open(p).width == 800 for _, p, _ in res.outputs)
        msg = f"{'OK' if ok else 'FAIL'} {res.status} {[(e, s) for e, _, s in res.outputs]} {res.message}"
        shutil.rmtree(d, ignore_errors=True)
    except Exception as e:
        ok, msg = False, f"FAIL {type(e).__name__}: {e}"
    Path(report).write_text(msg, encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        sys.exit(selftest(sys.argv[2]))
    run_gui()
