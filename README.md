# wwwimco – World Wide Web Image Converter

© Gérard Kieffer

Converts images to **WebP** and **AVIF** for web sites. Batch, optional resize, size presets.

## Run
- `dist\wwwimco.exe` (after running `build.bat`), or `python wwwimco.py`.
- The EXE is self-contained: WebP and AVIF encoding are built in (Pillow). Nothing else to install.

## Use
1. **Add files / Add folder** (Delete key or *Remove* drops rows).
2. Pick formats (WebP, AVIF), quality (High 80 / Very high 85 / Custom) and a size:
   Original, Featured image 1200 px, Full article width 800 px, Full page width 1920 px, or a custom width.
3. **Convert**. Results go to an `output` folder next to each image, or to the folder you choose.

Rules
- The quality number is on the WebP scale. For AVIF it is mapped (`AVIF_QUALITY_MAP` in `wwwimco.py`, e.g. 70→50, 80→60, 90→78) so the AVIF comes out roughly 10 % smaller than the WebP for settings 60–90 (calibrated on one test image; other images vary).
- Images are never enlarged: if an image is already smaller than the chosen width it is kept at its size (shown in the *Plan* column).
- Files that are already WebP/AVIF are only resized (same format); if no resize is needed they are skipped.
- Animated images are skipped. EXIF rotation is applied, colour profile and transparency are kept, other metadata is removed.
- Source files are never overwritten (if an output would collide with the source, `-resized` is added).

## Settings (File ▸ Settings)
- *ImageMagick path* – **optional**. Only used to read formats Pillow cannot (HEIC, PSD, JPEG 2000, JPEG XL, ICO, SVG). Auto-detected from: the chosen path, a `magick.exe` next to the EXE, then PATH.
- *Parallel conversions* – number of images converted at once.

Settings are stored in `%APPDATA%\wwwimco\settings.json`.

## License
MIT – see [LICENSE](LICENSE). Uses [Pillow](https://python-pillow.org/) (HPND license).

## Change presets
Edit the `PRESETS` list and `QUALITY_HIGH` / `QUALITY_VERY_HIGH` at the top of `wwwimco.py`, then rebuild.
