import io
import os
from pathlib import Path

import pytest
from conftest import make_image
from PIL import Image

from ashywall.services import image_probe
from ashywall.services.image_probe import ImageProbeError, probe_image
from ashywall.services.thumbnails import (
    THUMBNAIL_SIZE,
    ThumbnailCache,
    decode_for_display,
    render_preview,
)


@pytest.mark.parametrize("extension", ["png", "jpg", "webp", "avif"])
def test_probe_reads_real_dimensions(tmp_path: Path, extension: str) -> None:
    path = make_image(tmp_path / f"wide.{extension}", (320, 180))
    info = probe_image(path)
    assert (info.width, info.height) == (320, 180)


def test_probe_applies_exif_rotation(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[image_probe.EXIF_ORIENTATION_TAG] = 6  # Rotated 90 degrees.
    path = make_image(tmp_path / "rotated.jpg", (300, 100), exif=exif)
    info = probe_image(path)
    assert (info.width, info.height) == (100, 300)


def test_file_name_does_not_decide_format(tmp_path: Path) -> None:
    path = make_image(tmp_path / "actually-png.jpg", (16, 9), format="PNG")
    assert probe_image(path).image_format == "PNG"


def test_corrupted_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "broken.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0 definitely not a jpeg" * 10)
    with pytest.raises(ImageProbeError):
        probe_image(path)


def test_disallowed_format_is_rejected(tmp_path: Path) -> None:
    path = make_image(tmp_path / "anim.gif", (16, 16), format="GIF")
    with pytest.raises(ImageProbeError):
        probe_image(path)


def test_pixel_limit_is_checked_before_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_image(tmp_path / "big.jpg", (200, 200))
    monkeypatch.setattr(image_probe, "MAX_PIXELS", 199 * 199)
    with pytest.raises(ImageProbeError, match="Unsupported image size"):
        probe_image(path)


def test_truncated_image_fails_at_decode(tmp_path: Path) -> None:
    source = make_image(tmp_path / "full.png", (400, 300))
    truncated = tmp_path / "truncated.png"
    truncated.write_bytes(source.read_bytes()[:200])
    cache = ThumbnailCache(tmp_path / "thumbs")
    with pytest.raises(ImageProbeError):
        cache.ensure(truncated, truncated.stat().st_size, truncated.stat().st_mtime_ns)
    assert not any((tmp_path / "thumbs").rglob("*"))  # No partial files left behind.


def test_thumbnail_is_cached_and_bounded(tmp_path: Path) -> None:
    source = make_image(tmp_path / "huge.png", (2400, 1200))
    cache = ThumbnailCache(tmp_path / "thumbs")
    stat = source.stat()
    first = cache.ensure(source, stat.st_size, stat.st_mtime_ns)
    with Image.open(first) as thumb:
        assert max(thumb.size) == THUMBNAIL_SIZE
        assert thumb.size == (THUMBNAIL_SIZE, THUMBNAIL_SIZE // 2)
    first_mtime = first.stat().st_mtime_ns
    assert cache.ensure(source, stat.st_size, stat.st_mtime_ns) == first
    assert first.stat().st_mtime_ns >= first_mtime
    # A modified source gets a different cache entry.
    assert cache.path_for(source, stat.st_size, stat.st_mtime_ns + 1) != first


def test_transparent_images_are_flattened(tmp_path: Path) -> None:
    path = tmp_path / "alpha.png"
    Image.new("RGBA", (40, 20), (255, 0, 0, 0)).save(path)
    with Image.open(io.BytesIO(render_preview(path))) as preview:
        assert preview.mode == "RGB"


def test_prune_removes_least_recently_used(tmp_path: Path) -> None:
    cache = ThumbnailCache(tmp_path / "thumbs", max_bytes=10_000)
    paths = []
    for index in range(5):
        path = cache.root / "aa" / f"{index}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 4000)
        os.utime(path, ns=(index * 10**9, index * 10**9))
        paths.append(path)
    removed = cache.prune()
    assert removed == 3
    assert [path.exists() for path in paths] == [False, False, False, True, True]


def test_prune_keeps_transfers_in_progress(tmp_path: Path) -> None:
    cache = ThumbnailCache(tmp_path / "thumbs", max_bytes=1000)
    partial = cache.root / ".abc.part"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"x" * 5000)
    assert cache.total_size() == 0
    assert cache.prune() == 0
    assert partial.exists()
    # A leftover from a crash is old and gets removed.
    os.utime(partial, ns=(0, 0))
    assert cache.prune() == 1


