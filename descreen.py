#!/usr/bin/env python3
"""descreen.py - remove print halftone (rasters/moire) from scans while keeping text sharp.

Pipeline (per colour channel):
  1. Detect the halftone screen frequency (lpi) by FFT, unless given.
  2. Gaussian low-pass with sigma = 0.42 * period  -> kills the dot screen, no ringing.
  3. Edge-masked unsharp mask, clamped to the local min/max of the blurred image
     -> text edges get crisp again, no halos, flat areas stay smooth.
  4. Optional levels (black/white point) for clean "paper white / ink black" text pages.

Usage:
  python descreen.py scan.jpg                       # writes scan_descreened.png
  python descreen.py *.jpg -o outdir --levels 60 200
  python descreen.py scan.jpg --lpi 170 --sharpen 3 --dpi 600
  python descreen.py scan.jpg --rotate 180          # lossless 90/180/270 turn first
Requires: numpy, scipy, pillow
"""
import argparse, pathlib, sys
import numpy as np
from scipy import ndimage as ndi
from PIL import Image

Image.MAX_IMAGE_PIXELS = None


def detect_lpi(gray, dpi, tile=512, lo_lpi=60, hi_lpi=300):
    """Return the dominant halftone frequency in lines per inch (median over tiles)."""
    h, w = gray.shape
    while tile > 64 and tile > min(h, w):     # small images: shrink the FFT tile
        tile //= 2
    win = np.outer(np.hanning(tile), np.hanning(tile))
    f = np.fft.fftshift(np.fft.fftfreq(tile))
    r = np.hypot(f[:, None], f[None, :]) * dpi            # radius in lpi
    band = (r > lo_lpi) & (r < hi_lpi)
    found = []
    for y in range(0, h - tile + 1, max(tile, (h - tile) // 4)):
        for x in range(0, w - tile + 1, max(tile, (w - tile) // 4)):
            t = gray[y:y + tile, x:x + tile]
            if t.std() < 3:                                # blank area, no screen
                continue
            F = np.abs(np.fft.fftshift(np.fft.fft2((t - t.mean()) * win)))
            Fb = np.where(band, F, 0)
            i = np.unravel_index(Fb.argmax(), F.shape)
            if Fb[i] > 20 * np.median(F[band]):           # clear periodic peak
                found.append(r[i])
    return float(np.median(found)) if found else None


def descreen(img, dpi=600, lpi=None, sigma=None, sharpen=3.0, sharp_radius=None,
             edge_thr=10.0, levels=None, verbose=True):
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    if sigma is None:
        if lpi is None:
            lpi = detect_lpi(a.mean(2), dpi)
            if lpi is None:
                lpi = 150.0
                if verbose: print("  no halftone peak found, assuming 150 lpi")
            elif verbose:
                print(f"  detected screen: {lpi:.0f} lpi (period {dpi / lpi:.2f} px)")
        sigma = 0.42 * dpi / lpi
    if sharp_radius is None:
        sharp_radius = 2.0 * sigma
    clamp = max(1, int(round(1.3 * sigma)))
    if verbose: print(f"  sigma={sigma:.2f}px  sharpen={sharpen} r={sharp_radius:.1f}px")

    # blurred image + edge mask from its luminance
    d = np.empty_like(a)
    for c in range(3):
        d[..., c] = ndi.gaussian_filter(a[..., c], sigma)
    L = d.mean(2)
    gy, gx = np.gradient(L)
    m = np.clip((np.hypot(gx, gy) - edge_thr) / edge_thr, 0, 1)
    m = ndi.gaussian_filter(ndi.maximum_filter(m, 2 * clamp + 3), clamp)
    del a, L, gx, gy

    k = 2 * clamp + 1
    out = np.empty_like(d)
    for c in range(3):
        dc = d[..., c]
        s = dc + sharpen * (dc - ndi.gaussian_filter(dc, sharp_radius))
        s = np.clip(s, ndi.minimum_filter(dc, k), ndi.maximum_filter(dc, k))   # no halos
        out[..., c] = dc + m * (s - dc)
    if levels:
        b, w = levels
        out = (out - b) * (255.0 / (w - b))
    return Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("inputs", nargs="+")
    p.add_argument("-o", "--outdir", help="output folder (default: next to input)")
    p.add_argument("--dpi", type=float, help="scan resolution (default: from file, else 600)")
    p.add_argument("--lpi", type=float, help="halftone screen in lpi (default: auto-detect)")
    p.add_argument("--sigma", type=float, help="override blur sigma in px")
    p.add_argument("--sharpen", type=float, default=3.0, help="edge sharpening amount (0=off)")
    p.add_argument("--levels", type=float, nargs=2, metavar=("BLACK", "WHITE"),
                   help="map BLACK->0 and WHITE->255, e.g. 60 200 for text pages")
    p.add_argument("--rotate", type=int, choices=(0, 90, 180, 270), default=0,
                   help="rotate clockwise by 90/180/270 before descreening (lossless)")
    p.add_argument("--format", default="png", help="png | jpg | tif")
    args = p.parse_args()

    for f in args.inputs:
        src = pathlib.Path(f)
        img = Image.open(src)
        if args.rotate:
            dpi_info = img.info.get("dpi")
            img = img.transpose({90: Image.Transpose.ROTATE_270,
                                 180: Image.Transpose.ROTATE_180,
                                 270: Image.Transpose.ROTATE_90}[args.rotate])
            if dpi_info: img.info["dpi"] = dpi_info
        dpi = args.dpi or (img.info.get("dpi") or (600, 600))[0]
        print(f"{src.name}: {img.size[0]}x{img.size[1]} @ {dpi:.0f} dpi")
        res = descreen(img, dpi=dpi, lpi=args.lpi, sigma=args.sigma,
                       sharpen=args.sharpen, levels=args.levels)
        outdir = pathlib.Path(args.outdir) if args.outdir else src.parent
        outdir.mkdir(parents=True, exist_ok=True)
        dst = outdir / f"{src.stem}_descreened.{args.format}"
        kw = {"quality": 95, "subsampling": 0} if args.format in ("jpg", "jpeg") else {}
        res.save(dst, dpi=(dpi, dpi), **kw)
        print(f"  -> {dst}")


if __name__ == "__main__":
    sys.exit(main())
