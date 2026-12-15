"""Build a square Hive Planner icon with exact geometry."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw

BG = (0, 0, 0, 0)  # transparent — Windows icons use alpha, not a solid tile color
GREEN = (16, 185, 129, 255)
INK = (5, 10, 15, 255)
SIZE = 1024
MARGIN = 96
# Browser extensions shipped with Hive Planner; each folder holds one manifest.json.
EXTENSIONS_DIR = Path(__file__).resolve().parents[2] / "src" / "hive_planner" / "browser_extension"
# Share of the icon left clear on each side. Toolbar icons are tiny, so the logo fills the square.
EXTENSION_PAD = 0.04


def hexagon_points(cx: float, cy: float, radius: float) -> list[tuple[float, float]]:
    """Pointy-top regular hexagon (vertex at -90°)."""
    points: list[tuple[float, float]] = []
    for i in range(6):
        angle = math.radians(60 * i - 30)
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def canvas_margin(size: int) -> float:
    """Scale the 1024-px design margin so smaller canvases keep a usable ring."""
    if size < 1:
        raise ValueError(f"icon size must be >= 1, got {size}")
    return size * (MARGIN / SIZE)


def ring_hex_centers(size: int) -> list[tuple[float, float]]:
    margin = canvas_margin(size)
    usable = size - (margin * 2)
    center = size / 2
    ring_radius = usable * 0.27
    points = []
    for i in range(6):
        angle = math.radians(60 * i - 90)
        points.append((center + ring_radius * math.cos(angle), center + ring_radius * math.sin(angle)))
    return points


def draw_icon(size: int = SIZE) -> Image.Image:
    img = Image.new("RGBA", (size, size), BG)
    draw = ImageDraw.Draw(img)

    margin = canvas_margin(size)
    usable = size - (margin * 2)
    center = size / 2

    # Ring of 6 hexes around empty center; radius chosen so cluster fits in usable area.
    hex_radius = usable * 0.145

    for hx, hy in ring_hex_centers(size):
        draw.polygon(hexagon_points(hx, hy, hex_radius), fill=GREEN)

    # Center checklist mark
    mark_w = usable * 0.22
    mark_h = usable * 0.18
    left = center - mark_w / 2
    top = center - mark_h / 2
    row_gap = mark_h / 3
    check_size = mark_h * 0.11
    line_left = left + mark_w * 0.34
    line_right = left + mark_w * 0.92

    for row in range(3):
        y = top + row_gap * (row + 0.55)
        # checkmark
        cx = left + mark_w * 0.14
        draw.line(
            [(cx - check_size * 0.45, y), (cx - check_size * 0.05, y + check_size * 0.55), (cx + check_size * 0.55, y - check_size * 0.45)],
            fill=INK,
            width=max(2, size // 128),
        )
        # line
        end = line_right if row < 2 else left + mark_w * 0.72
        draw.line([(line_left, y), (end, y)], fill=INK, width=max(2, size // 128))

    # warning triangle on third row
    tri_cx = left + mark_w * 0.84
    tri_h = mark_h * 0.12
    tri_w = mark_h * 0.14
    tri_top = top + row_gap * 2.35 - tri_h * 0.35
    draw.polygon(
        [
            (tri_cx, tri_top),
            (tri_cx - tri_w * 0.55, tri_top + tri_h),
            (tri_cx + tri_w * 0.55, tri_top + tri_h),
        ],
        outline=INK,
        width=max(2, size // 160),
    )
    draw.line([(tri_cx, tri_top + tri_h * 0.35), (tri_cx, tri_top + tri_h * 0.62)], fill=INK, width=max(2, size // 180))
    draw.point((tri_cx, tri_top + tri_h * 0.78), fill=INK)

    return img


def extension_icon(size: int, master: Image.Image | None = None) -> Image.Image:
    """The logo cropped to its artwork and scaled to one browser-extension icon size.

    The 1024-px master keeps a wide clear border for Windows; at 16 px that border would
    leave the logo a few pixels across, so it is cropped away here.
    """
    if not 1 <= size <= SIZE:
        raise ValueError(f"icon size must be 1 to {SIZE}, got {size}")
    art = master if master is not None else draw_icon()
    art = art.crop(art.getbbox())
    side = max(art.size)
    pad = round(side * EXTENSION_PAD)
    square = Image.new("RGBA", (side + pad * 2, side + pad * 2), BG)
    square.paste(art, ((square.width - art.width) // 2, (square.height - art.height) // 2))
    return square.resize((size, size), Image.LANCZOS)


class ManifestError(ValueError):
    """An extension manifest whose "icons" entry cannot be used."""


def declared_extension_icons(manifest_path: Path) -> list[tuple[int, Path]]:
    """Return (size, file) for each entry under "icons" in one manifest, smallest first.

    Raises ManifestError, which names the manifest, when an entry cannot be used.
    """
    root = manifest_path.parent.resolve()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ManifestError(f"{manifest_path}: not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ManifestError(f"{manifest_path}: the manifest must be a JSON object")
    icons = manifest.get("icons")
    if icons is None:
        return []
    if not isinstance(icons, dict):
        raise ManifestError(f'{manifest_path}: "icons" must be an object of size to file')
    found: list[tuple[int, Path]] = []
    for key, rel in icons.items():
        if not (len(key) <= len(str(SIZE)) and key.isascii() and key.isdigit() and key == str(int(key)) and 1 <= int(key) <= SIZE):
            raise ManifestError(f"{manifest_path}: icon size must be a whole number from 1 to {SIZE}, got {key[:20]!r}")
        if not (isinstance(rel, str) and rel.lower().endswith(".png")):
            raise ManifestError(f"{manifest_path}: icon {key} must name a .png file, got {rel!r}")
        out = (root / rel).resolve()
        if not out.is_relative_to(root):
            raise ManifestError(f"{manifest_path}: icon path leaves the extension folder: {rel}")
        if any(out == taken for _, taken in found):
            raise ManifestError(f"{manifest_path}: two icon sizes name the same file: {rel}")
        found.append((int(key), out))
    return sorted(found)


def write_extension_icons(extensions_dir: Path = EXTENSIONS_DIR) -> list[Path]:
    """Write the logo at every size each extension's manifest declares under "icons".

    Every manifest is checked before the first file is written, so a bad entry changes nothing.
    """
    plan: list[tuple[int, Path]] = []
    for manifest_path in sorted(Path(extensions_dir).glob("*/manifest.json")):
        plan += declared_extension_icons(manifest_path)
    master = draw_icon()
    for size, out in plan:
        out.parent.mkdir(parents=True, exist_ok=True)
        extension_icon(size, master).save(out, format="PNG", optimize=True)
    return [out for _, out in plan]


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if args not in ([], ["--extensions"]):
        raise SystemExit("usage: build_icon.py [--extensions]   (--extensions: only the browser-extension icons)")
    if not args:
        here = Path(__file__).resolve().parent
        img = draw_icon()
        png_path = here / "HivePlanner.png"
        ico_path = here / "HivePlanner.ico"
        img.save(png_path, format="PNG")
        sizes = [256, 128, 64, 48, 32, 16]
        img.save(ico_path, format="ICO", sizes=[(s, s) for s in sizes])
        print(f"Wrote {png_path}")
        print(f"Wrote {ico_path}")
    for path in write_extension_icons():
        print(f"Wrote {path}")


if __name__ == "__main__":
    main()
