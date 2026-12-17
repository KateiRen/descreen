"""Native image editor. Run with: uv run descreen_gui.py [image]"""

import math
import pathlib
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from tkinter import filedialog, messagebox, ttk
from typing import Optional, Tuple

import numpy as np
from PIL import Image, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD

from descreen import descreen, detect_lpi

Box = Tuple[int, int, int, int]
ANCHORS = ("Top left", "Top right", "Bottom left", "Bottom right")


def a4_box(size: Tuple[int, int], landscape: bool, anchor: str) -> Box:
    """Largest exact integer 70:99 (or 99:70) crop, without resampling."""
    if anchor not in ANCHORS:
        raise ValueError("Choose one of the four crop corners.")
    width, height = size
    rw, rh = (99, 70) if landscape else (70, 99)
    multiple = min(width // rw, height // rh)
    if multiple < 1:
        raise ValueError(f"Exact A4 cropping requires at least {rw} x {rh} pixels.")
    cw, ch = rw * multiple, rh * multiple
    x = width - cw if anchor.endswith("right") else 0
    y = height - ch if anchor.startswith("Bottom") else 0
    return x, y, x + cw, y + ch


@dataclass(frozen=True)
class FilterSettings:
    dpi: float = 600
    lpi: Optional[float] = None
    sigma: Optional[float] = None
    sharpen: float = 3
    sharp_radius: Optional[float] = None
    edge_thr: float = 10
    levels: Optional[Tuple[float, float]] = None

    def __post_init__(self):
        for name in ("dpi", "lpi", "sigma", "sharp_radius", "edge_thr"):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError(f"{name} must be a finite number greater than zero.")
        if not math.isfinite(self.sharpen) or self.sharpen < 0:
            raise ValueError("Sharpen must be a finite number of zero or greater.")
        if self.levels is not None:
            black, white = self.levels
            if not (0 <= black < white <= 255):
                raise ValueError("Levels must satisfy 0 <= black < white <= 255.")

    def resolve(self, image: Image.Image):
        lpi = self.lpi
        note = ""
        if self.sigma is None and lpi is None:
            lpi = detect_lpi(np.asarray(image.convert("RGB"), dtype=np.float32).mean(2),
                             self.dpi)
            if lpi is None:
                lpi = 150.0
                note = "No screen peak found; assuming 150 lpi. "
        if self.sigma is not None:
            sigma = self.sigma
        else:
            assert lpi is not None
            sigma = 0.42 * self.dpi / lpi
        radius = self.sharp_radius if self.sharp_radius is not None else 2 * sigma
        return {
            "dpi": self.dpi, "sigma": sigma, "sharp_radius": radius,
            "sharpen": self.sharpen, "edge_thr": self.edge_thr,
            "levels": self.levels, "verbose": False,
        }, f"{note}Sigma {sigma:.2f} px; sharpening radius {radius:.2f} px."


def filter_region(image: Image.Image, box: Box, settings: FilterSettings):
    options, note = settings.resolve(image)
    sigma, radius = options["sigma"], options["sharp_radius"]
    clamp = max(1, int(round(1.3 * sigma)))
    # Include the chained Gaussian/morphological supports so ROI edges agree
    # with filtering the full-resolution image, not a rescaled thumbnail.
    pad = math.ceil(8 * sigma + 4 * radius + 4 * clamp + 8)
    x0, y0, x1, y1 = box
    expanded = (max(0, x0 - pad), max(0, y0 - pad),
                min(image.width, x1 + pad), min(image.height, y1 + pad))
    result = descreen(image.crop(expanded), **options)
    return result.crop((x0 - expanded[0], y0 - expanded[1],
                        x1 - expanded[0], y1 - expanded[1])), note


def auto_level_image(image: Image.Image) -> Tuple[Image.Image, str]:
    extrema = image.getextrema()
    black = min(low for low, _ in extrema)
    white = max(high for _, high in extrema)
    if black == white:
        return image, "Auto levels: the image is uniform; no tonal range to stretch."
    table = [round(max(0, min(255, (value - black) * 255 / (white - black))))
             for value in range(256)]
    return image.point(table * 3), f"Auto levels applied: {black} -> 0, {white} -> 255."


def export_image(image: Image.Image, settings: FilterSettings, path: pathlib.Path,
                 auto_levels: bool = False):
    options, note = settings.resolve(image)
    result = descreen(image, **options)
    if auto_levels:
        result, levels_note = auto_level_image(result)
        note = f"{note} {levels_note}"
    if path.suffix.lower() in (".jpg", ".jpeg"):
        result.save(path, dpi=(settings.dpi, settings.dpi), quality=95, subsampling=0)
    else:
        result.save(path, dpi=(settings.dpi, settings.dpi))
    return note


class DescreenApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Descreen")
        self.root.geometry("1220x820")
        self.root.minsize(1000, 700)
        self.source = None
        self.image = None
        self.path = None
        self.selection = None
        self.preview = None
        self.photos = {}
        self.overview_bounds = None
        self.drag_start = None
        self.future = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.closed = False
        self.status = tk.StringVar(value="Open an image or drop one anywhere in this window.")
        self.selection_text = tk.StringVar(value="Drag a rectangle on the page to inspect it.")
        self.zoom = tk.StringVar(value="200%")
        self.anchor = tk.StringVar(value=ANCHORS[0])
        self.orientation = tk.StringVar(value="Portrait")
        self.values = {}
        self.controls = []
        self._build()
        self.root.drop_target_register(DND_FILES)
        self.root.dnd_bind("<<Drop>>", self._drop)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _button(self, parent, text, command):
        button = ttk.Button(parent, text=text, command=command)
        button.pack(side="left", padx=3, pady=4)
        self.controls.append(button)
        return button

    def _combo(self, parent, variable, choices, width):
        combo = ttk.Combobox(parent, textvariable=variable, values=choices,
                             state="readonly", width=width)
        combo.pack(side="left", padx=3)
        self.controls.append(combo)
        return combo

    def _build(self):
        toolbar = ttk.Frame(self.root, padding=6)
        toolbar.pack(fill="x")
        self._button(toolbar, "Open image...", self.open_dialog)
        self._button(toolbar, "Rotate 90 CW",
                     lambda: self.rotate(Image.Transpose.ROTATE_270))
        self._button(toolbar, "Rotate 90 CCW",
                     lambda: self.rotate(Image.Transpose.ROTATE_90))
        self._button(toolbar, "Rotate 180", self.rotate)
        self._button(toolbar, "Reset image", self.reset)
        self._button(toolbar, "Save filtered...", self.save)
        cropbar = ttk.Frame(self.root, padding=(6, 0))
        cropbar.pack(fill="x")
        self._combo(cropbar, self.orientation, ("Portrait", "Landscape"), 10)
        self._combo(cropbar, self.anchor, ANCHORS, 12)
        self._button(cropbar, "Crop to A4", self.crop_a4)
        self._button(cropbar, "Auto levels", self.auto_levels)
        self._button(cropbar, "Save filtered and auto levels",
                     lambda: self.save(auto_levels=True))

        body = ttk.Panedwindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=8)
        overview_frame = ttk.LabelFrame(body, text="Page - drag to select an area")
        body.add(overview_frame, weight=1)
        self.overview = tk.Canvas(overview_frame, background="#30343b",
                                  highlightthickness=0, width=350)
        self.overview.pack(fill="both", expand=True)
        self.overview.bind("<Configure>", lambda event: self.draw_overview())
        self.overview.bind("<ButtonPress-1>", self._start_selection)
        self.overview.bind("<B1-Motion>", self._move_selection)
        self.overview.bind("<ButtonRelease-1>", self._end_selection)

        details = ttk.Frame(body)
        body.add(details, weight=2)
        detail_bar = ttk.Frame(details)
        detail_bar.pack(fill="x")
        ttk.Label(detail_bar, text="Detail zoom:").pack(side="left")
        zoom = self._combo(detail_bar, self.zoom, ("Fit", "100%", "200%", "400%"), 6)
        zoom.bind("<<ComboboxSelected>>", lambda event: self.draw_details())
        ttk.Label(detail_bar, text="Pixel zoom shows the selection's center.").pack(side="left", padx=8)
        ttk.Label(details, textvariable=self.selection_text).pack(anchor="w", pady=4)
        previews = ttk.Frame(details)
        previews.pack(fill="both", expand=True)
        previews.columnconfigure((0, 1), weight=1, uniform="preview")
        previews.rowconfigure(0, weight=1)
        self.detail_canvases = []
        for column, title in enumerate(("Before", "After filtering")):
            frame = ttk.LabelFrame(previews, text=title)
            frame.grid(row=0, column=column, sticky="nsew", padx=2)
            canvas = tk.Canvas(frame, background="#30343b", highlightthickness=0,
                               width=260, height=300)
            canvas.pack(fill="both", expand=True)
            canvas.bind("<Configure>", lambda event: self.draw_details())
            self.detail_canvases.append(canvas)

        settings = ttk.LabelFrame(self.root, text="Filter settings - blank LPI / sigma / radius = automatic",
                                  padding=6)
        settings.pack(fill="x", padx=8, pady=6)
        fields = (
            ("DPI", "dpi", "600"), ("Screen LPI", "lpi", ""),
            ("Blur sigma (px)", "sigma", ""), ("Sharpen", "sharpen", "3"),
            ("Sharp radius (px)", "sharp_radius", ""), ("Edge threshold", "edge_thr", "10"),
            ("Black (optional)", "black", ""), ("White (optional)", "white", ""),
        )
        for index, (label, name, default) in enumerate(fields):
            row, col = divmod(index, 4)
            ttk.Label(settings, text=label).grid(row=row, column=col * 2, sticky="w", padx=4, pady=3)
            variable = tk.StringVar(value=default)
            variable.trace_add("write", self._invalidate)
            self.values[name] = variable
            entry = ttk.Entry(settings, textvariable=variable, width=9)
            entry.grid(row=row, column=col * 2 + 1, sticky="ew", padx=4)
            self.controls.append(entry)
            settings.columnconfigure(col * 2 + 1, weight=1)
        actions = ttk.Frame(self.root, padding=(6, 0))
        actions.pack(fill="x")
        self._button(actions, "Update detail preview", self.update_preview)
        ttk.Label(actions, text="Sigma overrides LPI. Higher edge threshold sharpens fewer edges.").pack(side="left", padx=8)
        self.progress = ttk.Progressbar(self.root, mode="indeterminate")
        self.progress.pack(fill="x", padx=8, pady=3)
        ttk.Label(self.root, textvariable=self.status, padding=8, wraplength=1150).pack(fill="x")

    def _invalidate(self, *_):
        self.preview = None
        self.draw_details()
        if self.image is not None:
            self.status.set("Settings changed - click Update detail preview. Export uses current settings.")

    def settings(self):
        numbers = {}
        for name in ("dpi", "lpi", "sigma", "sharpen", "sharp_radius", "edge_thr"):
            text = self.values[name].get().strip()
            if not text and name in ("lpi", "sigma", "sharp_radius"):
                numbers[name] = None
            else:
                try:
                    numbers[name] = float(text)
                except ValueError:
                    raise ValueError(f"{name} must be a number.") from None
        black, white = (self.values[name].get().strip() for name in ("black", "white"))
        if bool(black) != bool(white):
            raise ValueError("Enter both black and white levels, or leave both blank.")
        try:
            levels = (float(black), float(white)) if black else None
        except ValueError:
            raise ValueError("Black and white levels must be numbers.") from None
        return FilterSettings(**numbers, levels=levels)

    def open_dialog(self):
        path = filedialog.askopenfilename(
            parent=self.root, filetypes=[("Images", "*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp"),
                                         ("All files", "*.*")])
        if path:
            self.load(path)

    def _drop(self, event):
        paths = self.root.tk.splitlist(event.data)
        if self.future is not None:
            self.status.set("Please wait for the current operation before dropping another image.")
        elif len(paths) != 1:
            messagebox.showerror("Open image", "Drop exactly one image at a time.", parent=self.root)
        else:
            self.load(paths[0])
        return "copy"

    def load(self, path):
        if self.future is not None:
            return
        try:
            with Image.open(path) as opened:
                if min(opened.size) < 2:
                    raise ValueError("The image must be at least 2 x 2 pixels.")
                dpi = (opened.info.get("dpi") or (600, 600))[0]
                source = opened.convert("RGB")
        except (OSError, ValueError) as error:
            messagebox.showerror("Cannot open image", str(error), parent=self.root)
            return
        self.source = source
        self.path = pathlib.Path(path)
        self.values["dpi"].set(f"{dpi:g}")
        self.root.title(f"Descreen - {self.path.name}")
        self.reset()

    def _image_changed(self):
        assert self.image is not None
        self.preview = None
        width, height = self.image.size
        x, y = max(0, (width - 256) // 2), max(0, (height - 256) // 2)
        self.selection = (x, y, min(width, x + 256), min(height, y + 256))
        self.draw_overview()
        self.draw_details()
        self.status.set(f"{width} x {height} pixels. Drag a rectangle, then update the preview.")

    def reset(self):
        if self.source is not None and self.future is None:
            self.image = self.source
            self._image_changed()

    def rotate(self, operation: Image.Transpose = Image.Transpose.ROTATE_180):
        if self.image is not None and self.future is None:
            self.image = self.image.transpose(operation)
            self._image_changed()

    def crop_a4(self):
        if self.image is None or self.future is not None:
            return
        try:
            box = a4_box(self.image.size, self.orientation.get() == "Landscape", self.anchor.get())
        except ValueError as error:
            messagebox.showerror("Cannot crop", str(error), parent=self.root)
            return
        self.image = self.image.crop(box)
        self._image_changed()

    def auto_levels(self):
        if self.image is None or self.future is not None:
            return
        result, note = auto_level_image(self.image)
        if result is not self.image:
            self.image = result
            self._image_changed()
        self.status.set(note)

    def draw_overview(self):
        canvas = self.overview
        canvas.delete("all")
        self.overview_bounds = None
        if self.image is None:
            canvas.create_text(canvas.winfo_width() / 2, canvas.winfo_height() / 2,
                               text="Open or drop an image", fill="white")
            return
        width, height = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
        thumbnail = self.image.copy()
        thumbnail.thumbnail((width, height), Image.Resampling.LANCZOS)
        left, top = (width - thumbnail.width) / 2, (height - thumbnail.height) / 2
        self.photos["overview"] = ImageTk.PhotoImage(thumbnail)
        canvas.create_image(left, top, anchor="nw", image=self.photos["overview"])
        self.overview_bounds = (left, top, thumbnail.width, thumbnail.height)
        self._draw_selection()

    def _draw_selection(self):
        self.overview.delete("selection")
        if self.selection is None or self.overview_bounds is None or self.image is None:
            return
        left, top, width, height = self.overview_bounds
        x0, y0, x1, y1 = self.selection
        self.overview.create_rectangle(
            left + x0 * width / self.image.width, top + y0 * height / self.image.height,
            left + x1 * width / self.image.width, top + y1 * height / self.image.height,
            outline="#ffcc33", width=2, tags="selection")
        self.selection_text.set(f"Selection: ({x0}, {y0}) - ({x1}, {y1}), {x1-x0} x {y1-y0} pixels")

    def _image_point(self, event):
        assert self.overview_bounds is not None and self.image is not None
        left, top, width, height = self.overview_bounds
        return (round(min(1, max(0, (event.x - left) / width)) * self.image.width),
                round(min(1, max(0, (event.y - top) / height)) * self.image.height))

    def _start_selection(self, event):
        if self.overview_bounds is not None and self.future is None:
            self.drag_start = self._image_point(event)

    def _move_selection(self, event):
        if self.drag_start is None:
            return
        x, y = self._image_point(event)
        sx, sy = self.drag_start
        if abs(x - sx) >= 2 and abs(y - sy) >= 2:
            self.selection = (min(x, sx), min(y, sy), max(x, sx), max(y, sy))
            self.preview = None
            self._draw_selection()
            self.draw_details()

    def _end_selection(self, event):
        if self.drag_start is not None:
            self._move_selection(event)
            self.drag_start = None
            self.update_preview()

    def draw_details(self):
        if not hasattr(self, "detail_canvases"):
            return
        for index, canvas in enumerate(self.detail_canvases):
            canvas.delete("all")
            if self.image is None or self.selection is None:
                continue
            if index == 1 and self.preview is None:
                canvas.create_text(canvas.winfo_width() / 2, canvas.winfo_height() / 2,
                                   text="Update preview to see filtering", fill="white")
                continue
            x0, y0, x1, y1 = self.selection
            sw, sh = x1 - x0, y1 - y0
            width = max(1, min(c.winfo_width() for c in self.detail_canvases))
            height = max(1, min(c.winfo_height() for c in self.detail_canvases))
            scale = min(width / sw, height / sh) if self.zoom.get() == "Fit" else float(self.zoom.get()[:-1]) / 100
            # Render only the visible center; 400% never allocates a page-sized bitmap.
            cw, ch = min(sw, max(1, math.ceil(width / scale))), min(sh, max(1, math.ceil(height / scale)))
            cx, cy = (sw - cw) // 2, (sh - ch) // 2
            if index == 0:
                tile = self.image.crop((x0 + cx, y0 + cy, x0 + cx + cw, y0 + cy + ch))
            else:
                assert self.preview is not None
                tile = self.preview.crop((cx, cy, cx + cw, cy + ch))
            tile = tile.resize((max(1, round(cw * scale)), max(1, round(ch * scale))),
                               Image.Resampling.NEAREST if scale >= 1 else Image.Resampling.LANCZOS)
            self.photos[index] = ImageTk.PhotoImage(tile)
            canvas.create_image(canvas.winfo_width() / 2, canvas.winfo_height() / 2,
                                image=self.photos[index])

    def _submit(self, function, args, complete, text):
        self.saved_states = [(control, control.cget("state")) for control in self.controls]
        for control, _ in self.saved_states:
            control.configure(state="disabled")
        self.status.set(text)
        self.progress.start()
        self.future = self.executor.submit(function, *args)
        self.root.after(50, lambda: self._poll(complete))

    def _poll(self, complete):
        if self.closed:
            return
        future = self.future
        assert future is not None
        if not future.done():
            self.root.after(50, lambda: self._poll(complete))
            return
        self.future = None
        self.progress.stop()
        for control, state in self.saved_states:
            control.configure(state=state)
        try:
            result = future.result()
        except Exception as error:
            self.status.set(f"Operation failed: {error}")
            messagebox.showerror("Operation failed", str(error), parent=self.root)
            return
        complete(result)

    def update_preview(self):
        if self.image is None or self.future is not None:
            return
        try:
            settings = self.settings()
        except ValueError as error:
            messagebox.showerror("Invalid settings", str(error), parent=self.root)
            return
        self.preview = None
        self.draw_details()
        self._submit(filter_region, (self.image, self.selection, settings),
                     self._preview_ready, "Filtering full-resolution selection...")

    def _preview_ready(self, result):
        self.preview, note = result
        self.draw_details()
        self.status.set(f"Preview ready. {note}")

    def save(self, auto_levels: bool = False):
        if self.image is None or self.future is not None:
            return
        assert self.path is not None
        try:
            settings = self.settings()
        except ValueError as error:
            messagebox.showerror("Invalid settings", str(error), parent=self.root)
            return
        suffix = "_autoLevels" if auto_levels else ""
        path = filedialog.asksaveasfilename(
            parent=self.root, initialdir=str(self.path.parent),
            initialfile=f"{self.path.stem}_descreened{suffix}.png", defaultextension=".png",
            filetypes=[("PNG (lossless)", "*.png"), ("TIFF (lossless)", "*.tif"),
                       ("JPEG (lossy)", "*.jpg")])
        if not path:
            return
        destination = pathlib.Path(path)
        if destination.resolve() == self.path.resolve():
            messagebox.showerror("Save image", "Choose a new filename to preserve the original.", parent=self.root)
            return
        if destination.suffix.lower() not in (".png", ".tif", ".tiff", ".jpg", ".jpeg"):
            messagebox.showerror("Save image", "Use a PNG, TIFF, or JPEG extension.", parent=self.root)
            return
        self._submit(export_image, (self.image, settings, destination, auto_levels),
                     lambda note: self.status.set(f"Saved {destination}. {note}"),
                     "Filtering and saving full-resolution image (may take a minute)...")

    def close(self):
        if self.future is not None:
            messagebox.showinfo("Operation in progress", "Please wait for filtering or saving to finish.", parent=self.root)
            return
        self.closed = True
        self.executor.shutdown(wait=False)
        self.root.destroy()


def main():
    try:
        root = TkinterDnD.Tk()
    except RuntimeError as error:
        messagebox.showerror(
            "Drag-and-drop could not start",
            f"{error}\n\nRun uv sync --locked with a Tkinter-enabled interpreter. "
            "If the native tkdnd library is incompatible (notably on Windows ARM64), "
            "use an x64 Python installation instead.\n\n"
            f"Current interpreter: {sys.executable}")
        raise SystemExit(1) from error
    app = DescreenApp(root)
    if len(sys.argv) > 1:
        root.after(100, lambda: app.load(sys.argv[1]))
    root.mainloop()


if __name__ == "__main__":
    main()
