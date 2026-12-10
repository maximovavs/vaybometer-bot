#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression checks for the Cyprus provider-image content guard."""

from __future__ import annotations

from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # type: ignore  # noqa: E402
import image_prompt_cy_scene as scene_prompt  # noqa: E402
import world_en.imagegen as imagegen  # noqa: E402
from world_en import image_content_guard as guard  # noqa: E402
from world_en import pollinations_quest as quest  # noqa: E402
from tools.test_pollinations_quest import TOKEN, Transport  # noqa: E402


@contextmanager
def _quest_fixture(payload: bytes):
    """Use the real client and validator; replace only the HTTP boundary."""
    transport = Transport()
    transport.response = (200, "image/png", payload)
    client = quest.QuestClient()
    with patch.object(quest, "_get", transport), patch.multiple(
        imagegen, _POLLINATIONS_CLIENT=client, POLLINATIONS_TOKEN=TOKEN,
        POLLINATIONS_BASE_URL=quest.BASE_URL, POLLINATIONS_TOKEN_AS_QUERY=False,
    ), patch.dict(os.environ, {"POLLINATIONS_QUEST_ENABLED": "1"}):
        yield client, transport


def _assert_quest_rejection_latched(client, transport, rejected, out_path, horde_calls):
    assert rejected["content_guard"]["valid"] is False
    assert rejected["pollinations_circuit_open"] is True
    assert client.blocked
    assert len(transport.calls) == 4  # key, model, balance, ONE image
    assert len(transport.generations) == 1
    assert out_path.read_bytes() == _landscape_bytes()
    calls_before = list(transport.calls)
    # A new public generation call in this process must skip Pollinations.
    second = imagegen.generate_astro_image_outcome(
        "Cyprus coast and forecast sky", str(out_path.with_name("second-" + out_path.name)), max_backend_calls=2,
    )
    assert second.result is not None
    assert second.result.backend == "stable_horde"
    assert [entry["backend"] for entry in second.backend_attempts] == ["stable_horde"]
    assert len(horde_calls) == 2
    assert transport.calls == calls_before
    assert client.blocked


def _image_bytes(builder) -> bytes:
    image = Image.new("RGB", (512, 512), (135, 175, 190))
    builder(image)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _screen_like_bytes() -> bytes:
    def build(image: Image.Image) -> None:
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 511, 40), fill=(70, 115, 145))
        x = 8
        for index in range(28):
            width = 3 + index % 5
            draw.rectangle(
                (x, 9 + index % 3, x + width, 17 + index % 4),
                fill=(25, 55, 75),
            )
            x += 16 + index % 4
            if x > 500:
                break
        draw.line((0, 39, 511, 39), fill=(210, 225, 230), width=2)
        draw.ellipse((50, 60, 430, 490), fill=(218, 232, 224))
        for index in range(8):
            draw.ellipse(
                (300 + index * 10, 90 + index * 40, 335 + index * 12, 125 + index * 40),
                fill=(70, 120, 140),
            )
        draw.line((80, 350, 350, 260), fill=(240, 120, 150), width=2)

    return _image_bytes(build)



def _provider_branding_bytes() -> bytes:
    def build(image: Image.Image) -> None:
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 511, 275), fill=(125, 160, 185))
        draw.rectangle((0, 275, 511, 511), fill=(58, 105, 132))
        icon_x = 335
        for dx, dy, width, height in (
            (0, 2, 5, 5),
            (7, -3, 5, 5),
            (7, 7, 5, 5),
            (14, 2, 5, 5),
        ):
            draw.rectangle(
                (icon_x + dx, 487 + dy, icon_x + dx + width, 487 + dy + height),
                fill=(245, 245, 245),
            )
        x = 365
        for width in (3, 5, 4, 5, 3, 5, 4, 5, 3, 5, 4, 5, 3, 5, 4, 5):
            draw.rectangle((x, 490, x + width, 499), fill=(245, 245, 245))
            x += width + 3

    return _image_bytes(build)

