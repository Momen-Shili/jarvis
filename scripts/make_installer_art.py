"""Generate the NSIS header/sidebar bitmaps (24-bit BMP) from the app icon."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "app/src-tauri/installer"
ICON = ROOT / "app/src-tauri/icons/icon.png"
BG, FG, SUB = (14, 17, 28), (238, 241, 250), (140, 150, 180)


def font(size: int, bold: bool = False):
    for name in (["Arial Bold.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else
                 ["Arial.ttf", "arial.ttf", "DejaVuSans.ttf"]):
        for d in ("/System/Library/Fonts/Supplemental", "/Library/Fonts", "C:/Windows/Fonts",
                  "/usr/share/fonts/truetype/dejavu", ""):
            try:
                return ImageFont.truetype(str(Path(d) / name) if d else name, size)
            except OSError:
                continue
    return ImageFont.load_default()


def main() -> None:
    icon = Image.open(ICON).convert("RGBA")
    OUT.mkdir(parents=True, exist_ok=True)

    side = Image.new("RGB", (164, 314), BG)
    d = ImageDraw.Draw(side)
    ic = icon.resize((88, 88), Image.LANCZOS)
    side.paste(ic, (38, 46), ic)
    d.text((82, 160), "Jarvis", font=font(26, True), fill=FG, anchor="mm")
    d.text((82, 188), "personal AI agent", font=font(12), fill=SUB, anchor="mm")
    d.text((82, 286), "by Momen Shili", font=font(12), fill=SUB, anchor="mm")
    side.save(OUT / "sidebar.bmp")

    head = Image.new("RGB", (150, 57), (255, 255, 255))
    ic = icon.resize((44, 44), Image.LANCZOS)
    head.paste(ic, (100, 6), ic)
    head.save(OUT / "header.bmp")
    print("wrote", OUT / "sidebar.bmp", OUT / "header.bmp")


if __name__ == "__main__":
    main()
