"""Generate assets/worker-studio.ico — run with the venv python.

Dark rounded square matching the UI palette, violet gradient, bold "W".
Every frame is supersampled (rendered large, LANCZOS-downscaled) so small
sizes stay crisp. Small frames get a proportionally larger glyph since fine
detail is invisible at 16-32px.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "worker-studio.ico"

# UI palette
BG_TOP = (48, 40, 102)     # violet-navy
BG_BOTTOM = (13, 17, 23)   # #0d1117
ACCENT = (124, 108, 255)   # violet button color
FG = (245, 243, 255)

SIZES = [16, 24, 32, 48, 64, 128, 256]
SMALL = (16, 24, 32)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def load_font(px):
    for candidate in ("C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"):
        try:
            return ImageFont.truetype(candidate, px)
        except OSError:
            continue
    return ImageFont.load_default()


def render_master(work: int, small: bool) -> Image.Image:
    """Render at `work` x `work` pixels (the supersample resolution)."""
    img = Image.new("RGBA", (work, work), (0, 0, 0, 0))

    # rounded-square mask
    mask = Image.new("L", (work, work), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, work - 1, work - 1], radius=int(work * 0.22), fill=255)

    # smooth diagonal gradient: 2x2 bilinear upscale — no banding
    corner = Image.new("RGBA", (2, 2))
    corner.putpixel((0, 0), BG_TOP + (255,))
    corner.putpixel((1, 0), lerp(BG_TOP, BG_BOTTOM, 0.35) + (255,))
    corner.putpixel((0, 1), lerp(BG_TOP, BG_BOTTOM, 0.35) + (255,))
    corner.putpixel((1, 1), BG_BOTTOM + (255,))
    grad = corner.resize((work, work), Image.BILINEAR)
    img.paste(grad, (0, 0), mask)

    # accent glow upper-left (skipped at small sizes — it just muddies them)
    if not small:
        glow = Image.new("RGBA", (work, work), (0, 0, 0, 0))
        gg = ImageDraw.Draw(glow)
        cx, cy = int(work * 0.26), int(work * 0.22)
        gr = int(work * 0.34)
        steps = 40
        for i in range(steps, 0, -1):
            r = int(gr * i / steps)
            alpha = int(46 * (1 - i / steps) + 14)
            gg.ellipse([cx - r, cy - r, cx + r, cy + r], fill=ACCENT + (alpha,))
        img.alpha_composite(Image.composite(glow, Image.new("RGBA", (work, work), (0, 0, 0, 0)), mask))

    # bold W — larger proportion at small sizes for legibility
    frac = 0.62 if small else 0.54
    font = load_font(int(work * frac))
    d = ImageDraw.Draw(img)
    bbox = d.textbbox((0, 0), "W", font=font)
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pos = ((work - w) / 2 - bbox[0], (work - h) / 2 - bbox[1] - int(work * 0.015))
    # faux-extra-bold: draw the glyph twice with a tiny offset for small frames
    d.text(pos, "W", font=font, fill=FG + (255,))
    if small:
        d.text((pos[0] + max(1, work // 256), pos[1]), "W", font=font, fill=FG + (255,))
    return img


def render_frame(target: int) -> Image.Image:
    small = target in SMALL
    work = max(1024, target * 8)
    master = render_master(work, small)
    return master.resize((target, target), Image.LANCZOS)


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    frames = {s: render_frame(s) for s in SIZES}
    # Pillow ICO skips sizes larger than the MAIN image, so the main image must
    # be the largest frame; exact-size appended frames are used for their sizes
    first = frames[max(SIZES)]
    rest = [frames[s] for s in SIZES if s != max(SIZES)]
    first.save(OUT, format="ICO", append_images=rest)

    # verify what's actually inside
    from PIL import Image as I
    check = I.open(OUT)
    have = sorted(check.ico.sizes())
    print(f"wrote {OUT}")
    print(f"frames inside: {have}")
    missing = [s for s in SIZES if (s, s) not in have]
    if missing:
        raise SystemExit(f"MISSING FRAMES: {missing}")


if __name__ == "__main__":
    main()
