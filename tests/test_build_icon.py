from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "assets" / "build_icon.py"


def _load():
    spec = importlib.util.spec_from_file_location("build_icon", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_canvas_margin_scales_and_keeps_1024_design():
    icon = _load()
    assert icon.canvas_margin(1024) == 96
    assert icon.canvas_margin(64) == 6.0


def test_canvas_margin_rejects_non_positive_size():
    icon = _load()
    with pytest.raises(ValueError, match=">= 1"):
        icon.canvas_margin(0)


def test_ring_hexes_stay_inside_64px_canvas():
    icon = _load()
    size = 64
    usable = size - 2 * icon.canvas_margin(size)
    hex_radius = usable * 0.145
    for hx, hy in icon.ring_hex_centers(size):
        for x, y in icon.hexagon_points(hx, hy, hex_radius):
            assert 0 <= x <= size
            assert 0 <= y <= size
    img = icon.draw_icon(size)
    assert img.size == (size, size)
    assert img.getbbox() is not None


def test_extension_icon_fills_the_square_at_toolbar_size():
    icon = _load()
    img = icon.extension_icon(16)
    assert img.size == (16, 16)
    left, top, right, bottom = img.getbbox()
    assert right - left >= 14 and bottom - top >= 14  # the master's wide border is cropped away
    for bad in (0, -16, icon.SIZE + 1, 100000):  # a huge size must be refused, not attempted
        with pytest.raises(ValueError, match="1 to 1024"):
            icon.extension_icon(bad)


def test_write_extension_icons_follows_each_manifest(tmp_path):
    icon = _load()
    from PIL import Image

    for name, icons in (("one", {"16": "icons/a.png", "48": "icons/b.png"}), ("two", {"32": "logo.png"})):
        (tmp_path / name).mkdir()
        (tmp_path / name / "manifest.json").write_text(json.dumps({"icons": icons}), encoding="utf-8")
    (tmp_path / "no-icons").mkdir()
    (tmp_path / "no-icons" / "manifest.json").write_text("{}", encoding="utf-8")

    written = icon.write_extension_icons(tmp_path)

    assert [p.relative_to(tmp_path).as_posix() for p in written] == ["one/icons/a.png", "one/icons/b.png", "two/logo.png"]
    assert [Image.open(p).size[0] for p in written] == [16, 48, 32]


@pytest.mark.parametrize(
    ("manifest_text", "message"),
    [
        (json.dumps({"icons": {"16": "../escape.png"}}), "leaves the extension folder"),
        (json.dumps({"icons": {"big": "a.png"}}), "whole number from 1 to 1024"),
        (json.dumps({"icons": {"0": "a.png"}}), "whole number from 1 to 1024"),
        (json.dumps({"icons": {"016": "a.png"}}), "whole number from 1 to 1024"),
        (json.dumps({"icons": {"100000": "a.png"}}), "whole number from 1 to 1024"),
        (json.dumps({"icons": {"16": ""}}), "must name a .png file"),
        (json.dumps({"icons": {"16": 5}}), "must name a .png file"),
        (json.dumps({"icons": {"16": "a.png", "48": "./a.png"}}), "name the same file"),
        (json.dumps({"icons": ["a.png"]}), "must be an object"),
        ("[]", "must be a JSON object"),
        ("{", "not valid JSON"),
    ],
)
def test_write_extension_icons_refuses_a_bad_manifest_and_writes_nothing(tmp_path, manifest_text, message):
    icon = _load()
    for name, text in (("a-good", json.dumps({"icons": {"16": "ok.png"}})), ("bad", manifest_text)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "manifest.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message) as caught:
        icon.write_extension_icons(tmp_path)
    assert "bad" in str(caught.value)  # the error names the manifest at fault
    assert not list(tmp_path.rglob("*.png"))  # the good extension, checked first, is not half-written


def _drift(icon, image, size: int) -> float:
    """How far an image is from the generated logo at that size: 0 is identical, 255 is opposite."""
    from PIL import ImageChops, ImageStat

    return max(ImageStat.Stat(ImageChops.difference(image.convert("RGBA"), icon.extension_icon(size))).rms)


# The real files measure 0. A filled tile or the logo with its wide border measures above 80.
# The room in between is for a Pillow release that rounds the resize a little differently.
MAX_DRIFT = 8


def test_every_bundled_extension_carries_the_hive_logo():
    """Each shipped extension declares icons, and each file is the current logo at the declared size."""
    icon = _load()
    from PIL import Image

    manifests = sorted(icon.EXTENSIONS_DIR.glob("*/manifest.json"))
    assert manifests, "no bundled extension found"
    for manifest_path in manifests:
        declared = icon.declared_extension_icons(manifest_path)
        name = manifest_path.parent.name
        assert {16, 48, 128} <= {size for size, _ in declared}, f"{name}: icons 16, 48 and 128 are required"
        for size, path in declared:
            img = Image.open(path)
            assert img.size == (size, size), path
            assert _drift(icon, img, size) < MAX_DRIFT, (
                f"{name}/{path.name} is not the current logo; run: py -3.11 scripts/assets/build_icon.py --extensions"
            )


def test_logo_check_rejects_a_filled_tile_and_an_uncropped_logo():
    icon = _load()
    from PIL import Image

    tile = Image.new("RGBA", (128, 128), icon.GREEN)
    uncropped = icon.draw_icon().resize((128, 128), Image.LANCZOS)
    assert _drift(icon, tile, 128) > MAX_DRIFT * 4
    assert _drift(icon, uncropped, 128) > MAX_DRIFT * 4
