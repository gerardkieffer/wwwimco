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
  `reserve_names()` reserves every planned name in list order before the threads start,
  so two images with the same stem get the same names as `find_conflicts()` asked about,
  whichever finishes first.
- `find_conflicts()` lists existing files before converting (GUI asks
  Overwrite / Overwrite all / Cancel); the approved list goes to `PathClaims`.
- `convert_file()` writes every size/format to `.name.part` and `_commit()` moves
  them all into place at once, renaming replaced files to `.name.N.bak` and
  restoring them if any step fails.
- `convert_file(..., avif_mode)` encodes in memory (`_encode`), then writes the chosen bytes
  to the `.part` files. The user's quality is the WebP quality. `avif_mode="match"`
  (default): `match_avif()` searches the AVIF quality per output width, see below;
  `"simple"`: same number for both. `Result.avif_quality` holds width → AVIF quality used,
  `Result.webp_size` width → WebP bytes, also for a reference WebP that was not written
  (so the GUI can flag an AVIF larger than the WebP when only AVIF is ticked).
- `enable_file_drop()` adds Explorer drag and drop with the Win32 file-drop API
  (ctypes, chains the Tk top-level window procedure, queues paths; the GUI polls
  the queue every 150 ms and ignores it while a dialog has the grab).
- `wwwimco.exe --selftest <report.txt>` converts a generated image to WebP + AVIF
  at 1200 and 800 px with the suffix, in both AVIF modes, and writes `OK …` / `FAIL …`.
  Used to check a frozen EXE, which has no console.

## AVIF quality matching (1.2.0)
Until 1.1.2 a fixed table (`AVIF_QUALITY_MAP`, calibrated on one graphic and one photo)
mapped the WebP quality to an AVIF quality. A user report showed why that cannot
work: at WebP q80 / AVIF q65, a hazy landscape
(commons.wikimedia.org `Landscape_photo.JPG`) got an AVIF 89 % *larger* than its WebP,
while a detailed photo (`Animal_Portrait.jpg`) got one 13 % smaller. ImageMagick
(libheif + libwebp) shows the same pattern, so it is the content, not Pillow.

Goal set by the user: per image, at most 2 AVIF encodes, AVIF 0–10 % smaller than the
WebP; the quality number is the WebP quality; a *Simple* mode applies the number to
both formats; no table.

`match_avif()`: try 1 at `q − AVIF_FIRST_OFFSET` (8); if outside 0.90–1.00 × WebP,
try 2 at `q1 + (ln 0.95 − ln r1) / (0.03 + 0.02·|ln r1|)` where `r1` = try-1 AVIF/WebP.
Keep the highest-quality try inside the range, else the closest one (log distance),
except when every try is above `AVIF_GIVE_UP` (1.10) × WebP: then keep the
highest-quality try. Reason: on small outputs AVIF's fixed overhead keeps it above the
WebP at any quality. Measured at WebP q75/q85, try 1 → try 2 (AVIF/WebP): deer at 48 px
4.55 → 3.95 (q67 → q41), 96 px 2.43 → 1.90, 150 px 1.85 → 1.30; landscape at 48 px
2.01 → 1.57. From 250 px (deer) or 96 px (landscape) try 2 lands at 0.93–1.04, so the
rule only affects outputs that cannot get near the WebP.

How the constants were chosen: size curves measured (WebP q50…95 `method=6`, every
AVIF q0…100 `speed=6`) for 11 images: the two photos above (copies of 1600×2000 and
2000×1500) at full size, 1200, 800 and 400 px, a synthetic graphic (gradient, colour
blocks, text) at 1600 and 800 px, and a noise image. Then every strategy was simulated
on the cached curves. Findings:
- the AVIF quality giving 0.90–1.00 × WebP at WebP q80: deer 66–69, hazy landscape
  49–54 (40–44 at 400 px), noise 70–77, the graphic 94–100 (at 1600 px even AVIF q100
  stays far below the WebP);
- ln(size)/quality slope varies 0.005–0.11 between images and quality levels; WebP
  bits per pixel does not predict the right AVIF quality (graphic and deer have similar
  bpp, opposite corrections);
