"""Reproducible icon conversion; source pixels, colors and transparency are preserved."""
from pathlib import Path
from PIL import Image

SIZES = (16, 24, 32, 48, 64, 128, 256)


def convert(source, destination):
    with Image.open(source) as original:
        image = original.convert("RGBA")
    edge = max(image.size)
    square = Image.new("RGBA", (edge, edge), (0, 0, 0, 0))
    square.paste(image, ((edge-image.width)//2, (edge-image.height)//2))
    square.save(destination, format="ICO", sizes=[(size, size) for size in SIZES])


if __name__ == "__main__":
    assets = Path(__file__).parent / "assets"
    convert(assets / "icon_2.png", assets / "snow_hunting.ico")
