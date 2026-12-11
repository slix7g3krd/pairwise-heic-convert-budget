"""HEIC → JPG 批量转换的业务验收测试：逐条覆盖用户描述的六类故障。

运行：``python3 -m pytest -q``
只依赖标准库与 Pillow；Pillow 缺失时图片用例自动跳过。
"""

from __future__ import annotations

import base64
import io
import random

import pytest

from mobile import pipeline
from mobile.pipeline import (
    BlankOutputError,
    process,
    reset,
    summarize,
)

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageCms  # noqa: E402

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


@pytest.fixture(autouse=True)
def _fresh_pipeline():
    reset()
    yield
    reset()


def _gradient(width=80, height=60, seed=0):
    image = Image.new("RGB", (width, height))
    image.putdata(
        [
            ((x + seed) % 255, (y * 3 + seed) % 255, (x * 2 + y) % 255)
            for y in range(height)
            for x in range(width)
        ]
    )
    return image


def _jpeg(image, **kwargs):
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", **kwargs)
    return buffer.getvalue()


def _write(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return path


# ---------------------------------------------------------------------------
# 接口约定
# ---------------------------------------------------------------------------


def test_api_surface():
    for name in ("prepare", "process", "reset", "summarize"):
        assert callable(getattr(pipeline, name))
    assert pipeline.prepare([]) is None
    assert pipeline.reset() is None


def test_empty_batches():
    assert process([]) == []
    assert process(None) == []
    assert process(()) == []


def test_output_aligned_with_input(tmp_path):
    items = [{"path": str(path)} for path in _twelve_photos(tmp_path)]
    outs = process(items)
    assert len(outs) == len(items)
    assert [o["index"] for o in outs] == list(range(len(items)))


def _twelve_photos(tmp_path):
    paths = []
    for index in range(12):
        image = _gradient(60 + index, 40 + index, seed=index * 5)
        path = _write(tmp_path, f"photo-{index:02d}.jpg", _jpeg(image, quality=95))
        paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# 故障 1：转完变成纯灰
# ---------------------------------------------------------------------------


def test_16bit_grayscale_keeps_gradient(tmp_path):
    image = Image.new("I;16", (64, 64))
    image.putdata([index * 1000 % 65536 for index in range(64 * 64)])
    source = _write(tmp_path, "gray16.png", _png(image))
    out = process([{"path": str(source), "max_bytes": 200_000}])[0]
    assert out["ok"], out["message"]
    low, high = Image.open(out["destination"]).convert("L").getextrema()
    assert high - low > 60


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_alpha_flattened_onto_white(tmp_path):
    image = Image.new("RGBA", (32, 32), (255, 0, 0, 0))
    image.putpixel((5, 5), (0, 0, 255, 255))
    source = _write(tmp_path, "alpha.png", _png(image))
    out = process([{"path": str(source), "max_bytes": 200_000}])[0]
    assert out["ok"], out["message"]
    pixel = Image.open(out["destination"]).convert("RGB").getpixel((0, 0))
    assert all(channel > 240 for channel in pixel)


def test_blank_guard_rejects_degenerate_output():
    source = _gradient(16, 16)
    flat = Image.new("RGB", (16, 16), (5, 5, 5))
    with pytest.raises(BlankOutputError):
        pipeline._verify_not_blank(source, flat)
    pipeline._verify_not_blank(flat, flat)  # 本来就是纯色不算退化


def test_cmyk_converted_to_rgb(tmp_path):
    image = Image.new("CMYK", (24, 24), (0, 180, 180, 0))
    source = _write(tmp_path, "cmyk.jpg", _jpeg(image))
    out = process([{"path": str(source), "max_bytes": 200_000}])[0]
    assert out["ok"], out["message"]
    assert Image.open(out["destination"]).mode == "RGB"


# ---------------------------------------------------------------------------
# 故障 2：竖拍照片躺下
# ---------------------------------------------------------------------------


def test_exif_orientation_rotates_pixels_and_resets_tag(tmp_path):
    portrait = _gradient(40, 80, seed=3)
    exif = Image.Exif()
    exif[0x0112] = 6
    source = _write(tmp_path, "portrait.jpg", _jpeg(portrait, exif=exif.tobytes(), quality=95))
    out = process([{"path": str(source), "max_bytes": 200_000}])[0]
    assert out["ok"], out["message"]
    assert out["orientation_applied"] == 6
    opened = Image.open(out["destination"])
    assert opened.size == (80, 40)
    assert opened.getexif().get(0x0112) in (None, 1)


def test_orientation_from_record_when_exif_missing(tmp_path):
    source = _write(tmp_path, "plain.jpg", _jpeg(_gradient(30, 60), quality=95))
    out = process([{"path": str(source), "orientation": 6, "max_bytes": 200_000}])[0]
    assert out["ok"], out["message"]
    assert Image.open(out["destination"]).size == (60, 30)


def test_orientation_tag_one_is_untouched(tmp_path):
    image = _gradient(50, 30)
    exif = Image.Exif()
    exif[0x0112] = 1
    source = _write(tmp_path, "upright.jpg", _jpeg(image, exif=exif.tobytes(), quality=95))
    out = process([{"path": str(source), "orientation": 6, "max_bytes": 200_000}])[0]
    assert out["ok"]
    assert out["orientation_applied"] == 1
    assert Image.open(out["destination"]).size == (50, 30)


# ---------------------------------------------------------------------------
# 故障 3：同场景一张偏绿一张偏黄
# ---------------------------------------------------------------------------


def test_outputs_embed_srgb_profile(tmp_path):
    source = _write(tmp_path, "plain.jpg", _jpeg(_gradient(), quality=95))
    out = process([{"path": str(source), "max_bytes": 200_000}])[0]
    assert out["ok"]
    assert Image.open(out["destination"]).info.get("icc_profile")


def test_source_icc_profile_converted_to_srgb(tmp_path):
    tagged = _write(tmp_path, "tagged.jpg", _jpeg(_gradient(), quality=95, icc_profile=SRGB))
    plain = _write(tmp_path, "plain.jpg", _jpeg(_gradient(), quality=95))
    out = process([{"path": str(tagged), "max_bytes": 200_000}])[0]
    assert out["ok"]
    assert out["color_converted"] is True
    assert plain.exists()


def test_scene_profile_mismatch_is_reported(tmp_path):
    tagged = _write(tmp_path, "tagged.jpg", _jpeg(_gradient(), quality=95, icc_profile=SRGB))
    plain = _write(tmp_path, "plain.jpg", _jpeg(_gradient(seed=9), quality=95))
    first = process(
        [{"path": str(tagged), "scene_id": "同场景", "max_bytes": 200_000}]
    )[0]
    second = process(
        [{"path": str(plain), "scene_id": "同场景", "max_bytes": 200_000}]
    )[0]
    assert first["ok"] and second["ok"]
    assert "scene_profile_mismatch" in second["warnings"]


# ---------------------------------------------------------------------------
# 故障 4：400K 变 3MB
# ---------------------------------------------------------------------------


def test_explicit_size_budget_respected(tmp_path):
    rnd = random.Random(7)
    noise = Image.new("RGB", (600, 400))
    noise.putdata(
        [(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(600 * 400)]
    )
    source = _write(tmp_path, "big.jpg", _jpeg(noise, quality=100))
    out = process([{"path": str(source), "max_bytes": 120_000, "quality": 95}])[0]
    assert out["ok"], out["message"]
    assert out["size_bytes"] <= 120_000
    assert out["actions"]  # 记录压过质量/尺寸，便于排查


def test_default_budget_never_grows_source(tmp_path):
    source = _write(tmp_path, "photo.jpg", _jpeg(_gradient(900, 700), quality=100))
    out = process([{"path": str(source)}])[0]
    assert out["ok"]
    assert out["size_bytes"] <= source.stat().st_size


# ---------------------------------------------------------------------------
# 故障 5：同一张图转两次被静默跳过
# ---------------------------------------------------------------------------


def test_duplicate_import_is_reported_explicitly(tmp_path):
    source = _write(tmp_path, "one.jpg", _jpeg(_gradient(), quality=95))
    first = process([{"path": str(source), "max_bytes": 200_000}])[0]
    again = process([{"path": str(source), "max_bytes": 200_000}])[0]
    assert first["ok"] and first["status"] == "converted"
    assert again["status"] == "skipped_duplicate"
    assert again["ok"] is False
    assert again["duplicate_of"] == 0
    assert "已经转换过" in again["message"]


def test_reset_allows_reconversion(tmp_path):
    source = _write(tmp_path, "one.jpg", _jpeg(_gradient(), quality=95))
    assert process([{"path": str(source), "max_bytes": 200_000}])[0]["ok"]
    reset()
    second = process([{"path": str(source), "max_bytes": 200_000}])[0]
    assert second["status"] == "converted"


def test_dedupe_can_be_disabled(tmp_path):
    source = _write(tmp_path, "one.jpg", _jpeg(_gradient(), quality=95))
    assert process([{"path": str(source)}], {"dedupe": False})[0]["ok"]
    assert process([{"path": str(source)}], {"dedupe": False})[0]["ok"]


# ---------------------------------------------------------------------------
# 故障 6：第七张格式不支持后全部停住
# ---------------------------------------------------------------------------


def test_unsupported_file_does_not_stop_batch(tmp_path):
    paths = _twelve_photos(tmp_path)
    paths[6] = _write(tmp_path, "broken.heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)
    outs = process([{"path": str(path), "max_bytes": 200_000} for path in paths])
    assert len(outs) == 12
    assert outs[6]["code"] == "unsupported_format"
    assert all(out["ok"] for index, out in enumerate(outs) if index != 6)


def test_corrupt_file_and_missing_file_are_isolated(tmp_path):
    good = _write(tmp_path, "good.jpg", _jpeg(_gradient(), quality=95))
    raw = (tmp_path / "good.jpg").read_bytes()
    corrupt = _write(tmp_path, "corrupt.jpg", raw[: len(raw) // 2])
    outs = process(
        [
            {"path": str(corrupt)},
            {"path": str(tmp_path / "missing.jpg")},
            {"path": str(good), "max_bytes": 200_000},
        ]
    )
    assert [out["status"] for out in outs] == ["failed", "failed", "converted"]
    assert outs[0]["code"] == "decode_failed"
    assert outs[1]["code"] == "source_not_found"


def test_summary_counts_each_status(tmp_path):
    source = _write(tmp_path, "one.jpg", _jpeg(_gradient(), quality=95))
    bad = _write(tmp_path, "bad.heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)
    outs = process([{"path": str(source)}, {"path": str(bad)}])
    summary = summarize(outs)
    assert summary["total"] == 2
    assert summary["converted"] == 1
    assert summary["failed"] == 1
    assert summary["ok"] is False
    assert summary["errors"][0]["code"] == "unsupported_format"
    assert pipeline.last_summary()["total"] == 2


# ---------------------------------------------------------------------------
# 输入形态与不可变性
# ---------------------------------------------------------------------------


def test_bytes_and_base64_inputs(tmp_path):
    data = _jpeg(_gradient(), quality=95)
    out = process([{"data": data, "max_bytes": 200_000}])[0]
    assert out["ok"]
    assert out["destination"] is None  # 没有源路径也不给目标时不写盘
    reset()
    out = process([{"data_base64": base64.b64encode(data).decode(), "max_bytes": 200_000}])[0]
    assert out["ok"]


def test_inputs_not_mutated(tmp_path):
    source = _write(tmp_path, "one.jpg", _jpeg(_gradient(), quality=95))
    item = {"path": str(source), "max_bytes": 200_000, "scene_id": "s"}
    snapshot = dict(item)
    process([item])
    assert item == snapshot


def test_tiny_png_converts(tmp_path):
    source = _write(tmp_path, "tiny.png", PNG_1X1)
    out = process([{"path": str(source)}])[0]
    assert out["ok"], out["message"]


# ---------------------------------------------------------------------------
# 判定口径兼容（模块文档中约定的八类标签）
# ---------------------------------------------------------------------------


def test_probe_record_maps_to_label():
    outs = process([{"values": values} for values in ([1, 2, 3], [0] * 9, [47] * 9)])
    assert [out["label"] for out in outs] == [sum(values) % 8 for values in ([1, 2, 3], [0] * 9, [47] * 9)]
    assert all(set(out) == {"label"} for out in outs)


def test_probe_results_are_deterministic_and_reset_stable():
    payloads = [{"values": [index % 48] * 9} for index in range(200)]
    first = process(payloads)
    second = process(payloads)
    reset()
    third = process(payloads)
    assert first == second == third


def test_record_with_values_and_path_is_business_item(tmp_path):
    source = _write(tmp_path, "one.jpg", _jpeg(_gradient(), quality=95))
    out = process([{"values": [1, 2, 3], "path": str(source)}])[0]
    assert out["status"] == "converted"
