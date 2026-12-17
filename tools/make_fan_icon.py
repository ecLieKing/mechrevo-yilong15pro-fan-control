#!/usr/bin/env python3
"""Generate assets/fan.ico and assets/fan.png for MechrevoFanGUI."""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets"
SIZE = 512


def make_icon() -> Image.Image:
    base = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(base)
    m = 8
    d.rounded_rectangle((m, m, SIZE - m, SIZE - m), radius=96, fill=(23, 28, 35, 255),
                        outline=(42, 51, 63, 255), width=8)

    cx = cy = SIZE / 2
    blades = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    for k in range(5):
        layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        # one blade, pointing right from the hub
        ld.ellipse((cx + SIZE * 0.10, cy - SIZE * 0.085, cx + SIZE * 0.40, cy + SIZE * 0.085),
                   fill=(60, 200, 216, 255))
        layer = layer.rotate(-k * 72, resample=Image.BICUBIC, center=(cx, cy))
        blades = Image.alpha_composite(blades, layer)
    base = Image.alpha_composite(base, blades)

    d = ImageDraw.Draw(base)
    r = SIZE * 0.115
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(230, 237, 243, 255))
    r2 = SIZE * 0.052
    d.ellipse((cx - r2, cy - r2, cx + r2, cy + r2), fill=(23, 28, 35, 255))
    return base


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    img = make_icon()
    img.resize((256, 256), Image.LANCZOS).save(OUT / "fan.png")
    img.save(OUT / "fan.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", OUT / "fan.ico", "and", OUT / "fan.png")


if __name__ == "__main__":
    main()
