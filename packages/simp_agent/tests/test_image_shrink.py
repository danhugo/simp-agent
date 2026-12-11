import base64
import io
import os

import pytest
from PIL import Image

from simp_agent.agent.env import LocalEnv
from simp_agent.coding import tools


def noisy_png(path, w=3000, h=2200):
    """Random pixels: PNG can't compress them, so the file is far over 5 MB."""
    Image.frombytes("RGBA", (w, h), os.urandom(w * h * 4)).save(path)


async def test_big_picture_is_shrunk_to_a_jpeg(tmp_path):
    noisy_png(tmp_path / "big.png")
    assert (tmp_path / "big.png").stat().st_size > tools.MAX_IMAGE_BYTES
    url = await tools.load_image(LocalEnv(str(tmp_path)), "big.png")
    assert url.startswith("data:image/jpeg;base64,")
    data = base64.b64decode(url.split(",", 1)[1])
    assert len(data) <= tools.MAX_IMAGE_BYTES
    assert max(Image.open(io.BytesIO(data)).size) <= tools.MAX_IMAGE_SIDE


async def test_small_picture_kept_as_is(tmp_path):
    Image.new("RGB", (40, 30), "red").save(tmp_path / "s.png")
    url = await tools.load_image(LocalEnv(str(tmp_path)), "s.png")
    assert url == "data:image/png;base64," + base64.b64encode((tmp_path / "s.png").read_bytes()).decode()


async def test_without_pillow_big_picture_still_refused(tmp_path, monkeypatch):
    noisy_png(tmp_path / "big.png")
    monkeypatch.setattr(tools, "shrink_image", lambda data: None)
    with pytest.raises(ValueError, match="can't be viewed"):
        await tools.load_image(LocalEnv(str(tmp_path)), "big.png")


def _png(w, h, mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, (w, h), "red").save(out, "PNG")
    return out.getvalue()


def test_fit_image_keeps_the_format_and_caps_the_side():
    small = tools.fit_image(_png(4000, 1000, "RGBA"), "shot.png")
    im = Image.open(io.BytesIO(small))
    assert im.format == "PNG" and im.mode == "RGBA" and im.size == (tools.FIT_SIDE, 392)
    out = io.BytesIO()
    Image.new("RGB", (3000, 4000)).save(out, "JPEG")
    assert Image.open(io.BytesIO(tools.fit_image(out.getvalue(), "a.JPG"))).size == (1176, tools.FIT_SIDE)


def test_fit_image_leaves_small_pictures_and_other_files_alone():
    png = _png(800, 600)
    assert tools.fit_image(png, "a.png") is png
    assert tools.fit_image(b"not a picture", "a.png") == b"not a picture"
    assert tools.fit_image(_png(4000, 4000), "a.gif") is not None  # gifs keep their animation: untouched
    assert tools.fit_image(b"%PDF", "a.pdf") == b"%PDF"


async def test_the_model_sees_a_fitted_picture(tmp_path):
    (tmp_path / "wide.png").write_bytes(_png(5000, 1000))  # small file, big picture
    url = await tools.load_image(LocalEnv(str(tmp_path)), "wide.png")
    assert url.startswith("data:image/png;base64,")
    assert Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).size[0] == tools.FIT_SIDE
