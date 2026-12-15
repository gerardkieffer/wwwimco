"""wwwimco (World Wide Web Image Converter) - convert images to WebP / AVIF for web sites.

(c) Gérard Kieffer

Engine (top of file) is GUI-free so it can be tested headlessly.
GUI (bottom of file) is a minimal tkinter window.
Needs only Pillow (WebP + AVIF support built in). ImageMagick is an
optional fallback for formats Pillow cannot read (HEIC, PSD, ...).
"""
from __future__ import annotations

import io
import json
import math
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
APP_VERSION = "1.2.0"
COPYRIGHT = "© Gérard Kieffer"

# ---------------------------------------------------------------- configuration
# Output sizes: (key, label, max width in px). Several can be ticked at once.
# Aspect ratio is kept, images are never enlarged.  Edit labels / widths freely.
PRESETS: list[tuple[str, str, object]] = [
    ("original", "Original", None),
    ("featured", "Featured image 1200", 1200),
    ("article", "Full article 800", 800),
    ("page", "Full page 1920", 1920),
    ("custom", "Custom", "custom"),
]
PRESET_KEYS = [k for k, _, _ in PRESETS]
CUSTOM_KEY = next((k for k, _, v in PRESETS if v == "custom"), None)  # None if no custom entry
# labels used by version 1.0 in settings.json ("preset"), mapped to the new keys
LEGACY_PRESETS = {"Original size (no resize)": "original", "Featured image – 1200 px wide": "featured",
                  "Full article width – 800 px wide": "article", "Full page width – 1920 px wide": "page",
                  "Custom width…": "custom"}
QUALITY_STANDARD = 75
QUALITY_HIGH = 80
QUALITY_VERY_HIGH = 85

# AVIF quality. The number the user picks is the WebP quality. AVIF's quality scale does
# not line up with WebP's, and how far apart they are depends on the image: a smooth, hazy
# photo needs a much lower AVIF number than a detailed one to match its WebP, a flat
# graphic a higher one. So by default ("match") the AVIF quality is searched for every
# output: at most AVIF_MATCH_TRIES encodes, aiming at an AVIF AVIF_MATCH_RANGE times the
# size of the WebP of the same width. The first try uses quality - AVIF_FIRST_OFFSET, the
# second corrects it assuming ln(AVIF size) changes by
#   AVIF_SIZE_SLOPE + AVIF_SLOPE_GROWTH * |ln(first AVIF / WebP)|   per quality point
# (images whose first try is far off turned out to have steeper curves). The real slope
# varies 0.01-0.1 between images, so the range is not always reached; then the closest
# try is kept. Exception: if every try is more than AVIF_GIVE_UP times the WebP, the goal
# is out of reach (AVIF's fixed overhead dominates small images, e.g. thumbnails of
# 150 px and less): lowering the quality would only cost quality, so the highest-quality
# try is kept. Constants chosen by simulation on measured curves, see CLAUDE.md.
# "simple" mode uses the same number for both formats.
AVIF_MODES = ("match", "simple")
AVIF_MATCH_RANGE = (0.90, 1.00)   # wanted AVIF size / WebP size
AVIF_MATCH_AIM = 0.95             # what the second try aims at
AVIF_MATCH_TRIES = 2
AVIF_FIRST_OFFSET = 8
AVIF_SIZE_SLOPE = 0.03
AVIF_SLOPE_GROWTH = 0.02
AVIF_GIVE_UP = 1.10               # every try above this AVIF/WebP ratio: keep the best quality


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


def find_bundled_magick() -> str:
    """A magick.exe shipped next to the program ('' if none). Never used automatically:
    the user has to pick it in Settings, so a stray magick.exe is not run unasked."""
    for cand in (app_dir() / "magick.exe", app_dir() / "ImageMagick" / "magick.exe"):
        if cand.is_file():
            return str(cand)
    return ""