def test_display_decoding_keeps_full_size(tmp_path: Path) -> None:
    path = make_image(tmp_path / "big.png", (3000, 1000))
    image = decode_for_display(path)
    assert (image.width, image.height, image.mode) == (3000, 1000, "RGB")


def test_display_decoding_applies_orientation_and_limit(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[image_probe.EXIF_ORIENTATION_TAG] = 6
    path = make_image(tmp_path / "rotated.jpg", (400, 100), exif=exif)
    image = decode_for_display(path)
    assert image.size == (100, 400)
    reduced = decode_for_display(path, max_pixels=10_000)
    assert reduced.size == (50, 200)


def test_package_licenses_are_read_as_declared() -> None:
    from ashywall.services.package_owner import PACKAGE_NAME, parse_licenses

    info = (
        "Name            : comm-wallpapers-gnome\n"
        "Licenses        : MIT\n"
        "Groups          : None\n"
    )
    assert parse_licenses(info) == ("MIT",)
    assert parse_licenses("Licenses        : GPL-2.0-or-later  LGPL-2.1\n") == (
        "GPL-2.0-or-later",
        "LGPL-2.1",
    )
    assert parse_licenses("Licenses        : None\n") == ()
    assert parse_licenses("Name : x\n") == ()
    assert PACKAGE_NAME.match("comm-wallpapers-gnome")
    assert not PACKAGE_NAME.match("../etc")


def _png_header_claiming(path: Path, size: tuple[int, int]) -> Path:
    """A tiny PNG whose header announces ``size``: only the header is ever read."""
    import struct
    import zlib

    make_image(path, (8, 8))
    data = bytearray(path.read_bytes())
    ihdr = bytes(data[12:16]) + struct.pack(">II", *size) + bytes(data[24:29])
    data[16:24] = struct.pack(">II", *size)
    data[29:33] = struct.pack(">I", zlib.crc32(ihdr))
    path.write_bytes(bytes(data))
    return path


def test_formats_decoded_whole_have_a_lower_pixel_limit(tmp_path: Path) -> None:
    huge = _png_header_claiming(tmp_path / "huge.png", (10000, 7000))
    with pytest.raises(ImageProbeError, match="Unsupported image size"):
        probe_image(huge)
    assert probe_image(_png_header_claiming(tmp_path / "8k.png", (7680, 4320)))


def test_jpeg_keeps_the_larger_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_image(tmp_path / "wide.jpg", (300, 200))
    monkeypatch.setattr(image_probe, "MAX_UNSCALED_PIXELS", 100)
    assert probe_image(path).width == 300
    with pytest.raises(ImageProbeError):
        probe_image(make_image(tmp_path / "wide.png", (300, 200)))


def test_memory_can_be_released_at_any_time() -> None:
    from ashywall.ui.background_tasks import release_memory

    release_memory()


def test_sixteen_bit_grayscale_keeps_its_tones(tmp_path: Path) -> None:
    path = tmp_path / "gray16.png"
    image = Image.new("I;16", (64, 64))
    image.putdata([32768] * (64 * 64))  # Mid gray.
    image.save(path)
    with Image.open(io.BytesIO(render_preview(path))) as preview:
        red, _green, _blue = preview.convert("RGB").getpixel((10, 10))
    assert 110 < red < 145  # Not clipped to white.


def test_thumbnail_cache_stays_bounded_while_running(tmp_path: Path) -> None:
    cache = ThumbnailCache(tmp_path / "thumbs", max_bytes=200_000)
    for index in range(30):
        source = tmp_path / f"{index}.png"
        Image.frombytes("RGB", (400, 200), os.urandom(400 * 200 * 3)).save(source)
        stat = source.stat()
        cache.ensure(source, stat.st_size, stat.st_mtime_ns)
    # Pruned as it goes (noisy thumbnails are ~30 kB), not only at the next start.
    assert cache.total_size() <= 200_000 * 1.2


def test_a_missing_file_is_an_access_error_not_a_bad_image(tmp_path: Path) -> None:
    from ashywall.services.image_probe import ImageAccessError

    with pytest.raises(ImageAccessError):
        image_probe.open_image(tmp_path / "unmounted.png")
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(ImageProbeError) as refused:
        image_probe.open_image(bad)
    assert not isinstance(refused.value, ImageAccessError)