- with a fixed slope (best: offset 8, slope 0.035) 44 % of cases land in the range and
  the full-size landscape overshoots to 0.36–0.58 × WebP; a slope growing with the
  first miss (`0.03 + 0.02·|ln r1|`) gives 53 % in range, a lower mean miss, landscape
  0.68–0.98, the deer always in range; the landscape at 400 px then ends 11–35 %
  *above* the WebP for WebP q55–85 (was 8–18 %), the graphic stays far below.

So: photos with ordinary detail land in the range; very smooth or flat images may not.
The orange `AVIF +N% vs WebP` flag remains for the cases that end above the WebP
(compared with the reference WebP too when only AVIF is ticked). In Simple mode the
text is shown but the row is not turned orange, since a larger AVIF is normal there.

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
- **1.2.0 AVIF matching** (Linux container, Pillow 13.0.0, libwebp 1.6.0, libavif 1.4.2;
  25 checks): self-test; 1 WebP + at most 2 AVIF encodes per output (encode calls
  counted); written sizes equal file sizes; Simple mode uses the same number with one
  encode each; AVIF-only output in Match mode encodes a reference WebP and does not
  write it, in Simple mode encodes no WebP; WebP-only encodes no AVIF; several sizes
  get their own AVIF quality; already-AVIF/WebP inputs resized; cancel between the two
  AVIF tries and an AVIF failure on the second try leave no files and keep the old
  one; `match_avif` clamps at q0 and q100; `avif_mode` sanitising (missing, bogus,
  non-string).
- **1.2.0 on Windows** (Python 3.14.7, Pillow 13.0.0): the three earlier engine scripts
  and `--selftest` pass. A GUI script checks:
  - the hint next to Quality in both modes;
  - the Settings radios (start at Match, Save stores `simple` and updates the hint);
  - `(q70)` in the Result column in Match mode and `(q80)` in Simple mode;
  - that `avif_mode` is kept on close and that the window still fits the options row.

  Screenshots of the main window and Settings were checked. `match_avif` was run on the
  full-size `Landscape_photo.jpg` (3264×2448) and `Animal_Portrait.jpg` (3456×4320) at
  WebP 75/80/85, original and 1200 px. 8 of 12 land in the range; the others end at
  0.864–0.884 or 1.002 × WebP.
- **1.2.0 review fixes** (19 engine checks, GUI script extended):
  - the `AVIF_GIVE_UP` rule on real thumbnails (48/96/150 px keep try 1; 400 px still matched) and with faked encoders (all tries above 1.10, one at 1.05, both far below);
  - `avif_vs_webp` with reference WebP sizes; `Result.webp_size` for AVIF-only output (reference not written) and equal to the written WebP otherwise;
  - name reservations: two same-stem sources where the second finishes first still get `photo.webp` / `photo-1.webp` in list order, matching `find_conflicts`; a file created after reserving is not overwritten; unreserved names and other sources behave as before;
  - GUI: the hint greyed without AVIF; "from the next conversion" while a run uses another mode, removed when it ends; Simple mode shows `AVIF +N% vs WebP` without turning the row orange; AVIF-only thumbnail flagged orange against the reference WebP; the result text fits the wider Result column at the default window size; window width at ×1/×1.5/×2 scaling.
- **Not tested**:
  - a real mouse drag from Explorer;
  - drops into an elevated (administrator) instance;
  - real (not simulated) 150 %/200 % Windows scaling;
  - the dialog position on a monitor with negative coordinates;
  - conversion of a real HEIC/PSD through ImageMagick (only the "could not read" path was exercised).

## Pitfalls met
- Pillow stores save options on the image object (`encoderinfo`): never save the
  **same** `Image` from several threads at once (it silently mixes up qualities).
  The app saves one image per thread; test scripts must use `im.copy()`. Saving the
  same image several times in a row in one thread is fine: `save()` restores the
  previous `encoderinfo` afterwards.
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
   Build with a Python that has Pillow 13.0.0 (libwebp 1.6.0, libavif 1.4.2), on which the
   AVIF constants were tuned. `build.bat` upgrades Pillow to the newest version: after an
   upgrade, re-measure AVIF/WebP ratios before releasing, since a new encoder can shift them.
3. Commit, push, `gh release create vX.Y.Z dist/wwwimco.exe --target main --title "wwwimco X.Y.Z" --notes-file notes.md`.