def find_magick(configured: str = "") -> str:
    """The ImageMagick to use: the path chosen in Settings, else one on PATH. '' if none.

    PATH is searched by hand: shutil.which() on Windows also looks in the current
    directory first, which could pick up a magick.exe dropped next to the program."""
    if configured:
        return configured if Path(configured).is_file() else ""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        d = d.strip().strip('"')
        if d and d != os.curdir:
            cand = Path(d) / "magick.exe"
            if cand.is_file():
                return str(cand)
    return ""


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
    "quality_choice": "high",  # standard | high | very | custom
    "quality_custom": 82,
    "sizes": ["original"],     # ticked PRESETS keys
    "custom_width": 1000,
    "suffix": False,           # add the width to output names: photo-1200.webp
    "out_dir": "",
    "avif_mode": "match",      # match (AVIF quality searched per image) | simple (same number)
}


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    loaded = {}
    try:
        loaded = json.loads(settings_path().read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            s.update(loaded)
        else:
            loaded = {}
    except Exception:
        pass
    old_preset = loaded.get("preset")
    if "sizes" not in loaded and isinstance(old_preset, str) and old_preset in LEGACY_PRESETS:
        s["sizes"] = [LEGACY_PRESETS[old_preset]]  # settings of version 1.0
    for old in ("preset", "overwrite"):  # no longer used
        s.pop(old, None)
    # a hand-edited or damaged file must not be able to break the app
    try:
        s["threads"] = max(1, min(16, int(s["threads"])))
    except (TypeError, ValueError):
        s["threads"] = DEFAULT_SETTINGS["threads"]
    for key in ("magick_path", "out_dir", "quality_choice"):
        if not isinstance(s[key], str):
            s[key] = DEFAULT_SETTINGS[key]
    if s["quality_choice"] not in ("standard", "high", "very", "custom"):
        s["quality_choice"] = DEFAULT_SETTINGS["quality_choice"]
    if s["avif_mode"] not in AVIF_MODES:
        s["avif_mode"] = DEFAULT_SETTINGS["avif_mode"]
    for key in ("webp", "avif", "suffix"):
        s[key] = bool(s[key])
    if not isinstance(s["sizes"], list):
        s["sizes"] = list(DEFAULT_SETTINGS["sizes"])
    s["sizes"] = [k for k in PRESET_KEYS if k in s["sizes"]]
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
    mtime: float = 0.0     # to notice a file changed after it was added


def _stat_sig(p: Path) -> tuple[int, float] | None:
    try:
        st = p.stat()
        return st.st_size, st.st_mtime
    except OSError:
        return None


@dataclass
class Plan:
    action: str            # "convert" | "skip" | "error"
    outputs: list[str] = field(default_factory=list)  # output extensions
    sizes: list[int | None] = field(default_factory=lambda: [None])  # chosen widths, None = original
    note: str = ""
    suffix: bool = False   # add the width to the output names: photo-1200.webp


@dataclass
class Result:
    status: str            # "done" | "skipped" | "error" | "cancelled"
    outputs: list[tuple[str, Path, int, int]] = field(default_factory=list)  # (ext, path, bytes, width)
    message: str = ""
    avif_quality: dict[int, int] = field(default_factory=dict)  # width -> AVIF quality used
    webp_size: dict[int, int] = field(default_factory=dict)     # width -> WebP bytes, also if not written


def probe(path: str | Path, magick: str = "") -> Source:
    src = _probe(Path(path), magick)
    sig = _stat_sig(src.path)
    if sig:
        src.mtime = sig[1]
    return src


def _probe(p: Path, magick: str) -> Source:
    try:
        size = p.stat().st_size
    except OSError as e:
        return Source(p, error=f"Cannot read: {e.strerror or e}")
    try:
        with Image.open(p) as im:
            fmt = im.format or ""
            w, h = im.width, im.height
            try:  # EXIF orientation 5-8 displays the image rotated by 90 degrees
                if im.getexif().get(274) in (5, 6, 7, 8):
                    w, h = h, w
            except Exception:
                pass
            # MPO (many camera JPEGs) and multi-page TIFF report several frames but
            # are ordinary still images: only the first frame is converted.
            animated = bool(getattr(im, "is_animated", False)) and fmt not in ("MPO", "TIFF")
            return Source(p, fmt, w, h, animated=animated,
                          modern=(fmt in MODERN_FORMATS), size=size)
    except Exception:
        pass
    if p.suffix.lower() in MAGICK_EXTS:
        if not magick:
            return Source(p, size=size, error="Needs ImageMagick (File ▸ Settings)")
        try:
            r = _run_magick([magick, f"{p}[0]", "-auto-orient", "-format", "%w %h", "info:"])
            w, h = (int(x) for x in r.stdout.split()[:2])
            return Source(p, p.suffix.lstrip(".").upper(), w, h, via_magick=True, size=size)
        except Exception:
            return Source(p, size=size, error="ImageMagick could not read this file")
    return Source(p, size=size, error="Unsupported or unreadable image")


def output_widths(width: int, sizes: list[int | None], modern: bool = False) -> list[int]:
    """The distinct widths written for an image `width` px wide. A size the image is
    smaller than gives its own width (never enlarged). Already-WebP/AVIF images only
    get the sizes that actually shrink them."""
    out: list[int] = []
    for t in sizes:
        w = width if t is None or width <= t else t
        if modern and w == width:
            continue
        if w not in out:
            out.append(w)
    return out


def output_stem(src: Source, width: int, suffix: bool) -> str:
    return f"{src.path.stem}-{width}" if suffix else src.path.stem


def make_plan(src: Source, formats: list[str], sizes, suffix: bool = False) -> Plan:
    """Decide what will happen to this file for the current options.
    `sizes`: list of target widths (None = original size); a single value is accepted too."""
    if sizes is None or isinstance(sizes, int):
        sizes = [sizes]
    sizes = list(dict.fromkeys(sizes))
    suffix = suffix or len(sizes) > 1   # several sizes of one image need distinct names
    if src.error:
        return Plan("error", note=src.error)
    if src.animated:
        return Plan("skip", note="Animated image – skipped")
    if not sizes:
        return Plan("skip", note="No size selected")
    widths = output_widths(src.width, sizes, src.modern)
    bigger = [t for t in sizes if t and src.width < t]   # targets this image is smaller than
    px = ", ".join(str(w) for w in widths) + " px"
    if src.modern:
        name = MODERN_FORMATS[src.fmt].upper()
        if widths:
            return Plan("convert", [MODERN_FORMATS[src.fmt]], sizes,
                        f"{name} – already web format, resize only → {px}", suffix)
        if any(t for t in sizes):
            return Plan("skip", note=f"{name} – already web format, {src.width} px: "
                                     f"no ticked size makes it smaller")
        return Plan("skip", note=f"{name} – already web format; choose a size to resize")
    if not formats:
        return Plan("skip", note="No output format selected")
    if len(sizes) == 1:
        t = sizes[0]
        if t is None:
            note = "Original size"
        elif bigger:
            note = f"Smaller than target – kept at {src.width} px (not enlarged)"
        elif t == src.width:
            note = f"Already {t} px – kept as is"
        else:
            note = f"Resize → {t} px"
    else:
        note = f"{len(widths)} size{'s' if len(widths) > 1 else ''} → {px}"
        if bigger:
            note += f"  (smaller than {max(bigger)} – not enlarged)"
    return Plan("convert", list(formats), sizes, note, suffix)


def _path_key(p: Path) -> str:
    try:
        p = p.resolve()
    except OSError:
        p = p.absolute()
    return os.path.normcase(str(p))


class PathClaims:
    """Thread-safe output-name allocator for one batch.

    A name is refused (and the next one, 'name-1.ext', 'name-2.ext', ... tried) when it
    is the file being converted, any other source of the batch (`protected`), a name
    already handed out in this batch, or a file that already exists - unless the user
    agreed to replace that file (`approved`) or `overwrite` is on.

    Names can be reserved in list order before the threads start (`reserve`), so which
    image gets 'photo.webp' and which 'photo-1.webp' does not depend on which finishes
    first, and matches what find_conflicts() asked about."""

    def __init__(self, protected=(), overwrite: bool = False, approved=()) -> None:
        self._lock = threading.Lock()
        self._claimed: set[str] = set()
        self._protected = {_path_key(Path(p)) for p in protected}
        self._overwrite = overwrite
        self._approved = {_path_key(Path(p)) for p in approved}
        self._reserved: dict[tuple[str, str], Path] = {}   # (source, wanted name) -> name

    def reserve(self, outdir: Path, stem: str, ext: str, source: Path) -> Path:
        p = self.claim(outdir, stem, ext, source)
        with self._lock:
            self._reserved[(_path_key(Path(source)), _path_key(outdir / f"{stem}.{ext}"))] = p
        return p

    def claim(self, outdir: Path, stem: str, ext: str, source: Path) -> Path:
        src_key = _path_key(source)
        with self._lock:
            r = self._reserved.pop((src_key, _path_key(outdir / f"{stem}.{ext}")), None)
            # a reserved name is used unless a file appeared there since and was not approved
            if r is not None and (self._overwrite or _path_key(r) in self._approved or not r.exists()):
                return r
            n = 0
            while True:
                cand = outdir / (f"{stem}.{ext}" if n == 0 else f"{stem}-{n}.{ext}")
                key = _path_key(cand)
                taken = (key in self._claimed or key in self._protected or key == src_key
                         or (cand.exists() and not self._overwrite and key not in self._approved))
                if not taken:
                    self._claimed.add(key)
                    return cand
                n += 1


def _planned_names(jobs):
    """(source, output folder, stem, ext) of every output of `jobs` ((Source, Plan, output
    folder) items), in list order, from the probed size: the names convert_file() will ask for."""
    for src, plan, outdir in jobs:
        if plan.action != "convert":
            continue
        for w in output_widths(src.width, plan.sizes, src.modern):
            for ext in plan.outputs:
                yield src, Path(outdir), output_stem(src, w, plan.suffix), ext


def find_conflicts(jobs, protected=()) -> list[Path]:
    """Existing files the batch would replace. `jobs`: (Source, Plan, output folder) items.
    Asked before converting; names are allocated as reserve_names() then does."""
    claims = PathClaims(protected=protected, overwrite=True)
    found: list[Path] = []
    for src, outdir, stem, ext in _planned_names(jobs):
        p = claims.claim(outdir, stem, ext, src.path)
        if p.exists():
            found.append(p)
    return found


def reserve_names(claims: PathClaims, jobs) -> None:
    """Reserve the output names of `jobs` in list order, before converting in parallel."""
    for src, outdir, stem, ext in _planned_names(jobs):
        claims.reserve(outdir, stem, ext, src.path)


def _icc_for_rgb(icc: bytes | None) -> bytes | None:
    """Keep an embedded profile only if it describes RGB data (not Gray, CMYK, Lab...),
    because every output is written as RGB / RGBA."""
    if icc and len(icc) >= 20 and icc[16:20] == b"RGB ":
        return icc
    return None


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
        icc = _icc_for_rgb(im.info.get("icc_profile"))
        im = ImageOps.exif_transpose(im)
        if im.mode in ("I;16", "I;16L", "I;16B", "I"):
            try:
                im = im.point(lambda i: i * (1 / 256)).convert("L")
            except Exception:
                pass
        has_alpha = im.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in im.info
        im = im.convert("RGBA" if has_alpha else "RGB")
        im.info.pop("icc_profile", None)  # the encoders would otherwise re-read the unfiltered profile from here
        return im, icc
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def avif_vs_webp(outputs, webp_sizes=None) -> float | None:
    """How much larger (in %) the AVIF is than the WebP of the same width, for the largest
    width where it is larger; None if the AVIF is never larger (or no WebP to compare with).
    `webp_sizes` (width -> bytes) adds WebPs that were encoded for comparison but not written."""
    by = {}
    for width, size in (webp_sizes or {}).items():
        by.setdefault(width, {})["webp"] = size
    for ext, _, size, width in outputs:
        by.setdefault(width, {})[ext] = size
    worse = [w for w, f in by.items() if "webp" in f and "avif" in f and f["avif"] > f["webp"]]
    if not worse:
        return None
    f = by[max(worse)]
    return (f["avif"] - f["webp"]) * 100 / f["webp"]


class _Cancelled(Exception):
    pass


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise _Cancelled()


def _encode(im: Image.Image, ext: str, quality: int, kw: dict) -> bytes:
    b = io.BytesIO()
    if ext == "webp":
        im.save(b, "WEBP", quality=quality, method=6, **kw)
    else:
        im.save(b, "AVIF", quality=quality, speed=6, **kw)
    return b.getvalue()


def _clamp_quality(q: float) -> int:
    return max(0, min(100, round(q)))


def match_avif(im: Image.Image, webp_size: int, quality: int, kw: dict,
               cancel: threading.Event | None = None) -> tuple[bytes, int]:
    """Encode `im` as AVIF with a quality chosen so the file is AVIF_MATCH_RANGE times
    `webp_size` (the WebP of the same image at `quality`). At most AVIF_MATCH_TRIES encodes.
    Returns (AVIF data, AVIF quality). Within the range, the highest quality is kept. If no
    try is in the range, the closest (then the smaller file, then the higher quality), except
    when every try is above AVIF_GIVE_UP x WebP: then the highest quality (see above)."""
    lo, hi = AVIF_MATCH_RANGE

    def miss(size: int) -> float:  # how far outside the range, as a log ratio; 0 = inside
        r = size / webp_size
        return 0.0 if lo <= r <= hi else min(abs(math.log(r / lo)), abs(math.log(r / hi)))

    tries: list[tuple[int, bytes]] = []
    q = _clamp_quality(quality - AVIF_FIRST_OFFSET)
    while True:
        _check_cancel(cancel)
        data = _encode(im, "avif", q, kw)
        tries.append((q, data))
        if miss(len(data)) == 0 or len(tries) >= AVIF_MATCH_TRIES:
            break
        off = math.log(len(data) / webp_size)
        nq = _clamp_quality(q + (math.log(AVIF_MATCH_AIM) - off) / (AVIF_SIZE_SLOPE + AVIF_SLOPE_GROWTH * abs(off)))
        if nq == q:  # the estimate rounds to the same number: move one step the right way
            nq = _clamp_quality(q + (1 if len(data) < lo * webp_size else -1))
        if nq == q:  # already at 0 or 100
            break
        q = nq
    inside = [t for t in tries if miss(len(t[1])) == 0]
    if inside:
        q, data = max(inside, key=lambda t: t[0])
    elif all(len(d) > AVIF_GIVE_UP * webp_size for _, d in tries):
        q, data = max(tries, key=lambda t: t[0])
    else:
        q, data = min(tries, key=lambda t: (miss(len(t[1])), len(t[1]), -t[0]))
    return data, q


def convert_file(src: Source, plan: Plan, outdir: Path, quality: int, claims: PathClaims,
                 magick: str = "", cancel: threading.Event | None = None,
                 avif_mode: str = "match") -> Result:
    """Write every size and format of one image. `quality` is the WebP quality; the AVIF
    quality is searched per size (avif_mode "match", see match_avif) or the same ("simple")."""
    if cancel is not None and cancel.is_set():
        return Result("cancelled", message="Cancelled")
    if plan.action != "convert":
        return Result("skipped", message=plan.note)
    # Every output is first written under a temporary name; only when all sizes and formats
    # of this image succeeded are they put into place (_commit, which rolls back on failure).
    # So a failure or a cancel leaves no partial files and keeps the files it would replace.
    staged: list[tuple[Path, Path, str, int]] = []   # (tmp, final path, ext, width)
    avif_q: dict[int, int] = {}
    webp_sz: dict[int, int] = {}
    try:
        im, icc = _load(src, magick)
        # decided on the image as actually loaded (after EXIF rotation), never enlarged
        widths = output_widths(im.width, plan.sizes, src.modern)
        if not widths:
            return Result("skipped", message=f"{src.fmt} – already web format, nothing to resize")
        outdir.mkdir(parents=True, exist_ok=True)
        kw = {"icc_profile": icc} if icc else {}
        match = avif_mode != "simple"
        for w in widths:
            _check_cancel(cancel)
            v = im if w == im.width else im.resize((w, max(1, round(im.height * w / im.width))), Image.LANCZOS)
            data: dict[str, bytes] = {}
            # in "match" mode the WebP is also the size the AVIF aims at, even when not written
            if "webp" in plan.outputs or ("avif" in plan.outputs and match):
                data["webp"] = _encode(v, "webp", quality, kw)
                webp_sz[w] = len(data["webp"])
            if "avif" in plan.outputs:
                _check_cancel(cancel)
                if match:
                    data["avif"], avif_q[w] = match_avif(v, len(data["webp"]), quality, kw, cancel)
                else:
                    data["avif"], avif_q[w] = _encode(v, "avif", quality, kw), quality
            for ext in plan.outputs:
                _check_cancel(cancel)
                path = claims.claim(outdir, output_stem(src, w, plan.suffix), ext, src.path)
                tmp = path.with_name(f".{path.name}.part")
                staged.append((tmp, path, ext, w))
                tmp.write_bytes(data[ext])
        _commit([(tmp, path) for tmp, path, _, _ in staged])
        return Result("done", [(ext, path, path.stat().st_size, w) for _, path, ext, w in staged],
                      avif_quality=avif_q, webp_size=webp_sz)
    except BaseException as e:  # report per file, keep the batch going
        for tmp, _, _, _ in staged:
            tmp.unlink(missing_ok=True)
        if not isinstance(e, Exception):
            raise
        if isinstance(e, _Cancelled):
            return Result("cancelled", message="Cancelled")
        return Result("error", message=f"{type(e).__name__}: {e} (no files written)")


def _commit(pairs: list[tuple[Path, Path]]) -> None:
    """Move every (temp, final) pair into place, or none of them.

    Files about to be replaced are first renamed aside; if anything fails (e.g. a
    target is open in another program) the new files are removed and the old ones
    restored, then the error is raised. Temp files are left to the caller."""
    backups: list[tuple[Path, Path]] = []   # (final, backup)
    placed: list[Path] = []
    try:
        for _, final in pairs:
            if final.exists():
                n = 0
                while True:
                    bak = final.with_name(f".{final.name}.{n}.bak")
                    if not bak.exists():
                        break
                    n += 1
                os.replace(final, bak)
                backups.append((final, bak))
        for tmp, final in pairs:
            os.replace(tmp, final)
            placed.append(final)
    except BaseException:
        for final in placed:
            final.unlink(missing_ok=True)
        for final, bak in backups:
            try:
                os.replace(bak, final)
            except OSError:
                pass
        raise
    for _, bak in backups:
        bak.unlink(missing_ok=True)


# ---------------------------------------------------------------- drag and drop (Windows)
def enable_file_drop(win, on_drop) -> bool:
    """Accept files and folders dropped from Explorer onto the Tk window `win`.

    Uses the Windows file-drop API (DragAcceptFiles / WM_DROPFILES) by chaining the
    window's message procedure; tkinter has no drop support of its own. `on_drop` gets
    the list of dropped paths. It is called inside the window procedure, so it must
    not touch Tk - e.g. pass queue.put and poll the queue. False if not available."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        # private handles: the signatures set below must not change ctypes.windll for other code
        user32, shell32 = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32")
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.GetParent.restype = wintypes.HWND
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.SetWindowLongPtrW.restype = ctypes.c_void_p
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        user32.CallWindowProcW.restype = LRESULT
        user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                                           wintypes.WPARAM, wintypes.LPARAM]
        shell32.DragQueryFileW.restype = wintypes.UINT
        shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_wchar_p, wintypes.UINT]
        shell32.DragFinish.argtypes = [ctypes.c_void_p]
        shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
        user32.ChangeWindowMessageFilterEx.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.DWORD, ctypes.c_void_p]
        WM_DROPFILES, GWLP_WNDPROC = 0x0233, -4

        win.update_idletasks()
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()  # the top-level frame window
        old_proc = None

        def proc(h, msg, wparam, lparam):
            if msg == WM_DROPFILES:
                paths = []
                try:
                    for i in range(shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)):
                        n = shell32.DragQueryFileW(wparam, i, None, 0)
                        buf = ctypes.create_unicode_buffer(n + 1)
                        shell32.DragQueryFileW(wparam, i, buf, n + 1)
                        paths.append(buf.value)
                    on_drop(paths)
                except Exception:
                    pass
                finally:
                    shell32.DragFinish(wparam)
                return 0
            return user32.CallWindowProcW(old_proc, h, msg, wparam, lparam)

        win._file_drop_proc = WNDPROC(proc)  # must stay referenced while the window lives
        old_proc = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(win._file_drop_proc, ctypes.c_void_p))
        if not old_proc:
            return False
        try:  # also allow drops from a normal Explorer when this program runs as administrator
            for m in (WM_DROPFILES, 0x004A, 0x0049):  # + WM_COPYDATA, WM_COPYGLOBALDATA
                user32.ChangeWindowMessageFilterEx(hwnd, m, 1, None)
        except Exception:
            pass
        shell32.DragAcceptFiles(hwnd, True)
        return True
    except Exception:
        return False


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
            bundled = find_bundled_magick()
            if bundled and not self.v_path.get().strip():
                ttk.Label(f, text="Found next to the program:", foreground="#555").grid(
                    row=3, column=0, sticky="w", pady=(4, 0))
                ttk.Button(f, text="Use it", command=lambda: (self.v_path.set(bundled), self.test())).grid(
                    row=3, column=2, padx=(6, 0), pady=(4, 0))
                ttk.Label(f, text=bundled, foreground="#555").grid(row=4, column=0, columnspan=3, sticky="w")
            ttk.Label(f, text="Parallel conversions:").grid(row=5, column=0, sticky="w", pady=(10, 0))
            ttk.Spinbox(f, from_=1, to=16, width=4, textvariable=self.v_threads).grid(
                row=5, column=1, sticky="w", pady=(10, 0))
            self.v_avif_mode = tk.StringVar(value=app.settings["avif_mode"])
            ttk.Label(f, text="AVIF quality (the quality setting is the WebP quality):").grid(
                row=6, column=0, columnspan=3, sticky="w", pady=(10, 0))
            ttk.Radiobutton(f, text="Match WebP – AVIF quality chosen per image so the AVIF is 0–10 % "
                                    "smaller than the WebP\n(up to 2 AVIF encodes per size: slower)",
                            value="match", variable=self.v_avif_mode).grid(
                row=7, column=0, columnspan=3, sticky="w", padx=(12, 0), pady=(2, 0))
            ttk.Radiobutton(f, text="Simple – the same quality number for WebP and AVIF",
                            value="simple", variable=self.v_avif_mode).grid(
                row=8, column=0, columnspan=3, sticky="w", padx=(12, 0), pady=(2, 0))
            bt = ttk.Frame(f)
            bt.grid(row=9, column=0, columnspan=3, sticky="e", pady=(14, 0))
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
                self.lbl.config(text="Not found – not required for JPG/PNG/WebP/AVIF/TIFF/BMP/GIF."
                                if not self.v_path.get().strip() else "That file does not exist.")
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
            if self.v_avif_mode.get() in AVIF_MODES:
                self.app.settings["avif_mode"] = self.v_avif_mode.get()
            self.app.show_avif_mode()
            save_settings(self.app.settings)
            self.app.reprobe_errors()  # rows that failed only for lack of ImageMagick get another try
            self.destroy()

    def ask_overwrite(parent, path: Path, index: int, count: int) -> str:
        """Modal question for one existing file: 'overwrite' | 'all' | 'cancel'."""
        d = tk.Toplevel(parent)
        d.title("File already exists")
        d.transient(parent)
        d.resizable(False, False)
        answer = {"v": "cancel"}

        def pick(v):
            answer["v"] = v
            d.destroy()

        f = ttk.Frame(d, padding=14)
        f.pack()
        head = f"“{path.name}” already exists in:" + (f"   ({index} of {count})" if count > 1 else "")
        ttk.Label(f, text=head).pack(anchor="w")
        ttk.Label(f, text=str(path.parent), foreground="#555").pack(anchor="w", pady=(2, 8))
        ttk.Label(f, text="Replace it? Cancel stops before anything is converted.").pack(anchor="w")
        bt = ttk.Frame(f)
        bt.pack(anchor="e", pady=(12, 0))
        ttk.Button(bt, text="Overwrite", command=lambda: pick("overwrite")).pack(side="left")
        b_all = ttk.Button(bt, text="Overwrite all", command=lambda: pick("all"))
        b_all.pack(side="left", padx=6)
        b_cancel = ttk.Button(bt, text="Cancel", command=lambda: pick("cancel"))
        b_cancel.pack(side="left")
        d.protocol("WM_DELETE_WINDOW", lambda: pick("cancel"))
        d.bind("<Escape>", lambda e: pick("cancel"))
        d.bind("<Return>", lambda e: d.focus_get().invoke() if hasattr(d.focus_get(), "invoke") else None)
        d.update_idletasks()  # centre on the main window (may be on a monitor with negative coordinates)
        x = parent.winfo_rootx() + (parent.winfo_width() - d.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - d.winfo_reqheight()) // 3
        d.geometry(f"+{x}+{y}")
        b_cancel.focus_set()
        d.grab_set()
        parent.wait_window(d)
        return answer["v"]

    class App(tk.Tk):
        COLS = ("dims", "type", "plan", "result")

        def __init__(self):
            super().__init__()
            self.title(f"{APP_NAME} – {APP_LONG_NAME}")
            self.geometry("960x640")
            self.minsize(800, 500)
            self.settings = load_settings()
            self.sources: dict[str, Source] = {}
            self.q: queue.Queue = queue.Queue()
            self.cancel = threading.Event()
            self.running = False
            self.batch_mode = ""   # AVIF mode of the running (or last) conversion
            self.closed = False
            self.done_count = 0
            self.total = 0
            self.drops: queue.Queue = queue.Queue()
            self._build()
            self.protocol("WM_DELETE_WINDOW", self.on_close)
            if enable_file_drop(self, self.drops.put):
                self.lbl_drop.config(text="or drag image files / folders onto this window")
                self.empty_text = "Add or drop images to begin."
                self.status.config(text=self.empty_text)
                self.after(150, self._drop_poll)
            self._fit_window()  # after the drop hint is set, so its width is counted

        def _drop_poll(self):
            # dropped paths are queued by the window procedure and added from here
            if self.grab_current() is None:  # not while a dialog (Settings, overwrite question) is open
                try:
                    while True:
                        self.add_dropped(self.drops.get_nowait())
                except queue.Empty:
                    pass
            self.after(150, self._drop_poll)

        def add_dropped(self, paths):
            # ImageMagick formats are always taken: without ImageMagick their row says how to enable it
            ok = NATIVE_EXTS | MAGICK_EXTS
            files, ignored, bad_dirs = [], 0, 0
            for p in map(Path, paths):
                if p.is_dir():
                    try:
                        files += sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in ok)
                    except OSError:
                        bad_dirs += 1
                elif p.suffix.lower() in ok:
                    files.append(p)
                else:
                    ignored += 1
            added = self.add_paths(files) if files else 0
            msg = f"{len(self.sources)} image(s) in list."
            if not added:
                msg = "No new images in what was dropped. " + msg
            if ignored:
                msg += f" {ignored} dropped item(s) skipped (not a supported image)."
            if bad_dirs:
                msg += f" {bad_dirs} folder(s) could not be opened."
            self.status.config(text=msg)
            return added

        def _fit_window(self):
            """Make the window wide enough for the option rows; at 150 % display scaling the
            text grows but the default pixel size does not."""
            self.update_idletasks()
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            need_w = max(self.opt.winfo_reqwidth(), self.bar.winfo_reqwidth()) + 40
            w = min(max(960, need_w, self.winfo_reqwidth()), sw - 40)
            h = min(max(640, self.winfo_reqheight()), sh - 80)
            self.geometry(f"{w}x{h}")
            self.minsize(min(max(800, need_w), sw - 40), min(500, sh - 80))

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
            self.v_sizes = {k: tk.BooleanVar(value=k in s["sizes"]) for k in PRESET_KEYS}
            self.v_width = tk.StringVar(value=str(s["custom_width"]))
            self.v_suffix = tk.BooleanVar(value=s["suffix"])
            self.v_out = tk.StringVar(value=s["out_dir"])

            root = ttk.Frame(self, padding=10)
            root.pack(fill="both", expand=True)
            root.columnconfigure(0, weight=1)
            root.rowconfigure(1, weight=1)

            bar = self.bar = ttk.Frame(root)
            bar.grid(row=0, column=0, sticky="we", pady=(0, 6))
            ttk.Button(bar, text="Add files…", command=self.add_files).pack(side="left")
            ttk.Button(bar, text="Add folder…", command=self.add_folder).pack(side="left", padx=6)
            ttk.Button(bar, text="Remove", command=self.remove_selected).pack(side="left")
            ttk.Button(bar, text="Clear", command=self.clear).pack(side="left", padx=6)
            self.lbl_drop = ttk.Label(bar, text="", foreground="#666")
            self.lbl_drop.pack(side="left", padx=8)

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
            # the result text is the longest ("WEBP 342 KB · AVIF 328 KB (q70) (−82% vs 1.8 MB)");
            # it gets the room, and the extra width when the window is enlarged
            self.tree.column("#0", width=190, stretch=False)
            self.tree.column("dims", width=80, anchor="center", stretch=False)
            self.tree.column("type", width=50, anchor="center", stretch=False)
            self.tree.column("plan", width=250, stretch=False)
            self.tree.column("result", width=340, stretch=True)
            self.tree.tag_configure("skip", foreground="#777")
            self.tree.tag_configure("error", foreground="#b00020")
            self.tree.tag_configure("done", foreground="#0a7a2f")
            self.tree.tag_configure("warn", foreground="#b35c00")
            vs = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
            self.tree.configure(yscrollcommand=vs.set)
            self.tree.grid(row=0, column=0, sticky="nsew")
            vs.grid(row=0, column=1, sticky="ns")
            self.tree.bind("<Delete>", lambda e: self.remove_selected())

            opt = self.opt = ttk.Frame(root)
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
            ttk.Radiobutton(f2, text=f"Standard ({QUALITY_STANDARD})", value="standard",
                            variable=self.v_qc).pack(side="left")
            ttk.Radiobutton(f2, text=f"High ({QUALITY_HIGH})", value="high",
                            variable=self.v_qc).pack(side="left", padx=(12, 0))
            ttk.Radiobutton(f2, text=f"Very high ({QUALITY_VERY_HIGH})", value="very",
                            variable=self.v_qc).pack(side="left", padx=12)
            ttk.Radiobutton(f2, text="Custom", value="custom", variable=self.v_qc).pack(side="left")
            self.sp_q = ttk.Spinbox(f2, from_=1, to=100, width=4, textvariable=self.v_qcustom)
            self.sp_q.pack(side="left", padx=4)
            self.lbl_avif_mode = ttk.Label(f2, text="", foreground="#666")
            self.lbl_avif_mode.pack(side="left", padx=8)
            self.show_avif_mode()

            ttk.Label(opt, text="Sizes").grid(row=2, column=0, sticky="w")
            f3 = ttk.Frame(opt)
            f3.grid(row=2, column=1, sticky="w", pady=2)
            for i, (key, label, _) in enumerate(PRESETS):
                ttk.Checkbutton(f3, text=label, variable=self.v_sizes[key]).pack(
                    side="left", padx=(0 if i == 0 else 10, 0))
            self.sp_w = ttk.Spinbox(f3, from_=16, to=20000, width=7, textvariable=self.v_width)
            self.lbl_px = ttk.Label(f3, text="px")
            if CUSTOM_KEY:  # the width field belongs to the Custom checkbox (if PRESETS has one)
                self.sp_w.pack(side="left", padx=4)
                self.lbl_px.pack(side="left")

            ttk.Label(opt, text="File names").grid(row=3, column=0, sticky="w", padx=(0, 12))
            f5 = ttk.Frame(opt)
            f5.grid(row=3, column=1, sticky="w", pady=2)
            self.chk_suffix = ttk.Checkbutton(f5, text="Add the width to the name (photo-1200.webp)",
                                              variable=self.v_suffix)
            self.chk_suffix.pack(side="left")
            self.lbl_suffix = ttk.Label(f5, text="", foreground="#666")
            self.lbl_suffix.pack(side="left", padx=8)

            ttk.Label(opt, text="Output folder").grid(row=4, column=0, sticky="w")
            f4 = ttk.Frame(opt)
            f4.grid(row=4, column=1, sticky="we", pady=2)
            f4.columnconfigure(0, weight=1)
            ttk.Entry(f4, textvariable=self.v_out).grid(row=0, column=0, sticky="we")
            ttk.Button(f4, text="Browse…", command=self.browse_out).grid(row=0, column=1, padx=(6, 0))
            ttk.Label(opt, text="(empty = an “output” folder next to each image)",
                      foreground="#666").grid(row=5, column=1, sticky="w")

            bot = ttk.Frame(root)
            bot.grid(row=3, column=0, sticky="we", pady=(10, 0))
            bot.columnconfigure(1, weight=1)
            self.btn = ttk.Button(bot, text="Convert", command=self.start, width=12)
            self.btn.grid(row=0, column=0)
            self.prog = ttk.Progressbar(bot, mode="determinate")
            self.prog.grid(row=0, column=1, sticky="we", padx=10)
            self.empty_text = "Add images to begin."
            self.status = ttk.Label(root, text=self.empty_text)
            self.status.grid(row=4, column=0, sticky="w", pady=(6, 0))

            for v in (self.v_webp, self.v_avif, self.v_width, self.v_qc, *self.v_sizes.values()):
                v.trace_add("write", lambda *a: self.on_option_change())
            self.on_option_change()

        # ---- option helpers
        def custom_ticked(self) -> bool:
            return bool(CUSTOM_KEY) and bool(self.v_sizes[CUSTOM_KEY].get())

        def custom_width(self) -> int | None:
            try:
                w = int(self.v_width.get())
                return w if 16 <= w <= 20000 else None
            except ValueError:
                return None

        def target_sizes(self) -> list[int | None]:
            """Ticked widths (None = original), without duplicates; an invalid custom width is left out."""
            out: list[int | None] = []
            for key, _, val in PRESETS:
                if self.v_sizes[key].get():
                    w = self.custom_width() if val == "custom" else val
                    if (w is not None or val is None) and w not in out:
                        out.append(w)  # type: ignore[arg-type]
            return out

        def use_suffix(self) -> bool:
            # several sizes of one image need distinct names, so the width is always added then
            return bool(self.v_suffix.get()) or len(self.target_sizes()) > 1

        def quality(self) -> int:
            c = self.v_qc.get()
            if c == "standard":
                return QUALITY_STANDARD
            if c == "high":
                return QUALITY_HIGH
            if c == "very":
                return QUALITY_VERY_HIGH
            try:
                return max(1, min(100, int(self.v_qcustom.get())))
            except ValueError:
                return QUALITY_HIGH

        def show_avif_mode(self):
            mode = self.settings["avif_mode"]
            txt = "AVIF: same number (simple mode)" if mode == "simple" else "AVIF: aims at 0–10 % below the WebP"
            if self.running and mode != self.batch_mode:
                txt += " – from the next conversion"
            self.lbl_avif_mode.config(text=txt)
            self.lbl_avif_mode.state(["!disabled"] if self.v_avif.get() else ["disabled"])  # grey without AVIF

        def formats(self) -> list[str]:
            return [e for e, v in (("webp", self.v_webp), ("avif", self.v_avif)) if v.get()]

        def magick(self) -> str:
            return find_magick(self.settings["magick_path"])

        def on_option_change(self):
            st = "normal" if self.custom_ticked() else "disabled"
            self.sp_w.config(state=st)
            self.lbl_px.config(state=st)
            self.sp_q.config(state="normal" if self.v_qc.get() == "custom" else "disabled")
            several = len(self.target_sizes()) > 1
            self.lbl_suffix.config(text="– always added when several sizes are ticked" if several else "")
            self.show_avif_mode()
            self.refresh_plans()

        def refresh_plans(self, only=None):
            if self.running:
                return
            tw, fm = self.target_sizes(), self.formats()
            for iid, src in self.sources.items():
                if only is not None and iid not in only:
                    continue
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
                self.tree.insert("", "end", iid=key, text=src.path.name, values=(*self._dims_type(src), "", ""))
                added += 1
            self.refresh_plans()
            self.status.config(text=f"{len(self.sources)} image(s) in list.")
            return added

        @staticmethod
        def _dims_type(src: Source) -> tuple[str, str]:
            dims = f"{src.width} × {src.height}" if src.width else "–"
            return dims, (src.fmt or "?").replace("JPEG", "JPG")

        def reprobe_all(self):
            """Read every listed file's header again, so sizes and names match the file as it is now."""
            magick = self.magick()
            for iid, old in list(self.sources.items()):
                if not old.error and _stat_sig(old.path) == (old.size, old.mtime):
                    continue  # unchanged since it was read
                new = probe(old.path, magick)
                dims, typ = self._dims_type(new)
                self.tree.set(iid, "dims", dims)
                self.tree.set(iid, "type", typ)
                self.sources[iid] = new
            self.refresh_plans()

        def reprobe_errors(self):
            """Look again at rows that failed (e.g. 'Needs ImageMagick' before it was configured)."""
            if self.running:
                return
            magick = self.magick()
            for iid, old in list(self.sources.items()):
                if old.error:
                    new = probe(old.path, magick)
                    self.sources[iid] = new
                    dims, typ = self._dims_type(new)
                    self.tree.set(iid, "dims", dims)
                    self.tree.set(iid, "type", typ)
            self.refresh_plans()

        def add_files(self):
            exts = " ".join(f"*{e}" for e in sorted(NATIVE_EXTS | (MAGICK_EXTS if self.magick() else set())))
            paths = filedialog.askopenfilenames(
                title="Select images", filetypes=[("Images", exts), ("All files", "*.*")])
            if paths:
                self.add_paths(paths)

        def image_exts(self) -> set[str]:
            return NATIVE_EXTS | (MAGICK_EXTS if self.magick() else set())

        def add_folder(self):
            d = filedialog.askdirectory(title="Select a folder of images")
            if not d:
                return
            ok = self.image_exts()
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
            self.status.config(text=self.empty_text)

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
            fm, tw, suffix = self.formats(), self.target_sizes(), self.use_suffix()
            if self.custom_ticked() and self.custom_width() is None:
                messagebox.showwarning(APP_NAME, "Enter a valid custom width (16 to 20000 px).")
                return
            if not tw:
                messagebox.showwarning(APP_NAME, "Tick at least one size.")
                return
            outdir = self.v_out.get().strip()
            self.reprobe_all()  # files may have changed since they were added: names depend on the width
            jobs = []
            for iid, src in self.sources.items():
                plan = make_plan(src, fm, tw, suffix)
                if plan.action == "convert":
                    od = Path(outdir) if outdir else src.path.parent / "output"
                    jobs.append((iid, src, plan, od))
            if not jobs:
                messagebox.showinfo(APP_NAME, "Nothing to convert. Add images and select at least one output "
                                              "format (WebP/AVIF files only need a resize size).")
                return
            # existing files are only replaced if the user says so, one by one or all at once
            protected = list(self.sources)
            conflicts = find_conflicts([(s, p, od) for _, s, p, od in jobs], protected)
            for i, path in enumerate(conflicts, 1):
                ans = ask_overwrite(self, path, i, len(conflicts))
                if self.closed:  # the main window was closed while the question was shown
                    return
                if ans == "cancel":
                    self.status.config(text="Cancelled – nothing was converted.")
                    return
                if ans == "all":
                    break
            quality, magick = self.quality(), self.magick()
            for iid, *_ in jobs:
                self.tree.set(iid, "result", "waiting…")
            self.cancel.clear()
            self.running = True
            self.done_count, self.total = 0, len(jobs)
            self.prog.config(maximum=self.total, value=0)
            self.btn.config(text="Cancel")
            self.status.config(text=f"Converting 0 / {self.total}…")
            self.stats = {"done": 0, "skipped": 0, "error": 0, "cancelled": 0}
            self.pending = {iid for iid, *_ in jobs}
            self.batch = set(self.sources)  # rows present when the batch started
            self.fatal = ""
            self.batch_mode = self.settings["avif_mode"]  # a change in Settings applies to the next run
            self.worker = threading.Thread(
                target=self._worker, daemon=True,
                args=(jobs, quality, magick, protected, conflicts, self.settings["threads"],
                      self.batch_mode))
            self.worker.start()
            self.after(100, self._poll)

        def _worker(self, jobs, quality, magick, protected, approved, threads, avif_mode):
            try:
                # no file of the list may be overwritten, whatever the output folder is; other
                # existing files only if approved above (anything new since then gets a number)
                claims = PathClaims(protected=protected, approved=approved)
                reserve_names(claims, [(src, plan, od) for _, src, plan, od in jobs])
                new_dirs = {od for *_, od in jobs if not od.exists()}  # removed again if left empty

                def one(job):
                    iid, src, plan, od = job
                    return convert_file(src, plan, od, quality, claims, magick, self.cancel, avif_mode)

                with ThreadPoolExecutor(max_workers=max(1, int(threads))) as ex:
                    futures = {ex.submit(one, j): j[0] for j in jobs}
                    for fut in as_completed(futures):
                        try:
                            res = fut.result()
                        except Exception as e:  # never let one file stop the batch
                            res = Result("error", message=f"{type(e).__name__}: {e}")
                        self.q.put((futures[fut], res))
                for od in new_dirs:  # e.g. cancelled before anything was written there
                    try:
                        od.rmdir()  # only succeeds if empty
                    except OSError:
                        pass
            except Exception as e:
                self.fatal = f"{type(e).__name__}: {e}"
            finally:
                self.q.put(None)  # always tell the window we are finished, or it would wait forever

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
                    self.pending.discard(iid)
                    if res.status == "done":
                        src = self.sources[iid]
                        widths = list(dict.fromkeys(w for *_, w in res.outputs))
                        if len(widths) == 1:
                            txt = "  ·  ".join(
                                f"{e.upper()} {fmt_size(sz)}"
                                + (f" (q{res.avif_quality[w]})" if e == "avif" and w in res.avif_quality else "")
                                for e, _, sz, w in res.outputs)
                        else:
                            total = sum(sz for _, _, sz, _ in res.outputs)
                            txt = (f"{len(res.outputs)} files, {'/'.join(map(str, widths))} px, "
                                   f"{fmt_size(total)} in all")
                        # compared with the source: the smallest file of the largest size
                        best = min(sz for _, _, sz, w in res.outputs if w == max(widths))
                        tag = "done"
                        if src.size:
                            change = (best - src.size) * 100 / src.size
                            if best >= src.size:
                                txt += f"  (+{change:.0f}% – LARGER than the {fmt_size(src.size)} source)"
                                tag = "warn"
                            else:
                                txt += f"  (−{-change:.0f}% vs {fmt_size(src.size)})"
                        # also against the WebP encoded only for comparison (AVIF alone, match mode)
                        avif_big = avif_vs_webp(res.outputs, res.webp_size)
                        if avif_big is not None:
                            txt += f"  · AVIF {f'+{avif_big:.0f}' if avif_big >= 0.5 else '+<1'}% vs WebP"
                            if tag == "done" and self.batch_mode != "simple":  # expected in simple mode
                                tag = "warn"
                        self.tree.set(iid, "result", txt)
                        self.tree.item(iid, tags=(tag,))
                    else:
                        self.tree.set(iid, "result", res.message)
                        self.tree.item(iid, tags=("error" if res.status == "error" else "skip",))
                    self.prog["value"] = self.done_count
                    self.status.config(text=f"Converting {self.done_count} / {self.total}…")
            except queue.Empty:
                pass
            if finished:
                self.running = False
                self.show_avif_mode()  # drop "from the next conversion"
                self.btn.config(text="Convert", state="normal")
                # rows added while converting got no plan yet (results of this batch keep theirs)
                self.refresh_plans(only=set(self.sources) - self.batch)
                for iid in self.pending:  # only left over if the worker itself failed
                    self.tree.set(iid, "result", "not processed")
                    self.tree.item(iid, tags=("error",))
                st = self.stats
                self.status.config(
                    text=f"Finished: {st['done']} converted, {st['error']} failed"
                         + (f", {st['cancelled']} cancelled" if st["cancelled"] else "") + "."
                         + (f" Stopped early: {self.fatal}" if self.fatal else ""))
            else:
                self.after(100, self._poll)

        # ---- misc
        def about(self):
            messagebox.showinfo(
                f"About {APP_NAME}",
                f"{APP_NAME} {APP_VERSION}\n{APP_LONG_NAME}\n\n{COPYRIGHT}\n\nConverts images to WebP and AVIF for the web.")

        def on_close(self):
            if self.running:
                if not messagebox.askyesno(APP_NAME, "A conversion is still running. Stop it and quit?"):
                    return
                self.cancel.set()
                self.worker.join(timeout=20)  # files being written finish cleanly, the rest are skipped
            self.closed = True
            s = self.settings
            s.update(webp=self.v_webp.get(), avif=self.v_avif.get(), quality_choice=self.v_qc.get(),
                     sizes=[k for k in PRESET_KEYS if self.v_sizes[k].get()],
                     suffix=bool(self.v_suffix.get()), out_dir=self.v_out.get().strip())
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
        plan = make_plan(src, ["webp", "avif"], [1200, 800], suffix=True)
        res = convert_file(src, plan, d / "o", QUALITY_HIGH, PathClaims())  # AVIF matched to WebP
        simple = convert_file(src, plan, d / "s", QUALITY_HIGH, PathClaims(), avif_mode="simple")
        ok = (res.status == "done" and len(res.outputs) == 4
              and all(Image.open(p).width == w and p.stem.endswith(f"-{w}") for _, p, _, w in res.outputs)
              and sorted(res.avif_quality) == [800, 1200]
              and simple.status == "done" and simple.avif_quality == {1200: QUALITY_HIGH, 800: QUALITY_HIGH})
        msg = (f"{'OK' if ok else 'FAIL'} {res.status} {[(p.name, s) for _, p, s, _ in res.outputs]} "
               f"AVIF quality {res.avif_quality}, simple {simple.status} {res.message}{simple.message}")
        shutil.rmtree(d, ignore_errors=True)
    except Exception as e:
        ok, msg = False, f"FAIL {type(e).__name__}: {e}"
    Path(report).write_text(msg, encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        sys.exit(selftest(sys.argv[2]))
    run_gui()
