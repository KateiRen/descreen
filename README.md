# descreen

Remove print halftone patterns (CMYK dot screens, moiré) from scanned pages while keeping text sharp.

![Before (left) and after (right)](docs/before_after.jpg)

*Left: 600 dpi scan of a 170 lpi four-colour print. Right: after `descreen.py`.*

## How it works

| Step | What it does | Why |
|---|---|---|
| 1. Detect the screen | FFT on tiles of the page finds the dominant halftone frequency (lines per inch). | The blur is sized to the actual dot spacing, so it works for any print and scan resolution. |
| 2. Gaussian blur, sigma = 0.42 × dot period | Removes about 99.6 % of the dot pattern. | A Gaussian has no ringing; a hard frequency cut-off leaves outlines and faint patterns around text. |
| 3. Edge-only sharpening | Unsharp mask applied only where the blurred image has strong edges. | Text gets its crisp edges back; flat areas and textures stay smooth. |
| 4. Clamped sharpening | Sharpened pixels are limited to the local min/max of the blurred image. | Prevents the white halo that normal sharpening puts around black text. |
| 5. Levels (optional) | Maps a black point to 0 and a white point to 255. | Pure white paper and pure black ink for text-only pages. |

The blur is the same in every direction, so the **screen angles do not matter** (15°/45°/75°/105° CMYK screens are all removed equally).

Example measurement (the sample scan): 170 lpi screen = 3.53 px dot period at 600 dpi; text strokes 15–18 px wide. That gap between dot size and stroke width is what lets the filter remove the dots and keep the letters.

## Installation

