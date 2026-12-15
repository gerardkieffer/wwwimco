# wwwimco – World Wide Web Image Converter

© Gérard Kieffer

Converts images to **WebP** and **AVIF** for web sites. Batch, optional resize, size presets.

## Run
- `dist\wwwimco.exe` (after running `build.bat`), or `python wwwimco.py`.
- The EXE is self-contained: WebP and AVIF encoding are built in (Pillow). Nothing else to install.

## Use
1. **Add files / Add folder**, or **drag files and folders from Explorer** onto the window (a folder adds the images directly in it; other files are skipped; HEIC/PSD etc. are listed and need ImageMagick). Delete key or *Remove* takes rows out of the list.
2. Pick formats (WebP, AVIF), quality (Standard 75 / High 80 / Very high 85 / Custom) and one or **several sizes**:
   Original, Featured image 1200 px, Full article 800 px, Full page 1920 px, Custom width.
   Every ticked size is written in one run.
3. *File names*: tick **Add the width to the name** to get `photo-1200.webp` instead of `photo.webp`.
   With several sizes ticked the width is always added (otherwise the files could not be told apart).
   The number is the real width of the file: an image smaller than the size is not enlarged, so a
   1000 px image with 1200 and 800 ticked gives `photo-1000.webp` and `photo-800.webp`.
4. **Convert**. Results go to an `output` folder next to each image, or to the folder you choose.

Rules
- The quality number is the **WebP** quality. AVIF's quality numbers do not line up with WebP's, and how far apart they are depends on the image (a smooth, hazy photo needs a much lower AVIF number than a detailed one; a flat graphic a higher one). So, by default, the AVIF quality is **chosen per image and per size**: the program makes up to 2 AVIF encodes, aiming at an AVIF **0–10 % smaller than the WebP** of the same size, and keeps the one in that range (or the closest). The AVIF quality used is shown in the *Result* column (`AVIF 240 KB (q68)`, single size only). Two encodes do not always reach the range: on very smooth or very flat images the AVIF can end up noticeably smaller, or larger, than intended. Small outputs (thumbnails of about 150 px and less) cannot get below the WebP at any AVIF quality; then the AVIF keeps the higher quality instead of being degraded for a few bytes. When an image's AVIF comes out larger than its WebP, the row turns orange and shows `AVIF +N% vs WebP`. In this mode a WebP is always encoded as the reference, also when only AVIF is ticked (it is then not written, but still used for that comparison). Switch to *Simple* mode in Settings to use the same number for both formats.
- Images are never enlarged: if an image is already smaller than a chosen width it is kept at its size (shown in the *Plan* column). Sizes that would give the same width are written once.
- Files that are already WebP/AVIF are only resized (same format), to the ticked sizes that make them smaller; if none does, they are skipped.
- Animated GIF/WebP/AVIF/PNG are skipped. Ordinary camera JPEGs (MPO) and multi-page TIFFs are converted (first page). EXIF rotation is applied (sizes and the resize target use the rotated image), the RGB colour profile and transparency are kept, other metadata is removed.
- Existing files: before converting, every output file that already exists is listed one by one with **Overwrite / Overwrite all / Cancel**. *Cancel* stops before anything is converted.
- Your listed source images are never overwritten: an output that would land on one gets a number (`photo-1.webp`), as does a second image with the same name going to the same folder. A file that appears in the output folder after you answered is not replaced either; it also gets a number.
- All outputs of an image (every size and format) are written under temporary names and only moved into place once all of them succeeded; files being replaced are kept aside until then. A failed or cancelled image (or one whose old file is locked by another program) leaves no partial files and keeps the files it was going to replace.
- Files changed on disk after being added to the list are read again when you press *Convert*.
- If a converted file ends up *larger* than its source, the row turns orange and shows `+N% – LARGER` (with several sizes, the largest size is compared).

## Settings (File ▸ Settings)
- *ImageMagick path* – **optional**. Only used to read formats Pillow cannot (HEIC, PSD, JPEG 2000, JPEG XL, ICO, SVG). Used from: the path chosen here, otherwise `magick.exe` on PATH. A `magick.exe` next to the EXE is offered in Settings (*Use it*) but never run automatically. Rows that failed with "Needs ImageMagick" are re-checked when you save.
- *Parallel conversions* – number of images converted at once.
- *AVIF quality* – **Match WebP** (default): AVIF quality chosen per image so the AVIF is 0–10 % smaller than the WebP; up to 2 AVIF encodes per size, so AVIF output takes up to about twice as long; with only AVIF ticked, a WebP is also encoded for comparison, so it can take longer than that. **Simple**: the quality number is applied as is to both WebP and AVIF (AVIF files are then usually larger than the WebP; the `AVIF +N% vs WebP` note is still shown, but the row is not turned orange). The current mode is shown next to the quality choice in the main window.

Settings, and the last used formats, quality, sizes and output folder, are stored in `%APPDATA%\wwwimco\settings.json`.

## License
MIT – see [LICENSE](LICENSE). Uses [Pillow](https://python-pillow.org/) (HPND license).

## Change presets
Edit the `PRESETS` list (key, label, width; the `"custom"` entry is optional) and `QUALITY_STANDARD` / `QUALITY_HIGH` / `QUALITY_VERY_HIGH` at the top of `wwwimco.py`, then rebuild.
