"""Pictures people really have: palette PNGs, transparent ones, phone photos."""
import os

import pytest
from PIL import Image

from hermes_organizer.ocr import LocalOcr

MOCK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "mock_samples", "IMG_0042_receipt.png")


@pytest.mark.parametrize("kind", [
    "palette", "palette with transparency", "transparent", "gray and alpha",
    "one bit", "sideways photo"])
def test_text_is_read_from_every_common_kind_of_image(tmp_path, kind):
    image, extra, name = Image.open(MOCK).convert("RGB"), {}, "x.png"
    if kind == "palette":
        image = image.quantize(8)
    elif kind == "palette with transparency":
        image = image.quantize(8)
        extra = {"transparency": image.getpixel((2, 2))}
    elif kind == "transparent":
        # Black text on nothing: the text must not land on black.
        gray = image.convert("L")
        image = Image.new("RGBA", image.size, (0, 0, 0, 0))
        image.putalpha(gray.point(lambda v: 255 - v))
    elif kind == "gray and alpha":
        image = image.convert("LA")
    elif kind == "one bit":
        image = image.convert("1", dither=Image.Dither.NONE)
    else:
        image, name = image.rotate(90, expand=True), "x.jpg"
        exif = Image.Exif()
        exif[274] = 6
        extra = {"exif": exif, "quality": 92}
    path = str(tmp_path / name)
    image.save(path, **extra)
    text = LocalOcr().extract(path).text.upper().replace(" ", "")
    assert "RECEIPT" in text and "TOTAL" in text, text