Python 3.9 or later and [uv](https://docs.astral.sh/uv/getting-started/installation/).
For the desktop UI, use a Python installation that includes Tkinter.

```bash
git clone https://github.com/<your-account>/descreen.git
cd descreen
uv sync --locked
```

Dependencies are declared in `pyproject.toml` and pinned in `uv.lock`.
uv creates a project-local `.venv`; no manual activation is needed when using
`uv run`. After changing dependencies, run `uv lock` and commit both files.

## Usage

### Desktop UI

```bash
uv run descreen_gui.py
uv run descreen_gui.py scan.jpg
```

The native Tkinter UI uses `tkinterdnd2` for file drag-and-drop (included in
the project dependencies). Tkinter is included in standard Windows Python installers;
on Linux, install your distribution's `python3-tk` package if needed.

On Windows ARM, some native ARM64 Python/Tcl installations cannot load the
bundled drag-and-drop library. Use x64 Python instead; the UI is tested with
x64 Python 3.14. If installed through the Python launcher:

```powershell
uv sync --locked --python (py -3.14 -c "import sys; print(sys.executable)")
uv run descreen_gui.py
```

On Windows, double-click `start_gui.bat` to sync the locked dependencies and
launch with the project environment's windowless Python. The terminal closes
after syncing and launching; setup failures remain visible. You can also drop
an image onto the launcher. uv must be on PATH, and a Tkinter-enabled Python
must be available (select it with `uv sync --locked --python ...` as above).

- Open an image or drop a single image onto the window.
- **Rotate 90 CW**, **Rotate 90 CCW**, and **Rotate 180** rearrange pixels
  without interpolation.
- **Crop to A4** keeps the largest exact 70:99 pixel rectangle (99:70 for
  landscape), aligned to the selected corner. Dimensions are integer multiples
  of that ratio, so up to 98 extra pixels can be removed to make it exact.
  Cropping does not resize to a physical print size or change DPI.
- **Auto levels** (automatic Tonwert-Korrektur) stretches the current whole
  rotated/cropped image's darkest RGB value to black (0) and brightest to white
  (255), linearly mapping values in between. The same range is used for all
  colour channels; uniform images are left unchanged. This edits the working
  image before filtering, independently of the optional black/white filter settings.
- **Reset image** restores the originally loaded image, undoing rotation, crops,
  and auto levels.
- Drag a rectangle in the page overview to filter that region automatically.
  Before/after previews use original-resolution pixels with matching zoom:
  Fit shows the entire selection; 100%, 200%, and 400% show its center.
- Adjust DPI, screen LPI, blur sigma, sharpening amount/radius, edge threshold,
  and optional black/white levels, then click **Update detail preview**.
  Blank LPI detects the screen from the entire working image; blank sigma and
  radius use the library defaults. Explicit sigma overrides screen LPI.
  Enter both levels or leave both blank.
- **Save filtered...** filters the entire rotated/cropped image at full
  resolution using the current settings, not just the selected region.
  PNG and TIFF preserve pixels losslessly; JPEG re-encodes them lossily.
  The original input filename cannot be overwritten.
- **Save filtered and auto levels** filters first using the current settings,
  then stretches the full filtered image's shared RGB range to 0-255 before
  saving. Uniform results remain unchanged. The suggested filename is
  `<name>_descreened_autoLevels.png`. This does not change the working image or
  detail preview; JPEG compression can alter the final pixel values.

Filtering/export run in a background worker; editing is temporarily disabled
until the operation completes. The preview includes surrounding pixels to avoid
introducing artificial filter edges at the selection boundary. Image loading
and page redraws run on the UI thread; very large images can take a moment.

Run the image-workflow and Tkinter integration tests with
`uv run --locked python -m unittest -v test_descreen_gui` using the same environment as the UI.
The desktop tests require an available graphical display.

### Command line

```bash
uv run descreen.py scan.jpg                          # -> scan_descreened.png next to the input
uv run descreen.py scans/*.jpg -o cleaned --format jpg
uv run descreen.py page.jpg --levels 60 200          # text page: paper -> white, ink -> black
uv run descreen.py page.jpg --rotate 180             # page was scanned upside down
uv run descreen.py page.jpg --sharpen 2              # softer edges; 0 = blur only
uv run descreen.py page.jpg --lpi 150 --dpi 600      # skip auto-detection
```

| Option | Default | Meaning |
|---|---|---|
| `-o`, `--outdir` | next to input | Output folder (created if missing) |
| `--dpi` | from file, else 600 | Scan resolution |
| `--lpi` | auto-detect | Halftone screen ruling |
| `--sigma` | 0.42 × dpi / lpi | Override the blur radius in pixels |
| `--sharpen` | 3.0 | Edge sharpening amount (0 = off) |
| `--levels BLACK WHITE` | off | Black and white point, e.g. `60 200` |
| `--rotate` | 0 | Lossless 90/180/270° clockwise turn before processing |
| `--format` | png | `png`, `jpg` or `tif` |

As a library:

```python
from PIL import Image
from descreen import descreen

out = descreen(Image.open("scan.jpg"), dpi=600)   # lpi auto-detected
out.save("clean.png")
```

## Recommended workflow

| Step | When |
|---|---|
| 90° / 180° / 270° turn | Before or after descreening (lossless pixel rearrangement) — use `--rotate` |
| Small tilt correction (deskew, e.g. 1–3°) | **After** descreening — arbitrary-angle rotation interpolates pixels and creates new moiré at a 3–4 px dot period |
| Crop | Any time |
| Levels | Last |

Tips:

- Scan at **600 dpi** or more. At 300 dpi a 150–175 lpi screen is barely resolved and blends into moiré that cannot be cleanly separated.
- Turn off the scanner's own descreen/moiré filter so this script sees the raw dots.
- If you pre-process images, save them as PNG/TIFF, not JPEG, to avoid extra compression noise.
- Patterns that are **printed** (e.g. paper texture or dashed lines in the artwork) are real image content and are kept.

## Tuning

| Symptom | Try |
|---|---|
| Dots still visible | Lower `--lpi` or raise `--sigma` (e.g. 1.8) |
| Text too soft | Raise `--sharpen` (4–5) |
| Textured areas look blotchy | Increase `edge_thr` in `descreen()` (default 10) |
| Paper grey / ink dark grey | `--levels 60 200` (check values with an image editor's eyedropper) |

Performance: a 5100 × 7004 px (A4 at 600 dpi) colour page takes about 40 s and ~2 GB RAM.

## License

MIT — see [LICENSE](LICENSE).
