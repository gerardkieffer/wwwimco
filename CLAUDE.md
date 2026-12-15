# wwwimco – developer notes

Usage, rules and settings are in [README.md](README.md); this file covers what the
README does not: how the code is organised, how it was tested and calibrated, and
pitfalls met during development.

## Layout
- `wwwimco.py` – the whole program: engine (top, GUI-free and importable) and the
  tkinter GUI (`run_gui()`, bottom). `APP_VERSION` near the top is shown in *About*.
- `build.bat` – `pip install --upgrade pillow pyinstaller`, then PyInstaller
  `--onefile --windowed` → `dist\wwwimco.exe` (~20 MB, not in git; attached to releases).
- Stack: Python 3.14, Pillow 13 (WebP + AVIF/libavif built in), Tk 9, Windows 11.

## Engine overview
- `probe()` reads the header (size after EXIF rotation, format, animated, mtime).
- `make_plan(src, formats, sizes, suffix)` decides convert/skip/error and the plan
  text. Several sizes force the width suffix (`photo-1200.webp`).
- `output_widths()` turns ticked sizes into distinct real widths (never enlarges;
  WebP/AVIF inputs only get sizes that shrink them).
- `PathClaims` hands out output names per batch: never a listed source, never a name
  already given out, an existing file only if `approved` (or `overwrite=True`),
  otherwise `name-1.ext`, `name-2.ext`, …
- `find_conflicts()` lists existing files before converting (GUI asks
  Overwrite / Overwrite all / Cancel); the approved list goes to `PathClaims`.
- `convert_file()` writes every size/format to `.name.part` and `_commit()` moves
  them all into place at once, renaming replaced files to `.name.N.bak` and
  restoring them if any step fails.
- `avif_quality()` maps the user's (WebP-scale) quality through `AVIF_QUALITY_MAP`.
- `enable_file_drop()` adds Explorer drag and drop with the Win32 file-drop API
  (ctypes, chains the Tk top-level window procedure, queues paths; the GUI polls
  the queue every 150 ms and ignores it while a dialog has the grab).
- `wwwimco.exe --selftest <report.txt>` converts a generated image to WebP + AVIF
  at 1200 and 800 px with the suffix and writes `OK …` / `FAIL …`. Used to check a
  frozen EXE, which has no console.

## AVIF calibration
Goal set by the user: AVIF about 10 % smaller than WebP at the same setting,
**averaged over two test images**, for settings 60–90. Both images live outside the
repo (`test.png` 1920×1080 graphic, `Isolation_shutterstock_1151581238.jpg`
5184×3456 photo; not committed, the photo is stock material).

Method: load through the app's own `_load()`, save each WebP quality 55…95
(`method=6`) and every AVIF quality 30…100 (`speed=6`) at original size, pick for
each WebP quality the AVIF quality whose mean AVIF/WebP ratio is closest to 0.90.
Result (AVIF/WebP size ratio, end-to-end through `convert_file`):

| WebP q | AVIF q | graphic | photo | mean |
|---|---|---|---|---|
| 60 | 53 | 1.040 | 0.764 | 0.902 |
| 70 | 55 | 1.019 | 0.776 | 0.897 |
| 75 | 58 | 1.014 | 0.821 | 0.918 |
| 80 | 65 | 1.007 | 0.796 | 0.901 |
| 85 | 73 | 1.064 | 0.755 | 0.910 |
| 90 | 83 | 1.151 | 0.666 | 0.909 |

AVIF sizes move in steps (several quality values give the same file), so exactly
0.90 is not always reachable. The photo resized to 1920 px gives lower ratios
(0.64–0.78). The previous table (calibrated on the graphic alone) made photo AVIFs
26–40 % smaller than WebP. Because graphics now get an AVIF larger than their WebP,
the Result column flags `AVIF +N% vs WebP` in orange.

## Tests performed
The test scripts were written during development and are **not in the repo** (they
used local paths and the two calibration images). What they covered:

- **Engine** (about 80 checks in three scripts):
  - formats: WebP/AVIF output; already-WebP/AVIF inputs resize-only or skipped; MPO and multi-page TIFF not treated as animated; animated GIF/WebP skipped;
  - sizes and rotation: EXIF-rotated sizes; resize from the real loaded width even with a stale probe; no enlarging; several sizes with dedup, suffix names and real widths;
  - names and overwriting: never overwriting listed sources; numbering; `approved` overwrite; `find_conflicts` matching the names `convert_file` uses (including two sources with the same stem);
  - colour profiles: Gray ICC dropped, RGB ICC kept;
  - failure safety: all-or-nothing writes (AVIF failure, rename failure on a locked target with rollback, cancel mid-file, KeyboardInterrupt) leaving no `.part`/`.bak` files;
  - settings: sanitising, migration from 1.0 (`preset` → `sizes`), unknown quality choice;
  - ImageMagick lookup ignoring the current folder.
- **GUI**, driven by scripts that patch `tk.Tk.mainloop`:
  - conversion and options: add/convert/rerun; the overwrite prompt (Overwrite then Cancel leaves files untouched, Overwrite + Overwrite all replaces in place); re-probe of a file changed after being added; cancel leaves no empty `output` folder; closing the window during the prompt; PRESETS without a Custom entry; Standard (75) radio and its saved setting; plans for rows added during a run;
  - drag and drop: built HDROP blocks posted as `WM_DROPFILES` to the top-level window (files, folder, unsupported file, duplicate, Unicode names, drop while a dialog is open, HEIC without ImageMagick, unreadable folder);
  - display scaling simulated with `tk scaling` ×1.5 / ×2: window widens to fit the options row and toolbar;
  - screenshots checked for the main window, the overwrite dialog and the quality row.
- **Frozen EXE**: `--selftest` after every build.
- **Not tested**:
  - a real mouse drag from Explorer;
  - drops into an elevated (administrator) instance;
  - real (not simulated) 150 %/200 % Windows scaling;
  - the dialog position on a monitor with negative coordinates;
  - conversion of a real HEIC/PSD through ImageMagick (only the "could not read" path was exercised).

## Pitfalls met
- Pillow stores save options on the image object (`encoderinfo`): never save the
  **same** `Image` from several threads at once (it silently mixes up qualities).
  The app saves one image per thread; calibration scripts must use `im.copy()`.
- The AVIF encoder re-reads `im.info["icc_profile"]` when no profile is passed:
  `_load()` pops it so a filtered (non-RGB) profile is not embedded anyway.
- `shutil.which()` on Windows searches the current folder first; `find_magick()`
  walks PATH by hand.
- Building while `dist\wwwimco.exe` is running fails (file locked): build to another
  `--distpath` and copy when the program is closed.
- `gh release create --target` needs a branch name or a full commit SHA (a short
  SHA gives HTTP 422).
- In PowerShell, `git commit -F -` with a here-string does not work as expected;
  write the message to a file and use `git commit -F <file>`.

## Release checklist
1. Bump `APP_VERSION` in `wwwimco.py`.
2. `build.bat` (or the PyInstaller line from it), then `dist\wwwimco.exe --selftest report.txt` → `OK …`.
3. Commit, push, `gh release create vX.Y.Z dist/wwwimco.exe --target main --title "wwwimco X.Y.Z" --notes-file notes.md`.