def _landscape_bytes() -> bytes:
    def build(image: Image.Image) -> None:
        draw = ImageDraw.Draw(image)
        for y in range(280):
            draw.line((0, y, 511, y), fill=(135 + y // 5, 185 + y // 8, 220 + y // 15))
        draw.rectangle((0, 280, 511, 400), fill=(45, 135, 180))
        draw.polygon([(0, 390), (512, 360), (512, 512), (0, 512)], fill=(225, 195, 145))
        for x in range(0, 512, 30):
            draw.line((x, 320, x + 20, 315), fill=(210, 230, 235), width=2)
        draw.ellipse((80, 80, 250, 135), fill=(225, 235, 240))

    return _image_bytes(build)


def _set_env(name: str, value: str | None):
    previous = os.environ.get(name)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value
    return previous


def _restore_env(name: str, previous: str | None) -> None:
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous


def guard_is_installed_on_imagegen_validator() -> None:
    assert getattr(imagegen._validate_generated_image, "_cyprus_content_guard_installed", False)


def screen_like_provider_image_is_rejected_and_removed() -> None:
    previous_guard = _set_env("CY_IMAGE_CONTENT_GUARD", "1")
    previous_min = _set_env("IMAGEGEN_MIN_VALID_BYTES", "128")
    try:
        with tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "screen.png"
            result = imagegen._validate_generated_image(
                backend="pollinations",
                out_path=out_path,
                payload=_screen_like_bytes(),
                status_code=200,
                content_type="image/png",
            )
            assert result is None
            assert not out_path.exists()
            imagegen._set_backend_diagnostics("pollinations", {"error_category": "invalid_image"})
            diagnostics = imagegen._take_backend_diagnostics("pollinations")
            assert diagnostics["error_category"] == "semantic_mismatch"
            assert diagnostics["content_guard"]["reason"] == "screen_or_ui_chrome"
            assert diagnostics["content_guard"]["valid"] is False
    finally:
        _restore_env("CY_IMAGE_CONTENT_GUARD", previous_guard)
        _restore_env("IMAGEGEN_MIN_VALID_BYTES", previous_min)



def provider_branding_watermark_is_rejected_and_removed() -> None:
    previous_guard = _set_env("CY_IMAGE_CONTENT_GUARD", "1")
    previous_min = _set_env("IMAGEGEN_MIN_VALID_BYTES", "128")
    try:
        with tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "provider-branding.png"
            result = imagegen._validate_generated_image(
                backend="pollinations",
                out_path=out_path,
                payload=_provider_branding_bytes(),
                status_code=200,
                content_type="image/png",
            )
            assert result is None
            assert not out_path.exists()
            imagegen._set_backend_diagnostics("pollinations", {})
            diagnostics = imagegen._take_backend_diagnostics("pollinations")
            assert diagnostics["error_category"] == "semantic_mismatch"
            assert diagnostics["content_guard"]["reason"] == "provider_branding_watermark"
            assert diagnostics["content_guard"]["valid"] is False
    finally:
        _restore_env("CY_IMAGE_CONTENT_GUARD", previous_guard)
        _restore_env("IMAGEGEN_MIN_VALID_BYTES", previous_min)

def five_dense_top_rows_are_rejected() -> None:
    original_edge_metrics = guard._edge_metrics
    try:
        guard._edge_metrics = lambda _image: (0.13, 0.04, 3.25, 5)
        with tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "five-dense-rows.png"
            out_path.write_bytes(_landscape_bytes())
            verdict = guard.inspect_provider_image(out_path)
            assert verdict.valid is False
            assert verdict.reason == "screen_or_ui_chrome"
            assert verdict.dense_top_rows == 5
    finally:
        guard._edge_metrics = original_edge_metrics


def production_near_threshold_metrics_are_rejected() -> None:
    original_edge_metrics = guard._edge_metrics
    try:
        guard._edge_metrics = lambda _image: (0.109375, 0.020479, 5.340741, 8)
        with tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "production-near-threshold.png"
            out_path.write_bytes(_landscape_bytes())
            verdict = guard.inspect_provider_image(out_path)
            assert verdict.valid is False
            assert verdict.reason == "screen_or_ui_chrome"
            assert verdict.top_edge_density == 0.109375
            assert verdict.body_edge_density == 0.020479
            assert verdict.top_to_body_edge_ratio == 5.340741
            assert verdict.dense_top_rows == 8
    finally:
        guard._edge_metrics = original_edge_metrics


def ordinary_landscape_provider_image_is_accepted() -> None:
    previous_guard = _set_env("CY_IMAGE_CONTENT_GUARD", "1")
    previous_min = _set_env("IMAGEGEN_MIN_VALID_BYTES", "128")
    try:
        with tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "landscape.png"
            result = imagegen._validate_generated_image(
                backend="pollinations",
                out_path=out_path,
                payload=_landscape_bytes(),
                status_code=200,
                content_type="image/png",
            )
            assert result is not None
            assert out_path.exists()
            imagegen._set_backend_diagnostics("pollinations", {})
            diagnostics = imagegen._take_backend_diagnostics("pollinations")
            assert diagnostics["content_guard"]["valid"] is True
            assert diagnostics["content_guard"]["reason"] == "accepted"
    finally:
        _restore_env("CY_IMAGE_CONTENT_GUARD", previous_guard)
        _restore_env("IMAGEGEN_MIN_VALID_BYTES", previous_min)


def explicit_kill_switch_preserves_technical_validation() -> None:
    previous_guard = _set_env("CY_IMAGE_CONTENT_GUARD", "0")
    previous_min = _set_env("IMAGEGEN_MIN_VALID_BYTES", "128")
    try:
        with tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "screen-disabled.png"
            result = imagegen._validate_generated_image(
                backend="pollinations",
                out_path=out_path,
                payload=_screen_like_bytes(),
                status_code=200,
                content_type="image/png",
            )
            assert result is not None
            assert out_path.exists()
    finally:
        _restore_env("CY_IMAGE_CONTENT_GUARD", previous_guard)
        _restore_env("IMAGEGEN_MIN_VALID_BYTES", previous_min)


def watermarked_pollinations_image_falls_back_to_horde() -> None:
    previous_guard = _set_env("CY_IMAGE_CONTENT_GUARD", "1")
    previous_min = _set_env("IMAGEGEN_MIN_VALID_BYTES", "128")
    old_horde = imagegen._fetch_from_horde
    old_attempts = imagegen.MAX_ATTEMPTS
    old_custom_url = imagegen.CUSTOM_IMAGE_BASE_URL
    horde_calls: list[str] = []

    def fake_horde(_prompt: str, out_path: Path, **_kwargs):
        assert not out_path.exists()  # rejected provider image must already be removed
        horde_calls.append(str(out_path))
        payload = _landscape_bytes()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(payload)
        return imagegen.ImageGenerationResult(
            path=str(out_path),
            backend="stable_horde",
            byte_count=len(payload),
            content_type="image/png",
        )

    try:
        imagegen._fetch_from_horde = fake_horde
        imagegen.MAX_ATTEMPTS = 1
        imagegen.CUSTOM_IMAGE_BASE_URL = ""
        with _quest_fixture(_provider_branding_bytes()) as (client, transport), tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "candidate.png"
            outcome = imagegen.generate_astro_image_outcome(
                "Cyprus coast and forecast sky",
                str(out_path),
                max_backend_calls=2,
            )
            assert outcome.result is not None
            assert outcome.result.backend == "stable_horde"
            assert len(horde_calls) == 1
            assert len(outcome.backend_attempts) == 2
            rejected = outcome.backend_attempts[0]
            assert rejected["backend"] == "pollinations"
            assert rejected["result"] == "failed"
            assert rejected["error_category"] == "semantic_mismatch"
            assert rejected["content_guard"]["reason"] == "provider_branding_watermark"
            _assert_quest_rejection_latched(client, transport, rejected, out_path, horde_calls)
    finally:
        imagegen._fetch_from_horde = old_horde
        imagegen.MAX_ATTEMPTS = old_attempts
        imagegen.CUSTOM_IMAGE_BASE_URL = old_custom_url
        _restore_env("CY_IMAGE_CONTENT_GUARD", previous_guard)
        _restore_env("IMAGEGEN_MIN_VALID_BYTES", previous_min)


def near_threshold_pollinations_image_falls_back_to_horde() -> None:
    previous_guard = _set_env("CY_IMAGE_CONTENT_GUARD", "1")
    previous_min = _set_env("IMAGEGEN_MIN_VALID_BYTES", "128")
    old_horde = imagegen._fetch_from_horde
    old_attempts = imagegen.MAX_ATTEMPTS
    old_custom_url = imagegen.CUSTOM_IMAGE_BASE_URL
    original_edge_metrics = guard._edge_metrics
    horde_calls: list[str] = []

    def fake_horde(_prompt: str, out_path: Path, **_kwargs):
        assert not out_path.exists()  # rejected provider image must already be removed
        horde_calls.append(str(out_path))
        payload = _landscape_bytes()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(payload)
        return imagegen.ImageGenerationResult(
            path=str(out_path),
            backend="stable_horde",
            byte_count=len(payload),
            content_type="image/png",
        )

    try:
        imagegen._fetch_from_horde = fake_horde
        imagegen.MAX_ATTEMPTS = 1
        imagegen.CUSTOM_IMAGE_BASE_URL = ""
        guard._edge_metrics = lambda _image: (0.109375, 0.020479, 5.340741, 8)
        with _quest_fixture(_landscape_bytes()) as (client, transport), tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "near-threshold-candidate.png"
            outcome = imagegen.generate_astro_image_outcome(
                "Cyprus coast and forecast sky",
                str(out_path),
                max_backend_calls=2,
            )
            assert outcome.result is not None
            assert outcome.result.backend == "stable_horde"
            assert len(horde_calls) == 1
            assert len(outcome.backend_attempts) == 2
            rejected = outcome.backend_attempts[0]
            assert rejected["backend"] == "pollinations"
            assert rejected["result"] == "failed"
            assert rejected["error_category"] == "semantic_mismatch"
            assert rejected["content_guard"]["reason"] == "screen_or_ui_chrome"
            assert rejected["content_guard"]["top_edge_density"] == 0.109375
            assert rejected["content_guard"]["dense_top_rows"] == 8
            _assert_quest_rejection_latched(client, transport, rejected, out_path, horde_calls)
    finally:
        guard._edge_metrics = original_edge_metrics
        imagegen._fetch_from_horde = old_horde
        imagegen.MAX_ATTEMPTS = old_attempts
        imagegen.CUSTOM_IMAGE_BASE_URL = old_custom_url
        _restore_env("CY_IMAGE_CONTENT_GUARD", previous_guard)
        _restore_env("IMAGEGEN_MIN_VALID_BYTES", previous_min)


def prompt_rejects_map_and_screen_outputs_and_bumps_cache_version() -> None:
    assert scene_prompt.CYPRUS_VISUAL_PROMPT_VERSION == "cyprus_visual_v10"
    ctx = SimpleNamespace(
        actual_precipitation=False,
        explicit_storm=False,
        visibility_condition="clear",
        visual_forecast_period="representative_daytime",
    )
    scene = SimpleNamespace(diagnostics={})
    items = scene_prompt._negative_items(
        "evening",
        {},
        {"selected_scene": "long_sandy_beach"},
        scene,
        ctx,
    )
    negative = " ; ".join(items).lower()
    for phrase in (
        "no map",
        "no satellite imagery",
        "no cartographic view",
        "no aerial map",
        "no screenshot",
        "no browser or app interface",
        "no ui chrome",
        "no screen capture",
    ):
        assert phrase in negative


def incident_fingerprints_are_pinned() -> None:
    assert guard._INCIDENT_DHASH == "0f1f560b0f150b03"
    assert guard._INCIDENT_PHASH == "d0692ba536263f36"
    assert guard._hamming_hex(guard._INCIDENT_DHASH, "0f1f560b0f150b03") == 0
    assert guard._hamming_hex(guard._INCIDENT_PHASH, "d0692ba536263f36") == 0


def known_incident_fingerprints_remain_rejected() -> None:
    original_dhash = guard._dhash
    original_phash = guard._phash
    original_edge_metrics = guard._edge_metrics
    try:
        guard._dhash = lambda _image, **_kwargs: guard._INCIDENT_DHASH
        guard._phash = lambda _image, **_kwargs: guard._INCIDENT_PHASH
        guard._edge_metrics = lambda _image: (0.01, 0.05, 0.2, 0)
        with tempfile.TemporaryDirectory() as tmp_name:
            out_path = Path(tmp_name) / "known-incident.png"
            out_path.write_bytes(_landscape_bytes())
            verdict = guard.inspect_provider_image(out_path)
            assert verdict.valid is False
            assert verdict.reason == "known_unrelated_incident"
            assert verdict.incident_dhash_distance == 0
            assert verdict.incident_phash_distance == 0
    finally:
        guard._dhash = original_dhash
        guard._phash = original_phash
        guard._edge_metrics = original_edge_metrics


def main() -> None:
    checks = (
        guard_is_installed_on_imagegen_validator,
        screen_like_provider_image_is_rejected_and_removed,
        provider_branding_watermark_is_rejected_and_removed,
        five_dense_top_rows_are_rejected,
        production_near_threshold_metrics_are_rejected,
        ordinary_landscape_provider_image_is_accepted,
        explicit_kill_switch_preserves_technical_validation,
        watermarked_pollinations_image_falls_back_to_horde,
        near_threshold_pollinations_image_falls_back_to_horde,
        prompt_rejects_map_and_screen_outputs_and_bumps_cache_version,
        incident_fingerprints_are_pinned,
        known_incident_fingerprints_remain_rejected,
    )
    for check in checks:
        check()
        print(f"PASS: {check.__name__}")
    print(f"OK: {len(checks)} Cyprus image content guard checks passed")


if __name__ == "__main__":
    main()
