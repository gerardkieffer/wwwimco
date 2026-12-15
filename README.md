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
- Animated GIF/WebP/AVIF/PNG are skipped. Ordinary camera JPEGs (MPO) and multi-page TIFFs are converted (first page). EXIF rotation is applied (sizes and the resize target use the rotated image), the RGB colour profile and transparency are kept, other metadata is removed.
- Nothing is overwritten: if an output name is already taken (by one of your listed images, or a file already in the output folder) a number is added (`photo-1.webp`). Tick *Overwrite existing files* in Settings to replace earlier results instead; your listed source images are still never touched.
- Files are written under a temporary name and renamed when complete, so a failed or interrupted conversion leaves no partial files. If one format of an image fails, none of its outputs are kept.
- If a converted file ends up *larger* than its source, the row turns orange and shows `+N% – LARGER`.

## Settings (File ▸ Settings)
- *ImageMagick path* – **optional**. Only used to read formats Pillow cannot (HEIC, PSD, JPEG 2000, JPEG XL, ICO, SVG). Used from: the path chosen here, otherwise `magick.exe` on PATH. A `magick.exe` next to the EXE is offered in Settings (*Use it*) but never run automatically. Rows that failed with "Needs ImageMagick" are re-checked when you save.
- *Parallel conversions* – number of images converted at once.
- *Overwrite existing files* – see above (off by default).

Settings are stored in `%APPDATA%\wwwimco\settings.json`.

## License
MIT – see [LICENSE](LICENSE). Uses [Pillow](https://python-pillow.org/) (HPND license).

## Change presets
Edit the `PRESETS` list and `QUALITY_HIGH` / `QUALITY_VERY_HIGH` at the top of `wwwimco.py`, then rebuild.
