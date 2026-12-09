#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline recovery checks for Cyprus provider health and local weather cards."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import inspect
import json
import os
import re
from pathlib import Path
import tempfile
import types

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

telegram_stub = types.ModuleType("telegram")
telegram_stub.Bot = object
telegram_stub.constants = types.SimpleNamespace(ParseMode=types.SimpleNamespace(HTML="HTML"))
sys.modules.setdefault("telegram", telegram_stub)

pendulum_stub = types.ModuleType("pendulum")
pendulum_stub.DateTime = object
sys.modules.setdefault("pendulum", pendulum_stub)

imghdr_stub = types.ModuleType("imghdr")
imghdr_stub.what = lambda *args, **kwargs: None
sys.modules.setdefault("imghdr", imghdr_stub)

from PIL import Image, ImageDraw  # type: ignore  # noqa: E402

import cyprus_visual_dedup  # noqa: E402
import cyprus_image_recovery  # noqa: E402
import daily_ai_presentation  # noqa: E402
import cyprus_provider_image_qa  # noqa: E402
from cyprus_provider_image_qa import evaluate_cyprus_provider_image_qa  # noqa: E402
from cyprus_image_recovery import (  # noqa: E402
    LOCAL_INFORMATIVE_COVER_BRANDING,
    LOCAL_INFORMATIVE_COVER_VERSION,
    load_provider_health,
    mark_provider_duplicate,
    provider_health_exclusions,
    provider_health_path,
    record_provider_attempts,
    render_local_informative_cover,
    write_provider_health,
)
import safe_test_post as safe_module  # noqa: E402
import world_en.imagegen as imagegen  # noqa: E402


MESSAGE = """🌅 Кипр сегодня (15.07.2026)
✨ VayboMeter: 6.8/10 — с оговорками; жара и порывы у моря.
🏙 Лимассол — 34/26 °C • переменная облачность • ветер 8 м/с, порывы 14 м/с • 🌊 27°C
🏙 Ларнака — 35/25 °C • локальная облачность • ветер 7 м/с, порывы 13 м/с • 🌊 27°C
⚠️ Нюанс: локальные осадки возможны ближе к внутренним районам.
✅ План: раннее море, днём тень и вода.
#Кипр #погода #здоровье
"""


EVENING_MESSAGE = """🌅 Кипр завтра (16.07.2026)
✨ VayboMeter завтра: 6.8/10 — с оговорками; жара и порывы у моря.
🏙 Лимассол — 34/26 °C • переменная облачность • ветер 8 м/с, порывы 14 м/с • 🌊 27°C
🏙 Ларнака — 35/25 °C • локальная облачность • ветер 7 м/с, порывы 13 м/с • 🌊 27°C
⚠️ Нюанс: локальные осадки возможны ближе к внутренним районам.
🌕 Полнолуние — 100% освещённости.
✅ План завтра: море до усиления ветра, затем тень и вода.
#Кипр #погода #здоровье
"""


PROBLEM_EVENING_MESSAGE = """🌅 Кипр завтра (20.07.2026)
🏙 Никосия — 38/24 °C • жарко • переменная облачность
🏙 Лимассол — 33/24 °C • переменная облачность • ветер 8 м/с, порывы до 15 м/с • 🌊 28°C
🏙 Ларнака — 32/24 °C • облачно • ветер 7 м/с • 🌊 29°C
✅ План завтра: тень в центре, у моря проверить порывы.
#Кипр #погода
"""


AIR_ONLY_MESSAGE = """🌅 Кипр завтра (22.07.2026)
🏭 Воздух сейчас: AQI 25 · хороший.
✅ План завтра: обычные дела и прогулка.
#Кипр #погода
"""


CLEAR_AIR_MESSAGE = AIR_ONLY_MESSAGE.replace("🏭", "🏙 Лимассол: ясно.\n🏭", 1)


ISLAND_GUST_MESSAGE = """🌅 Кипр завтра (23.07.2026)
🏙 Никосия — 36/24 °C • переменная облачность • порывы до 17.5 м/с.
✅ План завтра: проверить порывы перед выездом.
#Кипр #погода
"""


LONGEST_HOTTEST_CITY_MESSAGE = """🌅 Кипр завтра (24.07.2026)
🏙 Айя-Напа — 39.5/27 °C • жарко • переменная облачность.
🏙 Никосия — 38/25 °C • жарко.
✅ План завтра: тень и вода в жаркие часы.
#Кипр #погода
"""


def _write_dhash_fixture(path: Path, *, flipped_rows: int) -> None:
    rows: list[int] = []
    for row in range(8):
        if row < flipped_rows:
            rows.extend((220, 20, 40, 60, 80, 100, 120, 140, 160))
        else:
            rows.extend((0, 20, 40, 60, 80, 100, 120, 140, 160))
    image = Image.new("L", (9, 8))
    image.putdata(rows)
    image = image.resize((288, 256), Image.Resampling.NEAREST).convert("RGB")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PPM")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_valid_image_receipt(
    target_date: str,
    post_type: str,
    *,
    message_id: int = 7001,
) -> Path:
    path = safe_module._cy_image_receipt_path(target_date, post_type)
    safe_module._cy_write_json_atomic(
        path,
        {
            "target_date": target_date,
            "post_type": post_type,
            "chat_type": "production",
            "telegram_message_id": message_id,
            "sha256": "a" * 64,
            "selected_scene": "fixture_scene",
            "sent_at_utc": "2026-07-15T18:00:00Z",
        },
    )
    return path


def _write_valid_text_receipt(target_date: str, post_type: str) -> Path:
    path = safe_module._cy_text_receipt_path(target_date, post_type)
    safe_module._cy_write_json_atomic(
        path,
        {
            "target_date": target_date,
            "post_type": post_type,
            "chat_type": "production",
            "telegram_message_ids": [6001],
            "text_chunk_count": 1,
            "sent_at_utc": "2026-07-15T17:59:00Z",
        },
    )
    return path


def local_informative_cover_is_valid_deterministic_and_factual() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        first = render_local_informative_cover(
            MESSAGE,
            target_date="2026-07-15",
            post_type="morning",
            output_path=tmp / "first.png",
            minimum_bytes=12000,
        )
        second = render_local_informative_cover(
            MESSAGE,
            target_date="2026-07-15",
            post_type="morning",
            output_path=tmp / "second.png",
            minimum_bytes=12000,
        )
        evening = render_local_informative_cover(
            PROBLEM_EVENING_MESSAGE,
            target_date="2026-07-20",
            post_type="evening",
            output_path=tmp / "evening.png",
            minimum_bytes=12000,
        )
        first_path = Path(first["path"])
        second_path = Path(second["path"])
        evening_path = Path(evening["path"])
        assert first_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert first_path.stat().st_size > 12000
        assert _sha256(first_path) == _sha256(second_path)
        assert _sha256(first_path) != _sha256(evening_path)

        required_metadata = {
            "renderer_version",
            "catalog_version",
            "branding",
            "branding_bbox",
            "curated_scenario",
            "curated_asset_id",
            "curated_pool",
            "visual_forecast_period",
            "primary_weather",
            "hazards",
            "scene_focus",
            "headline",
            "primary_fact",
            "secondary_fact",
            "tertiary_fact",
            "actual_precipitation",
            "explicit_storm",
            "severe_wind",
            "rendered_text",
            "palette",
            "cache_key",
        }
        assert required_metadata <= set(first["metadata"])
        assert required_metadata <= set(evening["metadata"])
        assert first["metadata"]["renderer_version"] == LOCAL_INFORMATIVE_COVER_VERSION
        assert first["metadata"]["catalog_version"] == "cy_curated_fallback_v1"
        assert first["metadata"]["curated_asset_id"].startswith("cy_")
        assert evening["metadata"]["headline"] == "КИПР ЗАВТРА"
        assert evening["metadata"]["primary_fact"] == "🔥 ДО 38° В НИКОСИИ"
        assert evening["metadata"]["secondary_fact"] == "💨 ПОРЫВЫ ДО 15 М/С У МОРЯ"
        assert evening["metadata"]["actual_precipitation"] == "false"
        assert evening["metadata"]["explicit_storm"] == "false"
        assert evening["metadata"]["severe_wind"] == "true"
        assert evening["metadata"]["curated_scenario"] in {"hot", "strong_wind"}

        with Image.open(first_path) as image:
            assert image.size == (1080, 1350)
            assert image.format == "PNG"
            assert image.info["backend"] == "local_informative_cover"
            assert image.info["target_date"] == "2026-07-15"
            assert image.info["post_type"] == "morning"
            assert image.info["curated_asset_id"] == first["metadata"]["curated_asset_id"]
            image.verify()
        with Image.open(evening_path) as image:
            assert image.size == (1080, 1350)
            assert image.info["post_type"] == "evening"
            assert image.info["catalog_version"] == "cy_curated_fallback_v1"
            image.verify()

        assert safe_module._cy_image_caption(
            "morning",
            "2026-07-16",
            test_label=False,
            current_date=dt.date(2026, 7, 16),
        ) == "Визуальный вайб сегодняшнего дня на Кипре 🌊"
        assert safe_module._cy_image_caption(
            "evening",
            "2026-07-16",
            test_label=False,
            current_date=dt.date(2026, 7, 15),
        ) == "Визуальный вайб погоды на Кипре завтра 🌊"

def informative_cover_long_facts_fit_pixel_bounds() -> None:
    fixtures = (
        ("air", CLEAR_AIR_MESSAGE, "🏭 ВОЗДУХ СЕЙЧАС: AQI 25 · ХОРОШИЙ"),
        ("gust", ISLAND_GUST_MESSAGE, "💨 ПОРЫВЫ ДО 17.5 М/С НА ОСТРОВЕ"),
        ("hottest", LONGEST_HOTTEST_CITY_MESSAGE, "🔥 ДО 39.5° · АЙЯ-НАПА"),
        ("three", PROBLEM_EVENING_MESSAGE, "🔥 ДО 38° В НИКОСИИ"),
    )
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        rendered: dict[str, dict[str, object]] = {}
        for name, message, expected_fact in fixtures:
            result = render_local_informative_cover(
                message,
                target_date=f"2026-07-{22 + len(rendered):02d}",
                post_type="evening",
                output_path=tmp / f"{name}.png",
                minimum_bytes=12000,
            )
            rendered[name] = result
            metadata = result["metadata"]
            full_facts = {
                metadata["primary_fact"],
                metadata["secondary_fact"],
                metadata["tertiary_fact"],
            }
            assert expected_fact in full_facts
            layout = json.loads(metadata["fact_layout"])
            assert 1 <= len(layout) <= 3
            assert {item["source_fact"] for item in layout} == {
                re.sub(r"^[^\wА-ЯЁ+]+\s*", "", fact, flags=re.I)
                for fact in full_facts
                if fact
            }
            with Image.open(result["path"]) as image:
                assert image.size == (1080, 1350)
                assert image.format == "PNG"
                assert image.info["fact_layout"] == metadata["fact_layout"]
            for item in layout:
                assert 1 <= len(item["lines"]) <= 2
                assert len(item["origins"]) == len(item["lines"])
                for x, y in item["origins"]:
                    assert 38 <= x <= 762
                    assert 828 <= y <= 1232

        repeat = render_local_informative_cover(
            PROBLEM_EVENING_MESSAGE,
            target_date="2026-07-25",
            post_type="evening",
            output_path=tmp / "three-repeat.png",
            minimum_bytes=12000,
        )
        assert _sha256(Path(rendered["three"]["path"])) == _sha256(Path(repeat["path"]))
        assert rendered["three"]["metadata"]["rain_graphics"] == "false"
        assert rendered["three"]["metadata"]["storm_graphics"] == "false"

def local_cover_graphics_and_cache_follow_confirmed_facts() -> None:
    dry_storm = """🌅 Кипр завтра (21.07.2026)
⚠️ Официальное предупреждение: штормовой ветер у побережья, без осадков.
🏙 Пафос — 29/23 °C • облачно • порывы до 16 м/с.
"""
    rain = """🌅 Кипр завтра (21.07.2026)
🏙 Пафос — 29/23 °C • дождь • порывы до 16 м/с.
"""
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        dry = render_local_informative_cover(
            dry_storm,
            target_date="2026-07-21",
            post_type="evening",
            output_path=tmp / "dry.png",
            minimum_bytes=12000,
        )
        wet = render_local_informative_cover(
            rain,
            target_date="2026-07-21",
            post_type="evening",
            output_path=tmp / "wet.png",
            minimum_bytes=12000,
        )
        changed = render_local_informative_cover(
            PROBLEM_EVENING_MESSAGE.replace("38/24", "37/24"),
            target_date="2026-07-20",
            post_type="evening",
            output_path=tmp / "changed.png",
            minimum_bytes=12000,
        )
        baseline = render_local_informative_cover(
            PROBLEM_EVENING_MESSAGE,
            target_date="2026-07-20",
            post_type="evening",
            output_path=tmp / "baseline.png",
            minimum_bytes=12000,
        )
        assert dry["metadata"]["storm_graphics"] == "true"
        assert dry["metadata"]["rain_graphics"] == "false"
        assert "🌧" not in dry["metadata"]["rendered_text"]
        assert wet["metadata"]["actual_precipitation"] == "true"
        assert wet["metadata"]["rain_graphics"] == "true"
        assert "ДОЖДЬ МЕСТАМИ" in wet["metadata"]["rendered_text"]
        assert changed["metadata"]["cache_key"] != baseline["metadata"]["cache_key"]


def provider_health_is_date_and_namespace_scoped() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        old_root = os.environ.get("CY_IMAGE_PROVIDER_HEALTH_DIR")
        os.environ["CY_IMAGE_PROVIDER_HEALTH_DIR"] = tmp_name
        try:
            health = load_provider_health("2099-07-15", "morning", "test")
            record_provider_attempts(
                health,
                [
                    {
                        "backend": "stable_horde",
                        "result": "failed",
                        "error_category": "invalid_image",
                    }
                ],
                run_id="fixture-run",
            )
            mark_provider_duplicate(
                health,
                "pollinations",
                dhash="0000393f47c6b62e",
                phash="d2a4af9a406f70bc",
                stuck=True,
                run_id="fixture-run",
            )
            test_path = write_provider_health(health)
            assert test_path == provider_health_path("2099-07-15", "morning", "test")
            assert provider_health_exclusions(load_provider_health("2099-07-15", "morning", "test")) == {
                "pollinations"
            }
            stored = load_provider_health("2099-07-15", "morning", "test")
            assert stored["providers"]["stable_horde"]["invalid_response_count"] == 1
            assert stored["providers"]["stable_horde"]["consecutive_failures"] == 1
            assert not provider_health_path("2099-07-15", "morning", "prod").exists()
            next_day = load_provider_health("2099-07-16", "morning", "test")
            assert provider_health_exclusions(next_day) == set()
        finally:
            if old_root is None:
                os.environ.pop("CY_IMAGE_PROVIDER_HEALTH_DIR", None)
            else:
                os.environ["CY_IMAGE_PROVIDER_HEALTH_DIR"] = old_root


def primary_evening_incident_sends_local_visual_before_text() -> None:
    async def run_case(tmp: Path) -> None:
        old_env = {name: os.environ.get(name) for name in (
            "CHANNEL_ID",
            "CY_SAFE_IMAGE_DIR",
            "CY_IMG_MIN_BYTES",
            "CY_IMAGE_DELIVERY_DIR",
            "CY_TEXT_DELIVERY_DIR",
            "CY_IMAGE_DIAGNOSTICS_DIR",
            "CY_IMAGE_PROVIDER_HEALTH_DIR",
            "GITHUB_RUN_ID",
            "GITHUB_RUN_ATTEMPT",
        )}
        old_token = safe_module.TOKEN
        old_bot = safe_module.Bot
        old_outcome = imagegen.generate_astro_image_outcome_with_exclusions
        old_availability = imagegen.configured_image_backends
        old_prod_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH
        old_test_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH

        history_path = tmp / "cyprus_visual_history_prod.json"
        test_history_path = tmp / "cyprus_visual_history_test.json"
        seed_path = tmp / "seed.ppm"
        _write_dhash_fixture(seed_path, flipped_rows=0)
        history_path.write_text(
            json.dumps(
                [
                    {
                        "date": "2026-07-15",
                        "post_type": "evening",
                        "sha256": cyprus_visual_dedup.sha256_file(seed_path),
                        "perceptual_hash": cyprus_visual_dedup.dhash_file(seed_path),
                        "phash": cyprus_visual_dedup.phash_file(seed_path),
                        "selected_scene": "open_beach_horizon",
                        "composition": "open horizon",
                        "visual_archetype": "beach_eye_level",
                        "prompt_version": "fixture",
                        "cache_key": "fixture-seed",
                        "style_name": "fixture",
                    }
                ],
                ensure_ascii=False,
            ),
            "utf-8",
        )
        test_history_path.write_text("[]", "utf-8")

        calls = {"pollinations": 0, "stable_horde": 0}
        photo_calls: list[dict] = []

        def fake_outcome(
            _prompt: str,
            requested_path: str,
            *,
            excluded_backends=None,
            backend_call_limits=None,
            **_kwargs,
        ):
            limits = dict(backend_call_limits or {})
            path = Path(requested_path)
            if calls == {"pollinations": 0, "stable_horde": 0}:
                assert limits["pollinations"] == 2
                assert limits["stable_horde"] == 3
                calls["pollinations"] += 2
                calls["stable_horde"] += 1
                _write_dhash_fixture(path, flipped_rows=3)
                attempts = [
                    {
                        "backend": "pollinations",
                        "result": "failed",
                        "http_status": 500,
                        "content_type": "application/json",
                        "payload_byte_count": 58,
                        "error_category": "server_error",
                    },
                    {
                        "backend": "stable_horde",
                        "result": "failed",
                        "http_status": 200,
                        "submission_result": "accepted",
                        "request_id": "fixture-horde-invalid-1",
                        "configured_key_rejected": True,
                        "anonymous_retry_used": True,
                        "initial_http_status": 401,
                        "horde_img_payload_kind": "base64",
                        "horde_img_source_length": 124,
                        "horde_img_downloaded_byte_count": 92,
                        "horde_img_validation_result": "rejected_image_validation",
                        "image_validation_failure": "Pillow/signature/content validation failed",
                        "error_category": "invalid_image",
                    },
                    {
                        "backend": "pollinations",
                        "result": "success",
                        "http_status": 200,
                        "content_type": "image/jpeg",
                        "payload_byte_count": path.stat().st_size,
                    },
                ]
                result = types.SimpleNamespace(
                    path=str(path),
                    backend="pollinations",
                    byte_count=path.stat().st_size,
                    backend_attempts=attempts,
                )
                return types.SimpleNamespace(
                    result=result,
                    backend_attempts=attempts,
                    error_type="",
                    error_message="",
                    exhausted=False,
                    actual_backend_call_count=3,
                )
            horde_limit = int(limits.get("stable_horde", 0) or 0)
            if horde_limit > 0:
                assert limits.get("pollinations", 0) == 0
                assert horde_limit == 2
                calls["stable_horde"] += 2
                attempts = [
                    {
                        "backend": "stable_horde",
                        "result": "failed",
                        "http_status": 200,
                        "submission_result": "accepted",
                        "request_id": f"fixture-horde-invalid-{index + 2}",
                        "configured_key_rejected": True,
                        "anonymous_retry_used": True,
                        "initial_http_status": 401,
                        "horde_img_payload_kind": "base64",
                        "horde_img_source_length": 124,
                        "horde_img_downloaded_byte_count": 92,
                        "horde_img_validation_result": "rejected_image_validation",
                        "image_validation_failure": "Pillow/signature/content validation failed",
                        "error_category": "invalid_image",
                    }
                    for index in range(2)
                ]
                return types.SimpleNamespace(
                    result=None,
                    backend_attempts=attempts,
                    error_type="InvalidImage",
                    error_message="Stable Horde decoded a 92-byte invalid image payload",
                    exhausted=True,
                    actual_backend_call_count=2,
                )
            return types.SimpleNamespace(
                result=None,
                backend_attempts=[],
                error_type="NoBackendsAvailable",
                error_message="all configured image backends are excluded or exhausted",
                exhausted=True,
                actual_backend_call_count=0,
            )

        class FakeBot:
            def __init__(self, token: str) -> None:
                assert token == "fixture-token"

            async def send_photo(self, **kwargs):
                photo_calls.append(
                    {
                        "chat_id": kwargs["chat_id"],
                        "caption": kwargs["caption"],
                        "photo_bytes": kwargs["photo"].read(),
                    }
                )
                return types.SimpleNamespace(message_id=81602)

        try:
            os.environ.update(
                {
                    "CHANNEL_ID": "777",
                    "CY_SAFE_IMAGE_DIR": str(tmp / "images"),
                    "CY_IMG_MIN_BYTES": "12000",
                    "CY_IMAGE_DELIVERY_DIR": str(tmp / "cy_image_delivery"),
                    "CY_TEXT_DELIVERY_DIR": str(tmp / "cy_text_delivery"),
                    "CY_IMAGE_DIAGNOSTICS_DIR": str(tmp / "cy_image_diagnostics"),
                    "CY_IMAGE_PROVIDER_HEALTH_DIR": str(tmp / "cy_image_provider_health"),
                    "GITHUB_RUN_ID": "29424885298",
                    "GITHUB_RUN_ATTEMPT": "1",
                }
            )
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = history_path
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = test_history_path
            safe_module.TOKEN = "fixture-token"
            safe_module.Bot = FakeBot
            imagegen.generate_astro_image_outcome_with_exclusions = fake_outcome
            imagegen.configured_image_backends = lambda **_kwargs: {
                "configured_backends": ["pollinations", "stable_horde"],
                "available_backends": ["pollinations", "stable_horde"],
                "unconfigured_backends": ["custom"],
            }

            text_path = safe_module._cy_text_receipt_path("2026-07-16", "evening")
            assert not text_path.exists()

            result = await safe_module._build_safe_test_image(
                EVENING_MESSAGE,
                "evening",
                generate_image=True,
                send_image_to_test=False,
                send_image_to_chat=True,
                image_chat_id=777,
                image_only_recovery=False,
            )
            assert result["result"] == "sent"
            assert result["backend"] == "local_informative_cover"
            assert calls == {"pollinations": 2, "stable_horde": 3}
            assert len(photo_calls) == 1
            assert photo_calls[0]["chat_id"] == 777
            assert photo_calls[0]["caption"] == safe_module._cy_image_caption(
                "evening",
                "2026-07-16",
                test_label=False,
            )
            assert photo_calls[0]["photo_bytes"].startswith(b"\x89PNG\r\n\x1a\n")
            assert not text_path.exists()

            receipt_path = safe_module._cy_image_receipt_path("2026-07-16", "evening")
            receipt = json.loads(receipt_path.read_text("utf-8"))
            assert receipt["backend"] == "local_informative_cover"
            assert receipt["selected_scene"] == "local_informative_cover"
            assert receipt["composition"] == "informative_cover"
            assert receipt["visual_archetype"] == "factual_weather_cover"
            assert receipt["telegram_message_id"] == 81602
            assert receipt["sha256"] == _sha256(Path(result["path"]))

            health_path = provider_health_path("2026-07-16", "evening", "prod")
            health = json.loads(health_path.read_text("utf-8"))
            pollinations = health["providers"]["pollinations"]
            assert pollinations["repeated_dhash"]
            assert pollinations["repeated_phash"]
            assert pollinations["duplicate_count"] >= 1
            assert health["providers"]["stable_horde"]["invalid_response_count"] >= 3
            assert not provider_health_path("2026-07-16", "evening", "test").exists()

            diagnostics = json.loads(
                (tmp / "cy_image_diagnostics" / "2026-07-16-evening" / "image_result.json").read_text("utf-8")
            )
            assert diagnostics["image_result"] == "sent"
            assert diagnostics["selected_backend"] == "local_informative_cover"
            assert diagnostics["provider_call_counts"] == {
                "pollinations": 2,
                "stable_horde": 3,
                "custom": 0,
            }
            assert diagnostics["valid_candidate_count"] == 1
            assert diagnostics["duplicate_candidate_count"] == 1
            assert diagnostics["provider_failure_count"] == 4
            assert diagnostics["local_fallback_generated"] is True
            assert diagnostics["configured_backends"] == ["pollinations", "stable_horde"]
            assert diagnostics["unconfigured_backends"] == ["custom"]
            horde_attempts = [
                backend_attempt
                for selected in diagnostics["selected_scene_attempts"]
                for backend_attempt in selected.get("backend_attempts", [])
                if backend_attempt.get("backend") == "stable_horde"
            ]
            assert len(horde_attempts) == 3
            assert horde_attempts[0]["configured_key_rejected"] is True
            assert horde_attempts[0]["anonymous_retry_used"] is True
            assert horde_attempts[0]["initial_http_status"] == 401
            assert all(item["horde_img_downloaded_byte_count"] == 92 for item in horde_attempts)
            local_attempt = diagnostics["selected_scene_attempts"][-1]
            assert local_attempt["primary_fallback_allowed"] is True
            assert local_attempt["recovery_fallback_allowed"] is False
            assert local_attempt["local_metadata"]["renderer_version"] == LOCAL_INFORMATIVE_COVER_VERSION
            assert local_attempt["local_metadata"]["rendered_text"]

            # F.2: the local cover must not be reported as a network provider, and the
            # lifecycle state must say plainly that the local fallback was selected.
            assert diagnostics["actual_renderer"] == "local_informative_cover"
            assert diagnostics["actual_provider"] == ""
            assert diagnostics["fallback_state"] == "local_selected"
            assert diagnostics["error_stage"] == "none"

            # F.2: receipt, history and diagnostics must share one canonical identity.
            history_entries = json.loads(history_path.read_text("utf-8"))
            local_history = [
                entry
                for entry in history_entries
                if str(entry.get("selected_scene")) == "local_informative_cover"
            ]
            assert len(local_history) == 1
            for field in ("selected_scene", "composition", "visual_archetype"):
                assert local_history[0][field] == receipt[field], field
            assert local_history[0]["cache_key"] == receipt["cache_key"]
            assert diagnostics["prompt_metadata"]["cache_key"] == receipt["cache_key"]

            # F.2 follow-up: the local cover owns its identity. The network style name
            # and network decision_id must not survive into the local decision.
            local_metadata = diagnostics["prompt_metadata"]
            assert local_metadata["style_name"] == "local_informative_cover"
            assert receipt["style_name"] == local_metadata["style_name"]
            if "style_name" in local_history[0]:
                assert local_history[0]["style_name"] == receipt["style_name"]

            # G.1: the local cover carries the technical macro and never inherits the
            # network macro, across metadata, diagnostics, history and receipt.
            assert local_metadata["scene_macro_family"] == "local_cover"
            assert receipt["scene_macro_family"] == "local_cover"
            assert local_history[0]["scene_macro_family"] == "local_cover"
            network_macros = {
                str(entry.get("scene_macro_family") or "")
                for entry in history_entries
                if str(entry.get("selected_scene")) != "local_informative_cover"
            }
            assert "local_cover" not in network_macros
            assert local_metadata["scene_macro_family"] not in {
                macro for macro in network_macros if macro
            }

            local_decision_id = local_metadata["decision_id"]
            assert local_decision_id
            assert diagnostics["decision_id"] == local_decision_id

            # No network decision_id may leak into the local diagnostics. Rebuild the
            # network decisions this run actually produced and prove none of them match.
            import image_prompt_cy_scene as scene_module

            network_decision_ids = {
                scene_module.build_cyprus_visual_decision(
                    EVENING_MESSAGE,
                    post_type="evening",
                    variation_attempt=attempt,
                ).decision_id
                for attempt in range(4)
            }
            assert local_decision_id not in network_decision_ids
            assert local_metadata["cache_key"].startswith(LOCAL_INFORMATIVE_COVER_VERSION)

            # The local renderer's own cache key must stay byte-for-byte unchanged.
            with tempfile.TemporaryDirectory() as probe_dir:
                probe = cyprus_image_recovery.render_local_informative_cover(
                    EVENING_MESSAGE,
                    target_date="2026-07-16",
                    post_type="evening",
                    output_path=Path(probe_dir) / "probe.png",
                    minimum_bytes=12000,
                )
            assert probe["metadata"]["cache_key"] == local_metadata["cache_key"]
            assert probe["metadata"]["renderer_version"] == LOCAL_INFORMATIVE_COVER_VERSION
            # G.1 must not touch the local renderer version or its cache identity.
            assert LOCAL_INFORMATIVE_COVER_VERSION == "cy_curated_fallback_v1"
            assert "scene_macro_family" not in probe["metadata"]

            amain_source = inspect.getsource(safe_module.main)
            image_index = amain_source.index("image_result, image_status = await _cy_generate_image_for_current_post()")
            recovery_return_index = amain_source.index("if args.image_only_recovery:", image_index)
            text_send_index = amain_source.index("await _send_telegram_text_chunks(", recovery_return_index)
            assert image_index < recovery_return_index < text_send_index

            calls_after_send = dict(calls)
            second = await safe_module._build_safe_test_image(
                EVENING_MESSAGE,
                "evening",
                generate_image=True,
                send_image_to_test=False,
                send_image_to_chat=True,
                image_chat_id=777,
                image_only_recovery=True,
            )
            assert second["result"] == "skipped_receipt_exists"
            assert calls == calls_after_send
            assert len(photo_calls) == 1

            # Recovery still requires a successful text receipt; primary image-first does not.
            receipt_path.unlink()
            third = await safe_module._build_safe_test_image(
                EVENING_MESSAGE,
                "evening",
                generate_image=True,
                send_image_to_test=False,
                send_image_to_chat=True,
                image_chat_id=777,
                image_only_recovery=True,
            )
            assert third["result"] == "skipped_no_text_receipt"
            assert calls == calls_after_send
            assert len(photo_calls) == 1
        finally:
            safe_module.TOKEN = old_token
            safe_module.Bot = old_bot
            imagegen.generate_astro_image_outcome_with_exclusions = old_outcome
            imagegen.configured_image_backends = old_availability
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = old_prod_history
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = old_test_history
            for name, value in old_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    with tempfile.TemporaryDirectory() as tmp_name:
        asyncio.run(run_case(Path(tmp_name)))


def image_receipt_recheck_closes_primary_and_recovery_send_race() -> None:
    async def run_case(
        case_dir: Path,
        *,
        receipt_during_generation: bool = False,
        existing_receipt: str = "",
        send_to_test: bool = False,
        image_only_recovery: bool = False,
    ) -> tuple[dict[str, object], list[dict[str, object]], dict[str, object]]:
        history_prod = case_dir / "history-prod.json"
        history_test = case_dir / "history-test.json"
        history_prod.parent.mkdir(parents=True, exist_ok=True)
        history_prod.write_text("[]", encoding="utf-8")
        history_test.write_text("[]", encoding="utf-8")
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = history_prod
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = history_test

        os.environ.update(
            {
                "CHANNEL_ID": "777",
                "CHANNEL_ID_TEST": "778",
                "CY_SAFE_IMAGE_DIR": str(case_dir / "images"),
                "CY_IMG_MIN_BYTES": "12000",
                "CY_IMAGE_DELIVERY_DIR": str(case_dir / "image-receipts"),
                "CY_TEXT_DELIVERY_DIR": str(case_dir / "text-receipts"),
                "CY_IMAGE_DIAGNOSTICS_DIR": str(case_dir / "diagnostics"),
                "CY_IMAGE_PROVIDER_HEALTH_DIR": str(case_dir / "provider-health"),
            }
        )

        if existing_receipt == "valid":
            _write_valid_image_receipt("2026-07-16", "evening")
        elif existing_receipt == "invalid":
            safe_module._cy_write_json_atomic(
                safe_module._cy_image_receipt_path("2026-07-16", "evening"),
                {
                    "target_date": "2026-07-15",
                    "post_type": "evening",
                    "chat_type": "production",
                    "telegram_message_id": 0,
                    "sent_at_utc": "",
                },
            )
        if image_only_recovery:
            _write_valid_text_receipt("2026-07-16", "evening")

        photo_calls: list[dict[str, object]] = []

        def successful_outcome(_prompt: str, requested_path: str, **_kwargs):
            if receipt_during_generation:
                _write_valid_image_receipt("2026-07-16", "evening", message_id=7002)
            path = Path(requested_path)
            _write_dhash_fixture(path, flipped_rows=2)
            backend_attempts = [
                {
                    "backend": "pollinations",
                    "result": "success",
                    "http_status": 200,
                    "content_type": "image/jpeg",
                    "payload_byte_count": path.stat().st_size,
                }
            ]
            generated = types.SimpleNamespace(
                path=str(path),
                backend="pollinations",
                byte_count=path.stat().st_size,
                backend_attempts=backend_attempts,
            )
            return types.SimpleNamespace(
                result=generated,
                backend_attempts=backend_attempts,
                error_type="",
                error_message="",
                exhausted=False,
                actual_backend_call_count=1,
            )

        class FakeBot:
            def __init__(self, token: str) -> None:
                assert token == "fixture-token"

            async def send_photo(self, **kwargs):
                photo_calls.append(
                    {
                        "chat_id": kwargs["chat_id"],
                        "caption": kwargs["caption"],
                        "photo_bytes": kwargs["photo"].read(),
                    }
                )
                return types.SimpleNamespace(message_id=9101)

        safe_module.Bot = FakeBot
        imagegen.generate_astro_image_outcome_with_exclusions = successful_outcome
        imagegen.configured_image_backends = lambda **_kwargs: {
            "configured_backends": ["pollinations"],
            "available_backends": ["pollinations"],
            "unconfigured_backends": ["stable_horde", "custom"],
        }

        result = await safe_module._build_safe_test_image(
            EVENING_MESSAGE,
            "evening",
            generate_image=True,
            send_image_to_test=send_to_test,
            send_image_to_chat=not send_to_test,
            image_chat_id=None if send_to_test else 777,
            image_only_recovery=image_only_recovery,
        )
        diagnostics = json.loads(
            (
                case_dir
                / "diagnostics"
                / "2026-07-16-evening"
                / "image_result.json"
            ).read_text(encoding="utf-8")
        )
        return result, photo_calls, diagnostics

    env_names = (
        "CHANNEL_ID",
        "CHANNEL_ID_TEST",
        "CY_SAFE_IMAGE_DIR",
        "CY_IMG_MIN_BYTES",
        "CY_IMAGE_DELIVERY_DIR",
        "CY_TEXT_DELIVERY_DIR",
        "CY_IMAGE_DIAGNOSTICS_DIR",
        "CY_IMAGE_PROVIDER_HEALTH_DIR",
    )
    old_env = {name: os.environ.get(name) for name in env_names}
    old_token = safe_module.TOKEN
    old_bot = safe_module.Bot
    old_outcome = imagegen.generate_astro_image_outcome_with_exclusions
    old_availability = imagegen.configured_image_backends
    old_prod_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH
    old_test_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH
    safe_module.TOKEN = "fixture-token"
    try:
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)

            primary_race, primary_photos, primary_diag = asyncio.run(
                run_case(root / "primary-race", receipt_during_generation=True)
            )
            assert primary_race["result"] == "skipped_receipt_appeared_during_generation"
            assert primary_photos == []
            assert primary_diag["image_result"] == "skipped_receipt_appeared_during_generation"
            assert primary_diag["selected_backend"] == "pollinations"

            ordinary, ordinary_photos, ordinary_diag = asyncio.run(
                run_case(root / "ordinary")
            )
            assert ordinary["result"] == "sent"
            assert len(ordinary_photos) == 1
            assert ordinary_diag["image_result"] == "sent"
            assert safe_module.is_valid_cy_image_receipt("2026-07-16", "evening")

            test_send, test_photos, test_diag = asyncio.run(
                run_case(root / "test-send", existing_receipt="valid", send_to_test=True)
            )
            assert test_send["result"] == "sent"
            assert len(test_photos) == 1 and test_photos[0]["chat_id"] == 778
            assert test_diag["image_result"] == "sent"

            stale, stale_photos, stale_diag = asyncio.run(
                run_case(root / "stale-receipt", existing_receipt="invalid")
            )
            assert stale["result"] == "sent"
            assert len(stale_photos) == 1
            assert stale_diag["image_result"] == "sent"
            assert safe_module.is_valid_cy_image_receipt("2026-07-16", "evening")

            recovery_race, recovery_photos, recovery_diag = asyncio.run(
                run_case(
                    root / "recovery-race",
                    receipt_during_generation=True,
                    image_only_recovery=True,
                )
            )
            assert recovery_race["result"] == "skipped_receipt_appeared_during_generation"
            assert recovery_photos == []
            assert recovery_diag["image_result"] == "skipped_receipt_appeared_during_generation"
            assert safe_module.cy_morning_image_phase_for_result(
                recovery_race["result"]
            ) == "image_skipped"
    finally:
        safe_module.TOKEN = old_token
        safe_module.Bot = old_bot
        imagegen.generate_astro_image_outcome_with_exclusions = old_outcome
        imagegen.configured_image_backends = old_availability
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = old_prod_history
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = old_test_history
        for name, value in old_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def informative_cover_failure_falls_through_to_text_without_stale_image() -> None:
    async def run_case(tmp: Path) -> None:
        env_names = (
            "CHANNEL_ID",
            "CY_SAFE_IMAGE_DIR",
            "CY_IMG_MIN_BYTES",
            "CY_IMAGE_DELIVERY_DIR",
            "CY_TEXT_DELIVERY_DIR",
            "CY_IMAGE_DIAGNOSTICS_DIR",
            "CY_IMAGE_PROVIDER_HEALTH_DIR",
        )
        old_env = {name: os.environ.get(name) for name in env_names}
        old_token = safe_module.TOKEN
        old_bot = safe_module.Bot
        old_outcome = imagegen.generate_astro_image_outcome_with_exclusions
        old_availability = imagegen.configured_image_backends
        old_renderer = cyprus_image_recovery.render_local_informative_cover
        old_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH
        photo_calls: list[dict[str, object]] = []
        text_calls: list[dict[str, object]] = []

        def exhausted_outcome(_prompt: str, _path: str, *, backend_call_limits=None, **_kwargs):
            attempts: list[dict[str, object]] = []
            for backend in ("pollinations", "stable_horde"):
                for _ in range(int((backend_call_limits or {}).get(backend, 0) or 0)):
                    attempts.append(
                        {
                            "backend": backend,
                            "result": "failed",
                            "error_category": "server_error",
                            "error_type": "FixtureProviderExhausted",
                        }
                    )
            return types.SimpleNamespace(
                result=None,
                backend_attempts=attempts,
                error_type="FixtureProviderExhausted",
                error_message="all fixture providers exhausted",
                exhausted=True,
                actual_backend_call_count=len(attempts),
            )

        def fail_renderer(*_args, **_kwargs):
            raise RuntimeError("fixture informative cover renderer failed")

        class FakeBot:
            def __init__(self, token: str) -> None:
                self.token = token

            async def send_photo(self, **kwargs):
                photo_calls.append(kwargs)
                return types.SimpleNamespace(message_id=81001)

            async def send_message(self, **kwargs):
                text_calls.append(kwargs)
                return types.SimpleNamespace(message_id=82000 + len(text_calls))

        try:
            os.environ.update(
                {
                    "CHANNEL_ID": "777",
                    "CY_SAFE_IMAGE_DIR": str(tmp / "images"),
                    "CY_IMG_MIN_BYTES": "12000",
                    "CY_IMAGE_DELIVERY_DIR": str(tmp / "cy_image_delivery"),
                    "CY_TEXT_DELIVERY_DIR": str(tmp / "cy_text_delivery"),
                    "CY_IMAGE_DIAGNOSTICS_DIR": str(tmp / "cy_image_diagnostics"),
                    "CY_IMAGE_PROVIDER_HEALTH_DIR": str(tmp / "cy_image_provider_health"),
                }
            )
            history = tmp / "history.json"
            history.write_text("[]", "utf-8")
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = history
            stale_path = tmp / "images" / "local_informative_cover_2026-07-16_evening.png"
            stale_path.parent.mkdir(parents=True, exist_ok=True)
            stale_path.write_bytes(b"stale-image-must-not-send")
            safe_module.TOKEN = "fixture-token"
            safe_module.Bot = FakeBot
            imagegen.generate_astro_image_outcome_with_exclusions = exhausted_outcome
            imagegen.configured_image_backends = lambda **_kwargs: {
                "configured_backends": ["pollinations", "stable_horde"],
                "available_backends": ["pollinations", "stable_horde"],
                "unconfigured_backends": ["custom"],
            }
            cyprus_image_recovery.render_local_informative_cover = fail_renderer

            result = await safe_module._build_safe_test_image(
                EVENING_MESSAGE,
                "evening",
                generate_image=True,
                send_image_to_test=False,
                send_image_to_chat=True,
                image_chat_id=777,
                image_only_recovery=False,
            )
            assert result["result"] == "failed_non_fatal"
            assert photo_calls == []
            assert not safe_module._cy_image_receipt_path("2026-07-16", "evening").exists()
            assert stale_path.read_bytes() == b"stale-image-must-not-send"

            bot = FakeBot("fixture-token")
            message_ids = await safe_module._send_telegram_text_chunks(
                bot,
                chat_id=777,
                chunks=["<b>Кипр завтра</b>\n✅ План завтра: текст опубликован."],
                add_test_label=False,
            )
            assert message_ids == [82001]
            assert len(text_calls) == 1
        finally:
            safe_module.TOKEN = old_token
            safe_module.Bot = old_bot
            imagegen.generate_astro_image_outcome_with_exclusions = old_outcome
            imagegen.configured_image_backends = old_availability
            cyprus_image_recovery.render_local_informative_cover = old_renderer
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = old_history
            for name, value in old_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    with tempfile.TemporaryDirectory() as tmp_name:
        asyncio.run(run_case(Path(tmp_name)))


def local_cover_reuses_precomputed_context_without_reparse() -> None:
    """The canonical context must reach the renderer, which must not parse again."""
    from visual_context_cy import parse_visual_context_cy as real_parse

    precomputed = real_parse(EVENING_MESSAGE, post_type="evening")
    visibility_metadata = {
        "visibility_condition": "clear",
        "source": "fixture-provenance",
    }

    def _explode(*_args, **_kwargs):
        raise AssertionError("local cover parsed the visual context a second time")

    old_parse = cyprus_image_recovery.parse_visual_context_cy
    cyprus_image_recovery.parse_visual_context_cy = _explode
    try:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            reused = render_local_informative_cover(
                EVENING_MESSAGE,
                target_date="2026-07-16",
                post_type="evening",
                output_path=tmp / "reused.png",
                minimum_bytes=12000,
                visual_context=precomputed,
                visibility_metadata=visibility_metadata,
            )
    finally:
        cyprus_image_recovery.parse_visual_context_cy = old_parse

    metadata = reused["metadata"]
    assert metadata["visual_context_reused"] == "true"
    assert metadata["visibility_metadata_provided"] == "true"
    assert json.loads(metadata["visibility_metadata"]) == visibility_metadata
    assert metadata["visibility_condition"] == str(precomputed.visibility_condition)

    # The same factual inputs must keep the previous local cache key: provenance is
    # diagnostics-only and is appended after the cache key is computed.
    with tempfile.TemporaryDirectory() as tmp_name:
        legacy = render_local_informative_cover(
            EVENING_MESSAGE,
            target_date="2026-07-16",
            post_type="evening",
            output_path=Path(tmp_name) / "legacy.png",
            minimum_bytes=12000,
        )
    assert legacy["metadata"]["cache_key"] == metadata["cache_key"]
    assert legacy["metadata"]["renderer_version"] == LOCAL_INFORMATIVE_COVER_VERSION
    assert legacy["metadata"]["visual_context_reused"] == "false"


def canonical_decision_is_not_rebuilt_after_provider_success() -> None:
    """One decision per candidate: provider, dedup, history and receipt share it."""
    import image_prompt_cy_scene

    async def run_case(tmp: Path) -> None:
        old_env = {name: os.environ.get(name) for name in (
            "CHANNEL_ID",
            "CY_SAFE_IMAGE_DIR",
            "CY_IMG_MIN_BYTES",
            "CY_IMAGE_DELIVERY_DIR",
            "CY_TEXT_DELIVERY_DIR",
            "CY_IMAGE_DIAGNOSTICS_DIR",
            "CY_IMAGE_PROVIDER_HEALTH_DIR",
        )}
        old_token = safe_module.TOKEN
        old_bot = safe_module.Bot
        old_outcome = imagegen.generate_astro_image_outcome_with_exclusions
        old_availability = imagegen.configured_image_backends
        old_builder = image_prompt_cy_scene.build_cyprus_visual_decision
        old_prod_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH
        old_test_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH

        history_path = tmp / "cyprus_visual_history_prod.json"
        history_path.write_text("[]", "utf-8")
        test_history_path = tmp / "cyprus_visual_history_test.json"
        test_history_path.write_text("[]", "utf-8")

        builder_calls: list[dict] = []
        provider_prompts: list[str] = []
        dedup_identity: list[dict] = []

        def counting_builder(*args, **kwargs):
            decision = old_builder(*args, **kwargs)
            builder_calls.append(
                {
                    "variation_attempt": kwargs.get("variation_attempt"),
                    "decision_id": decision.decision_id,
                    "prompt": decision.prompt,
                    "style_name": decision.style_name,
                }
            )
            return decision

        def fake_outcome(prompt: str, requested_path: str, **_kwargs):
            provider_prompts.append(prompt)
            path = Path(requested_path).with_suffix(".ppm")
            _write_dhash_fixture(path, flipped_rows=7)
            attempts = [
                {
                    "backend": "pollinations",
                    "result": "success",
                    "http_status": 200,
                    "payload_byte_count": path.stat().st_size,
                }
            ]
            result = types.SimpleNamespace(
                path=str(path),
                backend="pollinations",
                byte_count=path.stat().st_size,
                backend_attempts=attempts,
            )
            return types.SimpleNamespace(
                result=result,
                backend_attempts=attempts,
                error_type="",
                error_message="",
                exhausted=False,
                actual_backend_call_count=1,
            )

        real_evaluate = safe_module.evaluate_cyprus_visual_candidate if hasattr(
            safe_module, "evaluate_cyprus_visual_candidate"
        ) else cyprus_visual_dedup.evaluate_cyprus_visual_candidate
        old_evaluate = cyprus_visual_dedup.evaluate_cyprus_visual_candidate

        def recording_evaluate(image_path, **kwargs):
            dedup_identity.append(
                {
                    "selected_scene": kwargs.get("selected_scene"),
                    "composition": kwargs.get("composition"),
                    "visual_archetype": kwargs.get("visual_archetype"),
                    "prompt_version": kwargs.get("prompt_version"),
                }
            )
            return old_evaluate(image_path, **kwargs)

        class FakeBot:
            def __init__(self, token: str) -> None:
                assert token == "fixture-token"

            async def send_photo(self, **kwargs):
                kwargs["photo"].read()
                return types.SimpleNamespace(message_id=90210)

        try:
            os.environ.update(
                {
                    "CHANNEL_ID": "777",
                    "CY_SAFE_IMAGE_DIR": str(tmp / "images"),
                    "CY_IMG_MIN_BYTES": "10",
                    "CY_IMAGE_DELIVERY_DIR": str(tmp / "cy_image_delivery"),
                    "CY_TEXT_DELIVERY_DIR": str(tmp / "cy_text_delivery"),
                    "CY_IMAGE_DIAGNOSTICS_DIR": str(tmp / "cy_image_diagnostics"),
                    "CY_IMAGE_PROVIDER_HEALTH_DIR": str(tmp / "cy_image_provider_health"),
                }
            )
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = history_path
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = test_history_path
            safe_module.TOKEN = "fixture-token"
            safe_module.Bot = FakeBot
            imagegen.generate_astro_image_outcome_with_exclusions = fake_outcome
            imagegen.configured_image_backends = lambda **_kwargs: {
                "configured_backends": ["pollinations"],
                "available_backends": ["pollinations"],
                "unconfigured_backends": [],
            }
            image_prompt_cy_scene.build_cyprus_visual_decision = counting_builder
            cyprus_visual_dedup.evaluate_cyprus_visual_candidate = recording_evaluate

            result = await safe_module._build_safe_test_image(
                EVENING_MESSAGE,
                "evening",
                generate_image=True,
                send_image_to_test=False,
                send_image_to_chat=True,
                image_chat_id=777,
                image_only_recovery=False,
            )
            # Resolve receipt path while the fixture environment is still active.
            receipt_path = safe_module._cy_image_receipt_path("2026-07-16", "evening")
        finally:
            image_prompt_cy_scene.build_cyprus_visual_decision = old_builder
            cyprus_visual_dedup.evaluate_cyprus_visual_candidate = old_evaluate
            imagegen.generate_astro_image_outcome_with_exclusions = old_outcome
            imagegen.configured_image_backends = old_availability
            safe_module.TOKEN = old_token
            safe_module.Bot = old_bot
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = old_prod_history
            cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = old_test_history
            for name, value in old_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

        assert result["result"] == "sent"
        # Exactly one decision was built for the single accepted candidate.
        assert len(builder_calls) == 1, builder_calls
        decision_id = builder_calls[0]["decision_id"]
        assert decision_id

        metadata = result["metadata"]
        assert metadata["decision_id"] == decision_id

        # The provider received exactly the decision's prompt, unmodified.
        assert len(provider_prompts) == 1
        assert provider_prompts[0] == builder_calls[0]["prompt"]
        assert result["style_name"] == builder_calls[0]["style_name"]

        # Dedup ran on the identity carried by that same decision.
        assert dedup_identity
        assert dedup_identity[0]["selected_scene"] == metadata["selected_scene"]
        assert dedup_identity[0]["composition"] == metadata["composition"]
        assert dedup_identity[0]["visual_archetype"] == metadata["visual_archetype"]

        # History, receipt and diagnostics all report that identity.
        receipt = json.loads(receipt_path.read_text("utf-8"))
        history_entries = json.loads(history_path.read_text("utf-8"))
        assert len(history_entries) == 1
        diagnostics = json.loads(
            (tmp / "cy_image_diagnostics" / "2026-07-16-evening" / "image_result.json").read_text("utf-8")
        )
        for field in ("selected_scene", "composition", "visual_archetype", "cache_key"):
            assert receipt[field] == metadata[field], field
            assert history_entries[0][field] == metadata[field], field
        assert receipt["style_name"] == metadata["style_name"]
        assert diagnostics["decision_id"] == decision_id
        assert diagnostics["prompt_metadata"]["cache_key"] == metadata["cache_key"]

        # A real network image must not be attributed to the local renderer.
        assert diagnostics["actual_provider"] == "pollinations"
        assert diagnostics["actual_renderer"] == ""
        assert diagnostics["fallback_state"] == "network_fallback_not_used"
        assert diagnostics["error_stage"] == "none"
        assert diagnostics["routing_inputs"]["primary_weather"] == metadata["primary_weather"]
        assert "blocked_scenes" in diagnostics["cooldown_inputs"]
        assert "blocked_macro_families" in diagnostics["cooldown_inputs"]

        # G.1: a network image carries a real macro family, shared by receipt/history.
        from cyprus_visual_policy import cyprus_scene_macro_family

        network_macro = metadata["scene_macro_family"]
        assert network_macro == cyprus_scene_macro_family(metadata["selected_scene"])
        assert network_macro not in {"local_cover", "unknown"}
        assert receipt["scene_macro_family"] == network_macro
        assert history_entries[0]["scene_macro_family"] == network_macro

    with tempfile.TemporaryDirectory() as tmp_name:
        asyncio.run(run_case(Path(tmp_name)))


def _run_stage_failure_case(
    tmp: Path,
    *,
    break_telegram: bool = False,
    break_history: bool = False,
    break_receipt: bool = False,
    break_receipt_after_first: bool = False,
    break_local_renderer: bool = False,
    force_provider_failure: bool = False,
    seed_local_exact_history: bool = False,
    repeat_after_failure: bool = False,
    repeat_recovery: bool = False,
    break_presentation: bool = False,
    semantic_qa_evaluator: object = False,
    message: str = EVENING_MESSAGE,
    seed_stale_provider_cache: bool = False,
) -> dict:
    """Drive _build_safe_test_image with one lifecycle stage failing; return diagnostics.

    Everything is stubbed: no Telegram, no provider and no network access.
    """
    import image_prompt_cy_scene  # noqa: F401  (kept local, mirrors production import)

    old_env = {name: os.environ.get(name) for name in (
        "CHANNEL_ID",
        "CY_SAFE_IMAGE_DIR",
        "CY_IMG_MIN_BYTES",
        "CY_IMAGE_DELIVERY_DIR",
        "CY_TEXT_DELIVERY_DIR",
        "CY_IMAGE_DIAGNOSTICS_DIR",
        "CY_IMAGE_PROVIDER_HEALTH_DIR",
    )}
    old_token = safe_module.TOKEN
    old_bot = safe_module.Bot
    old_outcome = imagegen.generate_astro_image_outcome_with_exclusions
    old_availability = imagegen.configured_image_backends
    old_record = cyprus_visual_dedup.record_cyprus_visual_publication
    old_renderer = cyprus_image_recovery.render_local_informative_cover
    old_presentation = daily_ai_presentation.render_branded_ai_presentation
    old_atomic = safe_module._cy_write_json_atomic
    old_receipt_writer = safe_module._cy_write_image_delivery_receipt
    old_prod_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH
    old_test_history = cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH

    history_path = tmp / "cyprus_visual_history_prod.json"
    history_path.write_text("[]", "utf-8")
    test_history_path = tmp / "cyprus_visual_history_test.json"
    test_history_path.write_text("[]", "utf-8")

    def fake_outcome(_prompt: str, requested_path: str, **_kwargs):
        if break_local_renderer or force_provider_failure:
            # Force the network path to fail so the local fallback is reached.
            return types.SimpleNamespace(
                result=None,
                backend_attempts=[{"backend": "pollinations", "result": "failed"}],
                error_type="BackendFailed",
                error_message="fixture provider failure",
                exhausted=True,
                actual_backend_call_count=1,
            )
        path = Path(requested_path).with_suffix(".ppm")
        _write_dhash_fixture(path, flipped_rows=11)
        attempts = [{"backend": "pollinations", "result": "success", "http_status": 200}]
        return types.SimpleNamespace(
            result=types.SimpleNamespace(
                path=str(path),
                backend="pollinations",
                byte_count=path.stat().st_size,
                backend_attempts=attempts,
            ),
            backend_attempts=attempts,
            error_type="",
            error_message="",
            exhausted=False,
            actual_backend_call_count=1,
        )

    photo_calls = 0

    class FakeBot:
        def __init__(self, token: str) -> None:
            self.token = token

        async def send_photo(self, **kwargs):
            nonlocal photo_calls
            photo_calls += 1
            kwargs["photo"].read()
            if break_telegram:
                raise RuntimeError("fixture telegram send failure")
            return types.SimpleNamespace(message_id=4242)

    def failing_record(**_kwargs):
        raise RuntimeError("fixture history write failure")

    def failing_renderer(*_args, **_kwargs):
        raise RuntimeError("fixture local renderer failure")

    def failing_presentation(*_args, **_kwargs):
        raise RuntimeError("fixture presentation renderer failure")

    image_receipt_writes = 0

    def guarded_atomic(path, payload):
        if break_receipt and "cy_image_delivery" in str(path):
            raise RuntimeError("fixture receipt write failure")
        return old_atomic(path, payload)

    def guarded_receipt_writer(path, payload):
        nonlocal image_receipt_writes
        image_receipt_writes += 1
        if break_receipt_after_first and image_receipt_writes > 1:
            raise RuntimeError("fixture receipt enrichment failure")
        return old_receipt_writer(path, payload)

    try:
        os.environ.update(
            {
                "CHANNEL_ID": "777",
                "CY_SAFE_IMAGE_DIR": str(tmp / "images"),
                "CY_IMG_MIN_BYTES": "10",
                "CY_IMAGE_DELIVERY_DIR": str(tmp / "cy_image_delivery"),
                "CY_TEXT_DELIVERY_DIR": str(tmp / "cy_text_delivery"),
                "CY_IMAGE_DIAGNOSTICS_DIR": str(tmp / "cy_image_diagnostics"),
                "CY_IMAGE_PROVIDER_HEALTH_DIR": str(tmp / "cy_image_provider_health"),
            }
        )
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = history_path
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = test_history_path
        if seed_local_exact_history:
            from image_prompt_cy_scene import build_visual_context_cy

            canonical_seed_context = build_visual_context_cy(
                EVENING_MESSAGE,
                post_type="evening",
                visibility_metadata=None,
            )
            seeded = render_local_informative_cover(
                EVENING_MESSAGE,
                target_date="2026-07-16",
                post_type="evening",
                output_path=tmp / "seed-local-cover.png",
                minimum_bytes=10,
                visual_context=canonical_seed_context,
                visibility_metadata=None,
            )
            seeded_sha = hashlib.sha256(Path(seeded["path"]).read_bytes()).hexdigest()
            history_path.write_text(
                json.dumps(
                    [
                        {
                            "date": "2026-07-15",
                            "post_type": "morning",
                            "sha256": seeded_sha,
                            "selected_scene": "local_informative_cover",
                        }
                    ]
                ),
                "utf-8",
            )
        safe_module.TOKEN = "fixture-token"
        safe_module.Bot = FakeBot
        imagegen.generate_astro_image_outcome_with_exclusions = fake_outcome
        imagegen.configured_image_backends = lambda **_kwargs: {
            "configured_backends": ["pollinations"],
            "available_backends": ["pollinations"],
            "unconfigured_backends": [],
        }
        if break_history:
            cyprus_visual_dedup.record_cyprus_visual_publication = failing_record
            safe_module.record_cyprus_visual_publication = failing_record
        if break_local_renderer:
            cyprus_image_recovery.render_local_informative_cover = failing_renderer
        if break_presentation:
            daily_ai_presentation.render_branded_ai_presentation = failing_presentation
        if break_receipt:
            safe_module._cy_write_json_atomic = guarded_atomic
        if break_receipt_after_first:
            safe_module._cy_write_image_delivery_receipt = guarded_receipt_writer

        if seed_stale_provider_cache:
            decision = image_prompt_cy_scene.build_cyprus_visual_decision(message, post_type="evening")
            stale_path = safe_module._cy_safe_image_output_path(decision.style_name)
            stale_path.parent.mkdir(parents=True, exist_ok=True)
            stale_path.write_bytes(b"stale-provider-image-must-not-be-reused")

        result = asyncio.run(
            safe_module._build_safe_test_image(
                message,
                "evening",
                generate_image=True,
                send_image_to_test=False,
                send_image_to_chat=True,
                image_chat_id=777,
                image_only_recovery=False,
                provider_semantic_qa_evaluator=semantic_qa_evaluator,
            )
        )
        if seed_stale_provider_cache:
            assert stale_path.read_bytes() == b"stale-provider-image-must-not-be-reused"
        diagnostics = json.loads(
            (tmp / "cy_image_diagnostics" / "2026-07-16-evening" / "image_result.json").read_text("utf-8")
        )
        receipt_path = tmp / "cy_image_delivery" / "2026-07-16-evening.json"
        receipt = json.loads(receipt_path.read_text("utf-8")) if receipt_path.exists() else None
        history_entries = json.loads(history_path.read_text("utf-8"))
        repeat_result = None
        if repeat_after_failure:
            if repeat_recovery:
                _write_valid_text_receipt("2026-07-16", "evening")
            cyprus_visual_dedup.record_cyprus_visual_publication = old_record
            safe_module.record_cyprus_visual_publication = old_record
            safe_module._cy_write_image_delivery_receipt = old_receipt_writer
            repeat_result = asyncio.run(
                safe_module._build_safe_test_image(
                    message,
                    "evening",
                    generate_image=True,
                    send_image_to_test=False,
                    send_image_to_chat=True,
                    image_chat_id=777,
                    image_only_recovery=repeat_recovery,
                    provider_semantic_qa_evaluator=semantic_qa_evaluator,
                )
            )
    finally:
        cyprus_visual_dedup.record_cyprus_visual_publication = old_record
        safe_module.record_cyprus_visual_publication = old_record
        cyprus_image_recovery.render_local_informative_cover = old_renderer
        daily_ai_presentation.render_branded_ai_presentation = old_presentation
        safe_module._cy_write_json_atomic = old_atomic
        safe_module._cy_write_image_delivery_receipt = old_receipt_writer
        imagegen.generate_astro_image_outcome_with_exclusions = old_outcome
        imagegen.configured_image_backends = old_availability
        safe_module.TOKEN = old_token
        safe_module.Bot = old_bot
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_PROD_PATH = old_prod_history
        cyprus_visual_dedup.CYPRUS_VISUAL_HISTORY_TEST_PATH = old_test_history
        for name, value in old_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    return {
        "result": result,
        "diagnostics": diagnostics,
        "receipt": receipt,
        "history_entries": history_entries,
        "repeat_result": repeat_result,
        "image_receipt_writes": image_receipt_writes,
        "photo_calls": photo_calls,
    }


def image_delivery_receipt_survives_history_and_enrichment_failures() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        history_failure = _run_stage_failure_case(
            Path(tmp_name),
            break_history=True,
            repeat_after_failure=True,
        )
    assert history_failure["result"]["result"] == "failed_non_fatal"
    assert history_failure["diagnostics"]["error_stage"] == "history"
    assert history_failure["receipt"] is not None
    assert history_failure["receipt"]["telegram_message_id"] == 4242
    assert history_failure["receipt"]["history_recorded"] is False
    assert history_failure["history_entries"] == []
    assert history_failure["repeat_result"]["result"] == "skipped_receipt_exists"

    with tempfile.TemporaryDirectory() as tmp_name:
        receipt_failure = _run_stage_failure_case(
            Path(tmp_name),
            break_receipt_after_first=True,
            repeat_after_failure=True,
        )
    assert receipt_failure["result"]["result"] == "failed_non_fatal"
    assert receipt_failure["diagnostics"]["error_stage"] == "receipt"
    assert receipt_failure["receipt"] is not None
    assert receipt_failure["receipt"]["telegram_message_id"] == 4242
    assert receipt_failure["receipt"]["history_recorded"] is False
    assert len(receipt_failure["history_entries"]) == 1
    assert receipt_failure["image_receipt_writes"] == 2
    assert receipt_failure["repeat_result"]["result"] == "skipped_receipt_exists"


def local_cover_exact_duplicate_contract_is_exact_only() -> None:
    prior = [{"date": "2026-07-15", "post_type": "morning", "sha256": "a" * 64}]
    matched = safe_module._cy_find_local_exact_history_match(prior, "a" * 64)
    assert matched is prior[0]
    assert safe_module._cy_find_local_exact_history_match(prior, "b" * 64) is None

    with tempfile.TemporaryDirectory() as tmp_name:
        duplicate = _run_stage_failure_case(
            Path(tmp_name),
            force_provider_failure=True,
            seed_local_exact_history=True,
        )
    assert duplicate["result"]["result"] == "skipped_duplicate_local_informative_cover"
    assert duplicate["receipt"] is None
    assert len(duplicate["history_entries"]) == 1

    with tempfile.TemporaryDirectory() as tmp_name:
        fresh = _run_stage_failure_case(Path(tmp_name), force_provider_failure=True)
    assert fresh["result"]["result"] == "sent"
    assert fresh["result"]["backend"] == "local_informative_cover"
    assert fresh["receipt"] is not None


def drizzle_and_thunderstorm_cover_copy_preserves_factual_intensity() -> None:
    drizzle_ctx, drizzle = cyprus_image_recovery._informative_cover_facts(
        "Кипр завтра.\nЛимассол: утром морось, ветер 4 м/с.",
        post_type="evening",
    )
    drizzle_text = " | ".join(
        value for key, value in drizzle.items() if key.endswith("_fact") and value
    )
    assert drizzle_ctx.actual_drizzle is True
    assert drizzle_ctx.actual_rain is False
    assert "МОРОСЬ" in drizzle_text
    assert "ДОЖДЬ" not in drizzle_text

    thunder_ctx, thunder = cyprus_image_recovery._informative_cover_facts(
        "Кипр завтра.\nЛарнака: ясно.\nТроодос: местами гроза.",
        post_type="evening",
    )
    thunder_text = " | ".join(
        value for key, value in thunder.items() if key.endswith("_fact") and value
    )
    assert thunder_ctx.thunderstorm is True
    assert thunder_ctx.storm_wind is False
    assert "ШТОРМОВОЙ ВЕТЕР" not in thunder_text

    storm_ctx, storm = cyprus_image_recovery._informative_cover_facts(
        "Кипр завтра.\nПафос: штормовой ветер, без осадков.",
        post_type="evening",
    )
    storm_text = " | ".join(
        value for key, value in storm.items() if key.endswith("_fact") and value
    )
    assert storm_ctx.storm_wind is True
    assert storm_ctx.actual_rain is False
    assert "ШТОРМОВОЙ ВЕТЕР" in storm_text


def error_stage_reports_the_failing_lifecycle_stage() -> None:
    """Real Telegram/history/receipt/renderer failures must not all read 'orchestration'."""
    vocabulary = set(safe_module._CY_ERROR_STAGES)

    cases = (
        ("telegram_send", {"break_telegram": True}),
        ("history", {"break_history": True}),
        ("receipt", {"break_receipt": True}),
        ("fallback_render", {"break_local_renderer": True}),
    )
    for expected_stage, kwargs in cases:
        with tempfile.TemporaryDirectory() as tmp_name:
            outcome = _run_stage_failure_case(Path(tmp_name), **kwargs)
        diagnostics = outcome["diagnostics"]
        stage = diagnostics["error_stage"]
        assert stage in vocabulary, (expected_stage, stage)
        assert stage == expected_stage, (
            f"expected error_stage={expected_stage!r}, got {stage!r} "
            f"(image_result={diagnostics['image_result']!r})"
        )
        assert stage != "orchestration", expected_stage


def ambiguous_photo_and_lost_receipt_block_primary_and_recovery() -> None:
    for recovery in (False, True):
        for failure in ({"break_telegram": True}, {"break_receipt": True}):
            with tempfile.TemporaryDirectory() as tmp_name:
                tmp = Path(tmp_name)
                outcome = _run_stage_failure_case(
                    tmp, repeat_after_failure=True, repeat_recovery=recovery, **failure,
                )
                assert outcome["photo_calls"] == 1, outcome
                assert outcome["receipt"] is None
                assert outcome["history_entries"] == []
                assert outcome["repeat_result"]["result"] == "skipped_delivery_unknown"
                marker = tmp / "cy_image_delivery" / "2026-07-16-evening.unknown.json"
                assert json.loads(marker.read_text("utf-8"))["delivery_state"] == "DELIVERY_UNKNOWN"
                if failure.get("break_telegram"):
                    assert outcome["result"]["result"] == "delivery_unknown"


def error_stage_is_none_on_successful_send() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        outcome = _run_stage_failure_case(Path(tmp_name))
    assert outcome["result"]["result"] == "sent"
    assert outcome["diagnostics"]["error_stage"] == "none"
    assert outcome["diagnostics"]["actual_provider"] == "pollinations"
    assert outcome["diagnostics"]["actual_renderer"] == ""



def forecast_threshold_warning_copy_is_provenance_safe() -> None:
    source = (ROOT / "post_common.py").read_text("utf-8")
    assert source.count('"warning_text": "⚠️ <b>По прогнозу</b>: "') == 2
    assert '"warning_text": "⚠️ <b>Штормовое предупреждение</b>:' not in source

    derived = """🌅 Кипр сегодня (29.09.2026)
🌡 Теплее всего — Никосия (30°), прохладнее — Тродос (21°).
💨 Ветер: 4.3 м/с • порывы до 18 м/с.
⚠️ По прогнозу: порывы до 18 м/с.
"""
    with tempfile.TemporaryDirectory() as tmp_name:
        result = render_local_informative_cover(
            derived,
            target_date="2026-09-29",
            post_type="morning",
            output_path=Path(tmp_name) / "derived.png",
            minimum_bytes=12000,
        )
        metadata = result["metadata"]
        assert metadata["explicit_storm"] == "false"
        assert metadata["severe_wind"] == "true"
        assert "ШТОРМОВОЙ ВЕТЕР" not in metadata["rendered_text"]
        assert "ПОРЫВЫ ДО 18 М/С" in metadata["rendered_text"]


def informative_cover_variants_rotate_and_keep_preview_contrast() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)

        # The production-like windy fixture intentionally maps to a singleton
        # approved pool. A singleton weather scenario must stay deterministic;
        # rotation is required only where the curated catalog actually provides
        # multiple eligible backgrounds.
        windy_assets: set[str] = set()
        windy_pools: set[tuple[str, ...]] = set()
        for day in range(15, 24):
            result = render_local_informative_cover(
                MESSAGE,
                target_date=f"2026-07-{day:02d}",
                post_type="morning",
                output_path=tmp / f"windy-{day}.png",
                minimum_bytes=12000,
            )
            metadata = result["metadata"]
            pool = tuple(json.loads(str(metadata["curated_pool"])))
            windy_assets.add(str(metadata["curated_asset_id"]))
            windy_pools.add(pool)
            assert metadata["curated_scenario"] == "strong_wind"
            assert str(metadata["curated_asset_id"]) in pool
            with Image.open(result["path"]) as rendered:
                assert rendered.size == (1080, 1350)

        assert windy_pools == {("cy_windy_sea_01",)}
        assert windy_assets == {"cy_windy_sea_01"}

        # Clear weather has a real multi-asset pool, so adjacent target dates
        # must exercise more than one approved background while preserving the
        # same scenario and Telegram-preview readability.
        clear_assets: set[str] = set()
        clear_pools: set[tuple[str, ...]] = set()
        preview_hashes: set[str] = set()
        for day in range(15, 24):
            result = render_local_informative_cover(
                CLEAR_AIR_MESSAGE,
                target_date=f"2026-07-{day:02d}",
                post_type="morning",
                output_path=tmp / f"clear-{day}.png",
                minimum_bytes=12000,
            )
            metadata = result["metadata"]
            pool = tuple(json.loads(str(metadata["curated_pool"])))
            clear_assets.add(str(metadata["curated_asset_id"]))
            clear_pools.add(pool)
            assert metadata["curated_scenario"] == "clear"
            assert str(metadata["curated_asset_id"]) in pool
            with Image.open(result["path"]) as rendered:
                assert rendered.size == (1080, 1350)
                preview = rendered.resize((216, 270))
                preview_hashes.add(hashlib.sha256(preview.tobytes()).hexdigest())

        assert len(clear_pools) == 1
        clear_pool = next(iter(clear_pools))
        assert len(clear_pool) >= 2
        assert clear_assets <= set(clear_pool)
        assert len(clear_assets) >= 2
        assert len(preview_hashes) >= 2



def _semantic_qa_checks(**overrides: bool) -> dict[str, object]:
    checks = {
        "scene_family_present_and_dominant": True,
        "composition_present_and_dominant": True,
        "cyprus_mediterranean_character": True,
        "tropical_or_jungle_mismatch": False,
        "major_landscape_or_architecture_malformed": False,
        "weather_compatible": True,
        "visible_text_logo_or_watermark": False,
        "screenshot_or_ui": False,
        "photographic_editorial_realism": True,
    }
    checks.update(overrides)
    return {"checks": checks}



class _RetryableQA503(RuntimeError):
    status_code = 503


def _evaluate_default_semantic_qa_with(
    evaluator,
    *,
    cy_provider_model: str | None = None,
    gemini_model: str | None = None,
):
    old_cy = os.environ.get("CY_PROVIDER_IMAGE_QA_MODEL")
    old_gemini = os.environ.get("GEMINI_MODEL")
    try:
        if cy_provider_model is None:
            os.environ.pop("CY_PROVIDER_IMAGE_QA_MODEL", None)
        else:
            os.environ["CY_PROVIDER_IMAGE_QA_MODEL"] = cy_provider_model
        if gemini_model is None:
            os.environ.pop("GEMINI_MODEL", None)
        else:
            os.environ["GEMINI_MODEL"] = gemini_model

        with tempfile.TemporaryDirectory() as tmp_name:
            image_path = Path(tmp_name) / "candidate.jpg"
            image_path.write_bytes(b"offline-fixture")
            request = cyprus_provider_image_qa.build_provider_image_qa_request(
                selected_scene="coastal_promenade",
                composition="Linear seafront composition with the promenade as the main structure",
                visual_context={"visibility_condition": "clear", "weather_main": "clear"},
            )
            return cyprus_provider_image_qa._evaluate_default_gemini_with_availability_fallback(
                image_path,
                request,
                evaluator=evaluator,
            )
    finally:
        if old_cy is None:
            os.environ.pop("CY_PROVIDER_IMAGE_QA_MODEL", None)
        else:
            os.environ["CY_PROVIDER_IMAGE_QA_MODEL"] = old_cy
        if old_gemini is None:
            os.environ.pop("GEMINI_MODEL", None)
        else:
            os.environ["GEMINI_MODEL"] = old_gemini


def provider_semantic_qa_json_decode_diagnostics_are_bounded_and_classified() -> None:
    cases = (
        ("```json\n{\"checks\": {}}\n```", "code_fenced_json"),
        ("Gemini returned prose instead of the required object.", "non_json_prose"),
        ('{"checks":{"scene_family_present_and_dominant":true', "truncated_or_incomplete_json"),
        ('{"checks":,}', "syntax_invalid_json"),
    )
    expected_keys = {
        "response_shape",
        "response_content_length",
        "response_content_sha256",
        "json_error_msg",
        "json_error_pos",
        "json_error_lineno",
        "json_error_colno",
    }
    for content, expected_shape in cases:
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            diagnostics = cyprus_provider_image_qa._json_decode_diagnostics(content, exc)
        else:
            raise AssertionError(f"fixture unexpectedly parsed: {content!r}")
        assert set(diagnostics) == expected_keys
        assert diagnostics["response_shape"] == expected_shape
        assert diagnostics["response_content_length"] == len(content)
        assert diagnostics["response_content_sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
        serialized = json.dumps(diagnostics, ensure_ascii=False, sort_keys=True)
        assert content not in serialized


def provider_semantic_qa_json_decode_diagnostics_do_not_expand_fallback() -> None:
    calls: list[str] = []
    content = "```json\nSECRET_SENTINEL\n```"

    def evaluator(_path, _request, *, model):
        calls.append(model)
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            exc.qa_diagnostics = cyprus_provider_image_qa._json_decode_diagnostics(content, exc)
            raise
        raise AssertionError("fixture unexpectedly parsed")

    verdict = _evaluate_default_semantic_qa_with(evaluator)
    assert calls == ["gemini-3.7-flash"]
    assert verdict.status == "unavailable"
    assert verdict.accepted is False
    assert verdict.reason == "qa_unavailable"
    assert verdict.model == "gemini-3.7-flash"
    assert verdict.error_type == "JSONDecodeError"
    assert verdict.diagnostics["response_shape"] == "code_fenced_json"
    assert verdict.to_dict()["diagnostics"] == verdict.diagnostics
    assert "SECRET_SENTINEL" not in json.dumps(verdict.to_dict(), ensure_ascii=False, sort_keys=True)


def provider_semantic_qa_503_falls_back_to_25_accept() -> None:
    calls: list[str] = []

    def evaluator(_path, _request, *, model):
        calls.append(model)
        if model == "gemini-3.7-flash":
            raise _RetryableQA503("HTTP 503 Service Unavailable: high demand")
        return _semantic_qa_checks()

    verdict = _evaluate_default_semantic_qa_with(evaluator)
    assert calls == ["gemini-3.7-flash", "gemini-2.5-flash"]
    assert verdict.status == "accepted"
    assert verdict.accepted is True
    assert verdict.model == "gemini-2.5-flash"


def provider_semantic_qa_503_falls_back_to_25_reject() -> None:
    calls: list[str] = []

    def evaluator(_path, _request, *, model):
        calls.append(model)
        if model == "gemini-3.7-flash":
            raise _RetryableQA503("503 service unavailable")
        return _semantic_qa_checks(weather_compatible=False)

    verdict = _evaluate_default_semantic_qa_with(evaluator)
    assert calls == ["gemini-3.7-flash", "gemini-2.5-flash"]
    assert verdict.status == "rejected"
    assert verdict.accepted is False
    assert verdict.reason == "weather_mismatch"
    assert verdict.model == "gemini-2.5-flash"


def provider_semantic_qa_primary_and_fallback_unavailable_fail_closed() -> None:
    calls: list[str] = []

    def evaluator(_path, _request, *, model):
        calls.append(model)
        raise _RetryableQA503(f"{model}: HTTP 503 Service Unavailable")

    verdict = _evaluate_default_semantic_qa_with(evaluator)
    assert calls == ["gemini-3.7-flash", "gemini-2.5-flash"]
    assert verdict.status == "unavailable"
    assert verdict.accepted is False
    assert verdict.reason == "qa_unavailable"
    assert verdict.model == "gemini-2.5-flash"


def provider_semantic_qa_valid_primary_does_not_call_fallback() -> None:
    calls: list[str] = []

    def evaluator(_path, _request, *, model):
        calls.append(model)
        return _semantic_qa_checks()

    verdict = _evaluate_default_semantic_qa_with(evaluator)
    assert calls == ["gemini-3.7-flash"]
    assert verdict.status == "accepted"
    assert verdict.model == "gemini-3.7-flash"


def provider_semantic_qa_malformed_primary_does_not_call_fallback() -> None:
    calls: list[str] = []

    def evaluator(_path, _request, *, model):
        calls.append(model)
        return {"checks": {"scene_family_present_and_dominant": True}}

    verdict = _evaluate_default_semantic_qa_with(evaluator)
    assert calls == ["gemini-3.7-flash"]
    assert verdict.status == "unavailable"
    assert verdict.accepted is False
    assert verdict.reason == "invalid_structured_response"


def provider_semantic_qa_explicit_nondefault_primary_is_not_overridden() -> None:
    calls: list[str] = []

    def evaluator(_path, _request, *, model):
        calls.append(model)
        raise _RetryableQA503("HTTP 503 Service Unavailable")

    verdict = _evaluate_default_semantic_qa_with(
        evaluator,
        cy_provider_model="gemini-explicit-custom",
    )
    assert calls == ["gemini-explicit-custom"]
    assert verdict.status == "unavailable"
    assert verdict.accepted is False
    assert verdict.reason == "qa_unavailable"
    assert verdict.model == "gemini-explicit-custom"


_QA_SDK_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
_OFFLINE_OPENAI_STUB: types.ModuleType | None = None


def _offline_openai_stub() -> types.ModuleType:
    """Exception-only stand-in for the openai SDK, mirroring the 1.x class hierarchy.

    The PR-checks job installs only the offline essentials, not openai. The real SDK
    is always preferred when installed; this keeps the timeout regressions running
    (not skipped) without it. provider_semantic_qa_offline_sdk_stub_mirrors_real_sdk
    pins the stub to the real hierarchy wherever the SDK is available.
    """
    global _OFFLINE_OPENAI_STUB
    if _OFFLINE_OPENAI_STUB is not None:
        return _OFFLINE_OPENAI_STUB
    stub = types.ModuleType("openai")

    class OpenAIError(Exception):
        pass

    class APIError(OpenAIError):
        def __init__(self, message, request, *, body=None):
            super().__init__(message)
            self.message = message
            self.request = request
            self.body = body

    class APIConnectionError(APIError):
        def __init__(self, *, message="Connection error.", request):
            super().__init__(message, request, body=None)

    class APITimeoutError(APIConnectionError):
        def __init__(self, request):
            super().__init__(message="Request timed out.", request=request)

    class APIStatusError(APIError):
        def __init__(self, message, *, response, body):
            super().__init__(message, response.request, body=body)
            self.response = response
            self.status_code = response.status_code

    class AuthenticationError(APIStatusError):
        pass

    class PermissionDeniedError(APIStatusError):
        pass

    class RateLimitError(APIStatusError):
        pass

    for cls in (
        OpenAIError,
        APIError,
        APIConnectionError,
        APITimeoutError,
        APIStatusError,
        AuthenticationError,
        PermissionDeniedError,
        RateLimitError,
    ):
        cls.__module__ = "openai"
        setattr(stub, cls.__name__, cls)
    stub.OpenAI = None
    _OFFLINE_OPENAI_STUB = stub
    return stub


def _openai_sdk_module() -> types.ModuleType:
    try:
        import openai  # type: ignore
    except ImportError:
        return _offline_openai_stub()
    return openai


def _sdk_timeout():
    import httpx

    return _openai_sdk_module().APITimeoutError(request=httpx.Request("POST", _QA_SDK_URL))


def _sdk_status_error(status_code: int):
    import httpx

    sdk = _openai_sdk_module()
    error_class = {
        401: sdk.AuthenticationError,
        403: sdk.PermissionDeniedError,
        429: sdk.RateLimitError,
    }[status_code]
    response = httpx.Response(status_code, request=httpx.Request("POST", _QA_SDK_URL))
    return error_class(f"Error code: {status_code}", response=response, body=None)


def _sdk_connection_error():
    import httpx

    return _openai_sdk_module().APIConnectionError(request=httpx.Request("POST", _QA_SDK_URL))


def _sdk_message(content: str | None):
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(finish_reason="stop", message=types.SimpleNamespace(content=content))]
    )


class _FakeOpenAISDK:
    """Stand-in for openai.OpenAI: records every client and call, never touches the network.

    `behaviours` maps a model name to an exception, a JSON string, or an SDK response fixture.
    """

    def __init__(self, behaviours: dict[str, object]) -> None:
        self.behaviours = behaviours
        self.client_kwargs: list[dict[str, object]] = []
        self.models: list[str] = []
        self.calls: list[dict[str, object]] = []

    def __call__(self, **kwargs):
        self.client_kwargs.append(dict(kwargs))
        completions = types.SimpleNamespace(create=self._create)
        return types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions))

    def _create(self, **call):
        model = str(call["model"])
        self.models.append(model)
        self.calls.append(dict(call))
        outcome = self.behaviours[model]
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, types.SimpleNamespace):
            return outcome
        return _sdk_message(str(outcome))


class _patched_openai_sdk:
    """Swap openai.OpenAI for a fake and provide a dummy key; restore everything after.

    Without an installed SDK the exception-only stub is registered as `openai` for the
    duration of the test only, so production imports see the same classes the test raises.
    """

    def __init__(self, fake: _FakeOpenAISDK) -> None:
        self.fake = fake

    def __enter__(self) -> _FakeOpenAISDK:
        self._openai = _openai_sdk_module()
        self._injected = sys.modules.get("openai") is not self._openai
        if self._injected:
            sys.modules["openai"] = self._openai
        self._old_client = self._openai.OpenAI
        self._old_key = os.environ.get("GEMINI_API_KEY")
        self._openai.OpenAI = self.fake
        os.environ["GEMINI_API_KEY"] = "offline-test-key"
        return self.fake

    def __exit__(self, *_exc) -> None:
        self._openai.OpenAI = self._old_client
        if self._injected:
            sys.modules.pop("openai", None)
        if self._old_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = self._old_key


def _assert_single_attempt_clients(fake: _FakeOpenAISDK) -> None:
    # One client per model call, and the SDK itself never retries.
    assert len(fake.client_kwargs) == len(fake.models)
    for kwargs in fake.client_kwargs:
        assert kwargs["max_retries"] == 0
        assert kwargs["timeout"] == 25.0


def provider_semantic_qa_offline_sdk_stub_mirrors_real_sdk() -> None:
    stub = _offline_openai_stub()
    names = (
        "APIConnectionError",
        "APITimeoutError",
        "AuthenticationError",
        "PermissionDeniedError",
        "RateLimitError",
    )

    def lineage(module, name):
        return [cls.__name__ for cls in getattr(module, name).__mro__ if cls.__module__.startswith("openai")]

    # The timeout is a connection error, so the classifier must match the class itself.
    assert issubclass(stub.APITimeoutError, stub.APIConnectionError)
    assert str(_sdk_timeout()) == "Request timed out."
    assert _sdk_status_error(429).status_code == 429
    try:
        import openai  # type: ignore
    except ImportError:
        print("INFO: openai SDK not installed; stub hierarchy checked on its own")
        return
    if openai is stub:
        return
    for name in names:
        assert lineage(stub, name) == lineage(openai, name), name


def provider_semantic_qa_sdk_timeout_falls_back_to_25_accept() -> None:
    fake = _FakeOpenAISDK({
        "gemini-3.7-flash": _sdk_timeout(),
        "gemini-2.5-flash": json.dumps(_semantic_qa_checks()),
    })
    with _patched_openai_sdk(fake):
        verdict = _evaluate_default_semantic_qa_with(None)
    assert fake.models == ["gemini-3.7-flash", "gemini-2.5-flash"]
    _assert_single_attempt_clients(fake)
    assert verdict.status == "accepted"
    assert verdict.accepted is True
    assert verdict.model == "gemini-2.5-flash"


def provider_semantic_qa_sdk_timeout_falls_back_to_25_reject() -> None:
    fake = _FakeOpenAISDK({
        "gemini-3.7-flash": _sdk_timeout(),
        "gemini-2.5-flash": json.dumps(_semantic_qa_checks(weather_compatible=False)),
    })
    with _patched_openai_sdk(fake):
        verdict = _evaluate_default_semantic_qa_with(None)
    assert fake.models == ["gemini-3.7-flash", "gemini-2.5-flash"]
    _assert_single_attempt_clients(fake)
    assert verdict.status == "rejected"
    assert verdict.accepted is False
    assert verdict.reason == "weather_mismatch"
    assert verdict.model == "gemini-2.5-flash"


def provider_semantic_qa_double_sdk_timeout_fails_closed() -> None:
    fake = _FakeOpenAISDK({
        "gemini-3.7-flash": _sdk_timeout(),
        "gemini-2.5-flash": _sdk_timeout(),
    })
    with _patched_openai_sdk(fake):
        verdict = _evaluate_default_semantic_qa_with(None)
    # Exactly one fallback: the 2.5 timeout is not retried again.
    assert fake.models == ["gemini-3.7-flash", "gemini-2.5-flash"]
    _assert_single_attempt_clients(fake)
    assert verdict.status == "unavailable"
    assert verdict.accepted is False
    assert verdict.reason == "qa_unavailable"
    assert verdict.model == "gemini-2.5-flash"
    assert verdict.error_type == "APITimeoutError"


def provider_semantic_qa_double_sdk_timeout_publishes_local_informative_cover() -> None:
    fake = _FakeOpenAISDK({
        "gemini-3.7-flash": _sdk_timeout(),
        "gemini-2.5-flash": _sdk_timeout(),
    })
    old_models = {name: os.environ.pop(name, None) for name in ("CY_PROVIDER_IMAGE_QA_MODEL", "GEMINI_MODEL")}
    try:
        with _patched_openai_sdk(fake), tempfile.TemporaryDirectory() as tmp_name:
            # None selects the production default evaluator, as the publication path does.
            outcome = _run_stage_failure_case(Path(tmp_name), semantic_qa_evaluator=None)
    finally:
        for name, value in old_models.items():
            if value is not None:
                os.environ[name] = value
    assert fake.models == ["gemini-3.7-flash", "gemini-2.5-flash"]
    _assert_single_attempt_clients(fake)
    assert outcome["result"]["result"] == "sent"
    assert outcome["result"]["backend"] == "local_informative_cover"
    assert outcome["diagnostics"]["provider_semantic_qa_unavailable"] is True
    attempts = outcome["diagnostics"]["selected_scene_attempts"]
    unavailable = [item for item in attempts if item.get("dedup_reason") == "semantic_qa_unavailable"]
    assert len(unavailable) == 1
    assert unavailable[0]["semantic_qa"]["status"] == "unavailable"
    assert unavailable[0]["semantic_qa"]["error_type"] == "APITimeoutError"


def provider_semantic_qa_non_availability_failures_do_not_fall_back() -> None:
    cases = (
        ("builtin TimeoutError", TimeoutError("Request timed out."), "TimeoutError"),
        ("arbitrary RuntimeError", RuntimeError("Request timed out."), "RuntimeError"),
        ("non-timeout connection error", _sdk_connection_error(), "APIConnectionError"),
        ("401", _sdk_status_error(401), "AuthenticationError"),
        ("403", _sdk_status_error(403), "PermissionDeniedError"),
        ("429", _sdk_status_error(429), "RateLimitError"),
        ("JSON decode", "not json at all", "JSONDecodeError"),
    )
    for label, primary_outcome, error_type in cases:
        fake = _FakeOpenAISDK({
            "gemini-3.7-flash": primary_outcome,
            "gemini-2.5-flash": json.dumps(_semantic_qa_checks()),
        })
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert fake.models == ["gemini-3.7-flash"], label
        _assert_single_attempt_clients(fake)
        assert verdict.status == "unavailable", label
        assert verdict.accepted is False, label
        assert verdict.reason == "qa_unavailable", label
        assert verdict.model == "gemini-3.7-flash", label
        assert verdict.error_type == error_type, label

    schema_fake = _FakeOpenAISDK({
        "gemini-3.7-flash": json.dumps({"checks": {"scene_family_present_and_dominant": True}}),
        "gemini-2.5-flash": json.dumps(_semantic_qa_checks()),
    })
    with _patched_openai_sdk(schema_fake):
        verdict = _evaluate_default_semantic_qa_with(None)
    assert schema_fake.models == ["gemini-3.7-flash"]
    assert verdict.status == "unavailable"
    assert verdict.reason == "invalid_structured_response"


def provider_semantic_qa_sdk_timeout_on_explicit_nondefault_primary_does_not_fall_back() -> None:
    explicit_model_overrides = (
        ("CY_PROVIDER_IMAGE_QA_MODEL", {"cy_provider_model": "gemini-explicit-custom"}),
        ("GEMINI_MODEL", {"gemini_model": "gemini-explicit-custom"}),
    )
    for env_name, override in explicit_model_overrides:
        fake = _FakeOpenAISDK({
            "gemini-explicit-custom": _sdk_timeout(),
            "gemini-2.5-flash": json.dumps(_semantic_qa_checks()),
        })
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None, **override)
        assert fake.models == ["gemini-explicit-custom"], env_name
        _assert_single_attempt_clients(fake)
        assert verdict.status == "unavailable", env_name
        assert verdict.accepted is False, env_name
        assert verdict.model == "gemini-explicit-custom", env_name
        assert verdict.error_type == "APITimeoutError", env_name



def provider_semantic_qa_fenced_json_sdk_contract() -> None:
    """Transport-only repair: entire fenced JSON allowed; safety gates unchanged."""
    valid = json.dumps(_semantic_qa_checks(), separators=(",", ":"))
    encodings = (
        valid,
        "  " + valid + "\n",
        "```json\n" + valid + "\n```",
        "```JSON\r\n" + valid + "\r\n```",
        "```\n" + valid + "\n```",
    )
    for content in encodings:
        fake = _FakeOpenAISDK({"gemini-3.7-flash": content})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert verdict.accepted and verdict.status == "accepted", content[:32]
        assert fake.models == ["gemini-3.7-flash"]
        _assert_single_attempt_clients(fake)

    # The parser must not transform an actual weather or scene mismatch into PASS.
    for changes, expected in (
        ({"weather_compatible": False}, "weather_mismatch"),
        ({"scene_family_present_and_dominant": False}, "requested_scene_not_dominant"),
        ({"visible_text_logo_or_watermark": True}, "visible_text_logo_watermark"),
        ({"photographic_editorial_realism": False}, "non_photographic_or_fantasy"),
    ):
        content = "```json\n" + json.dumps(_semantic_qa_checks(**changes)) + "\n```"
        fake = _FakeOpenAISDK({"gemini-3.7-flash": content})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert verdict.status == "rejected" and not verdict.accepted
        assert verdict.reason == expected
        assert fake.models == ["gemini-3.7-flash"]

    # Well-formed transport is not permission to accept an invalid checks schema.
    schema_cases = (
        {"checks": {"weather_compatible": True}},
        _semantic_qa_checks(weather_compatible="true"),
        {"checks": dict(_semantic_qa_checks()["checks"], unexpected=True)},
    )
    for schema in schema_cases:
        fake = _FakeOpenAISDK({
            "gemini-3.7-flash": "```json\n" + json.dumps(schema) + "\n```",
        })
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert not verdict.accepted and verdict.status == "unavailable"
        assert verdict.reason == "invalid_structured_response"
        assert verdict.error_type == "SchemaError"
        assert fake.models == ["gemini-3.7-flash"]

    malformed = (
        "```json\n{bad json}\n```",
        "```javascript\n" + valid + "\n```",
        "```json\n" + valid + "\n```\nAdditional explanation",
        "Here is JSON:\n```json\n" + valid + "\n```",
        "```json\n" + valid + "\n```\n```json\n" + valid + "\n```",
        valid + " " + valid,
    )
    for content in malformed:
        fake = _FakeOpenAISDK({"gemini-3.7-flash": content})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert not verdict.accepted and verdict.status == "unavailable"
        assert verdict.reason == "qa_unavailable" and verdict.error_type == "JSONDecodeError"
        assert fake.models == ["gemini-3.7-flash"]  # No model retry for malformed JSON.

    # Only availability errors may try the established 3.7 -> 2.5 path.
    fake = _FakeOpenAISDK({
        "gemini-3.7-flash": _sdk_timeout(),
        "gemini-2.5-flash": "```json\n" + json.dumps(
            _semantic_qa_checks(weather_compatible=False)
        ) + "\n```",
    })
    with _patched_openai_sdk(fake):
        verdict = _evaluate_default_semantic_qa_with(None)
    assert fake.models == ["gemini-3.7-flash", "gemini-2.5-flash"]
    assert verdict.status == "rejected" and verdict.reason == "weather_mismatch"
    _assert_single_attempt_clients(fake)


def provider_semantic_qa_structured_verdicts_are_deterministic() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        image_path = Path(tmp_name) / "candidate.jpg"
        image_path.write_bytes(b"offline-fixture")

        missing_scene = evaluate_cyprus_provider_image_qa(
            image_path,
            selected_scene="coastal_promenade",
            composition="Linear seafront composition with the promenade as the main structure",
            visual_context={"visibility_condition": "clear", "weather_main": "clear"},
            structured_evaluator=lambda *_args, **_kwargs: _semantic_qa_checks(
                scene_family_present_and_dominant=False
            ),
        )
        assert missing_scene.accepted is False
        assert missing_scene.status == "rejected"
        assert missing_scene.reason == "requested_scene_not_dominant"

        tropical = evaluate_cyprus_provider_image_qa(
            image_path,
            selected_scene="coastal_promenade",
            composition="Linear seafront composition with the promenade as the main structure",
            visual_context={"visibility_condition": "clear", "weather_main": "clear"},
            structured_evaluator=lambda *_args, **_kwargs: _semantic_qa_checks(
                tropical_or_jungle_mismatch=True
            ),
        )
        assert tropical.accepted is False
        assert tropical.reason == "tropical_jungle_mismatch"

        compliant = evaluate_cyprus_provider_image_qa(
            image_path,
            selected_scene="coastal_promenade",
            composition="Linear seafront composition with the promenade as the main structure",
            visual_context={"visibility_condition": "clear", "weather_main": "clear"},
            structured_evaluator=lambda *_args, **_kwargs: _semantic_qa_checks(),
        )
        assert compliant.accepted is True
        assert compliant.status == "accepted"
        assert compliant.reason == "accepted"


def semantic_qa_rejection_exhausts_provider_candidates_then_uses_local_cover() -> None:
    calls = 0

    def reject(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return _semantic_qa_checks(scene_family_present_and_dominant=False)

    with tempfile.TemporaryDirectory() as tmp_name:
        outcome = _run_stage_failure_case(Path(tmp_name), semantic_qa_evaluator=reject)
    assert calls == 5
    assert outcome["result"]["result"] == "sent"
    assert outcome["result"]["backend"] == "local_informative_cover"
    attempts = outcome["diagnostics"]["selected_scene_attempts"]
    rejected = [item for item in attempts if item.get("dedup_reason") == "semantic_qa_rejected"]
    assert len(rejected) == 5
    assert all(item["semantic_qa"]["reason"] == "requested_scene_not_dominant" for item in rejected)


def semantic_qa_unavailable_is_called_once_and_fails_closed_to_local_cover() -> None:
    calls = 0

    def invalid_response(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return {"checks": {"scene_family_present_and_dominant": True}}

    with tempfile.TemporaryDirectory() as tmp_name:
        outcome = _run_stage_failure_case(Path(tmp_name), semantic_qa_evaluator=invalid_response)
    assert calls == 1
    assert outcome["result"]["result"] == "sent"
    assert outcome["result"]["backend"] == "local_informative_cover"
    assert outcome["diagnostics"]["provider_semantic_qa_unavailable"] is True
    attempts = outcome["diagnostics"]["selected_scene_attempts"]
    unavailable = [item for item in attempts if item.get("dedup_reason") == "semantic_qa_unavailable"]
    assert len(unavailable) == 1
    assert unavailable[0]["semantic_qa"]["status"] == "unavailable"


def ai_primary_presentation_full_bleed_metadata_and_fact_counts_are_safe() -> None:
    source_color = (61, 101, 141)
    fact_sets = (
        ["🔥 ДО 30° · ЛАРНАКА"],
        ["🔥 ДО 30° · ЛАРНАКА", "💨 ПОРЫВЫ ДО 7.2 М/С У МОРЯ"],
        ["🔥 ДО 30° · ЛАРНАКА", "💨 ПОРЫВЫ ДО 7.2 М/С У МОРЯ", "🌊 МОРЕ 25–26°"],
    )
    with tempfile.TemporaryDirectory() as tmp_name:
        root = Path(tmp_name)
        source = root / "raw.png"
        Image.new("RGB", (1080, 1350), source_color).save(source)
        source_sha = _sha256(source)

        for index, facts in enumerate(fact_sets, start=1):
            rendered = daily_ai_presentation.render_branded_ai_presentation(
                source,
                headline="КИПР ЗАВТРА",
                date_value="2026-10-08",
                facts=facts,
                branding="VAYBOMETER · CYPRUS",
                output_path=root / f"presentation_{index}.png",
            )
            output = Path(str(rendered["path"]))
            assert rendered["width"] == 1080
            assert rendered["height"] == 1350
            assert rendered["presentation_version"] == "cy_ai_primary_branded_v2_full_bleed"
            assert rendered["layout_mode"] == "full_bleed_glass"
            assert rendered["source_sha256"] == source_sha
            assert rendered["published_sha256"] == _sha256(output)
            assert rendered["published_sha256"] != source_sha
            assert rendered["facts"] == facts
            assert len(rendered["fact_layout"]) == index
            assert rendered["title_panel_bbox"] == [42, 150, 710, 296]
            assert rendered["date_panel_bbox"] == [865, 150, 1034, 306]
            assert rendered["facts_panel_bbox"] == [38, 828, 762, 1232]
            with Image.open(output) as image:
                assert image.size == (1080, 1350)
                assert image.info["presentation_version"] == "cy_ai_primary_branded_v2_full_bleed"
                assert image.info["layout_mode"] == "full_bleed_glass"
                assert image.info["source_sha256"] == source_sha
                # Outside all glass overlays, the publication remains the source image.
                assert image.getpixel((20, 1300)) == source_color
                assert image.getpixel((1040, 650)) == source_color
                # Inside the title glass panel, the publication is deterministically overlaid.
                assert image.getpixel((50, 170)) != source_color
            for fact in rendered["fact_layout"]:
                for bbox in fact["bboxes"]:
                    assert 78 <= bbox[0] <= bbox[2] <= 724
                    assert 865 <= bbox[1] <= bbox[3] <= 1198


def ai_primary_presentation_header_respects_telegram_safe_top() -> None:
    """Telegram crops the top of tall photos in chat preview; the header must sit below that band."""
    safe_top = daily_ai_presentation._TELEGRAM_SAFE_TOP
    assert daily_ai_presentation.CANVAS_SIZE == (1080, 1350)
    assert safe_top == 135 == daily_ai_presentation.CANVAS_SIZE[1] // 10
    source_color = (61, 101, 141)
    branding = "VAYBOMETER · CYPRUS"
    # Ordinary non-storm cards: today with three facts, tomorrow with one.
    cases = (
        ("КИПР СЕГОДНЯ", "2026-10-09", ["🔥 ДО 30° · ЛАРНАКА", "💨 ПОРЫВЫ ДО 7.2 М/С У МОРЯ", "🌊 МОРЕ 25–26°"]),
        ("КИПР ЗАВТРА", "09.10.2026", ["🌤 ДО 27° · НИКОСИЯ"]),
    )
    with tempfile.TemporaryDirectory() as tmp_name:
        root = Path(tmp_name)
        source = root / "raw.png"
        Image.new("RGB", (1080, 1350), source_color).save(source)
        for index, (headline, date_value, facts) in enumerate(cases):
            rendered = daily_ai_presentation.render_branded_ai_presentation(
                source,
                headline=headline,
                date_value=date_value,
                facts=facts,
                branding=branding,
                output_path=root / f"safe_top_{index}.png",
            )
            title_panel = rendered["title_panel_bbox"]
            date_panel = rendered["date_panel_bbox"]
            title_bbox = rendered["title_layout"]["bbox"]
            date_bbox = rendered["date_layout"]["bbox"]

            # A/B: both header panels start below the unsafe top 10%, at y >= 150.
            assert title_panel[1] >= 150 and title_panel[1] >= safe_top
            assert date_panel[1] >= 150 and date_panel[1] >= safe_top
            # Panel heights are the pre-shift heights: the block moved, it did not resize.
            assert title_panel[3] - title_panel[1] == 146
            assert date_panel[3] - date_panel[1] == 156

            # C: title text is safe and inside the title panel.
            assert title_bbox[1] >= safe_top
            assert title_panel[0] <= title_bbox[0] <= title_bbox[2] <= title_panel[2]
            assert title_panel[1] <= title_bbox[1] <= title_bbox[3] <= title_panel[3]

            with Image.open(str(rendered["path"])) as image:
                # G: canvas size is unchanged.
                assert image.size == (1080, 1350)
                # Nothing at all is drawn into the unsafe band: it is pure source image.
                band = image.convert("RGB").crop((0, 0, 1080, safe_top))
                assert band.getcolors() == [(1080 * safe_top, source_color)]
                draw = ImageDraw.Draw(image)
                brand_bbox = draw.textbbox(
                    daily_ai_presentation._BRAND_ORIGIN,
                    branding,
                    font=daily_ai_presentation._font(22),
                )

            # D: branding is safe, inside the title panel, and still below the headline.
            assert brand_bbox[1] >= safe_top
            assert title_panel[0] <= brand_bbox[0] <= brand_bbox[2] <= title_panel[2]
            assert title_panel[1] <= brand_bbox[1] <= brand_bbox[3] <= title_panel[3]
            assert brand_bbox[1] >= title_bbox[3]

            # E: date text is safe and inside the date panel.
            assert date_bbox[1] >= safe_top
            assert date_panel[0] <= date_bbox[0] <= date_bbox[2] <= date_panel[2]
            assert date_panel[1] <= date_bbox[1] <= date_bbox[3] <= date_panel[3]

            # F: the lower facts panel did not move, and the header stays clear of it.
            assert rendered["facts_panel_bbox"] == [38, 828, 762, 1232]
            assert max(title_panel[3], date_panel[3]) < rendered["facts_panel_bbox"][1]
            # H: an ordinary non-storm card renders every fact.
            assert len(rendered["fact_layout"]) == len(facts)

        # The renderer refuses a header that drifts back into the unsafe band.
        original_date_panel = daily_ai_presentation._DATE_PANEL
        daily_ai_presentation._DATE_PANEL = (865, 84, 1034, 240)
        try:
            daily_ai_presentation.render_branded_ai_presentation(
                source,
                headline=cases[0][0],
                date_value=cases[0][1],
                facts=cases[0][2],
                branding=branding,
                output_path=root / "unsafe.png",
            )
        except RuntimeError as exc:
            assert "Telegram preview unsafe zone" in str(exc)
        else:
            raise AssertionError("header inside the Telegram unsafe zone was rendered")
        finally:
            daily_ai_presentation._DATE_PANEL = original_date_panel


def ai_primary_presentation_keeps_raw_history_and_published_receipt_separate() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        outcome = _run_stage_failure_case(Path(tmp_name))
        result = outcome["result"]
        receipt = outcome["receipt"]
        history_entries = outcome["history_entries"]
        assert result["result"] == "sent"
        assert result["backend"] == "pollinations"
        assert result["presentation_version"] == daily_ai_presentation.PRESENTATION_VERSION
        published = Path(result["path"])
        source = Path(result["source_path"])
        assert published != source
        with Image.open(published) as rendered:
            assert rendered.size == (1080, 1350)
            assert rendered.info["presentation_version"] == daily_ai_presentation.PRESENTATION_VERSION
            assert rendered.info["layout_mode"] == "full_bleed_glass"
            assert rendered.info["source_sha256"] == _sha256(source)
        assert receipt is not None
        assert history_entries
        assert receipt["sha256"] == _sha256(published)
        assert receipt["source_sha256"] == history_entries[-1]["sha256"]
        assert receipt["source_sha256"] == _sha256(source)
        assert receipt["sha256"] != receipt["source_sha256"]
        assert history_entries[-1]["path"] == str(source)
        assert outcome["diagnostics"]["actual_provider"] == "pollinations"


def ai_presentation_failure_falls_through_to_existing_local_cover() -> None:
    with tempfile.TemporaryDirectory() as tmp_name:
        outcome = _run_stage_failure_case(Path(tmp_name), break_presentation=True)
        result = outcome["result"]
        assert result["result"] == "sent"
        assert result["backend"] == "local_informative_cover"
        assert result["presentation_version"] == ""
        with Image.open(result["path"]) as rendered:
            assert rendered.size == (1080, 1350)
        assert outcome["receipt"] is not None
        assert outcome["receipt"]["backend"] == "local_informative_cover"


def unknown_weather_truth_and_curated_routes() -> None:
    from curated_fallback_cy import scenario_for_context, select_asset
    from image_prompt_cy_scene import build_cyprus_visual_decision
    from visual_context_cy import VisualContextCY

    # Run 47521787179: current observation, good visibility, unknown daytime sky.
    # This synthetic reconstruction uses the saved observation, not a live forecast.
    for mode, message in (
        ("morning", "Кипр сегодня (05.12.2026)\nЛимассол: 20/9 °C, порывы до 6 м/с."),
        ("evening", "Кипр завтра (06.12.2026)\nЛимассол: 20/9 °C, порывы до 6 м/с."),
    ):
        for code in (0, 3):
            metadata = {
                "condition": "clear", "weather_code": code,
                "weather_code_source": "current", "location_label": "Лимассол",
                "current_visibility_m": 14200, "target_date": "2026-12-05",
                "observation_time": "2026-12-05T14:45:00+02:00",
            }
            decision = build_cyprus_visual_decision(message, post_type=mode, visibility_metadata=metadata)
            assert decision.metadata["primary_weather"] == "unknown"
            assert scenario_for_context(decision.context) == "unknown"
            positive = decision.prompt.split(". Avoid: ", 1)[0].lower()
            assert "clear mediterranean sky" not in positive
            assert "unknown and mostly dry" not in positive
            assert "pale blue sky" not in positive
    cases = (
        ("unknown", {}, "unknown"),
        ("unknown", {"visual_forecast_period": "sunset"}, "unknown"),
        ("unknown", {"visibility_condition": "reduced_visibility"}, "unknown"),
        ("clear", {}, "clear"),
        ("clear", {"visual_forecast_period": "sunset"}, "sunset"),
        ("cloudy", {}, "overcast"),
        ("mixed", {}, "partly_cloudy"),
        ("rain", {"actual_precipitation": True}, "rain"),
        ("unknown", {"explicit_storm": True}, "thunderstorm"),
        ("fog", {"visibility_condition": "fog"}, "fog"),
        ("dusty", {"visibility_condition": "dust_haze"}, "dust"),
        ("unknown", {"strong_wind": True}, "strong_wind"),
    )
    for weather_main, flags, expected in cases:
        ctx = VisualContextCY(weather_main=weather_main, primary_weather=weather_main, **flags)
        assert scenario_for_context(ctx) == expected, (weather_main, flags, expected)
        if expected == "unknown":
            try:
                select_asset(ctx, target_date="2026-12-05", post_type="morning")
            except ValueError as exc:
                assert "no approved neutral" in str(exc)
            else:
                raise AssertionError("unknown weather selected a curated asset")
        else:
            scenario, asset_id, pool = select_asset(ctx, target_date="2026-12-05", post_type="morning")
            assert scenario == expected and asset_id in pool


def unknown_weather_skips_generation_without_delivery() -> None:
    from unittest.mock import patch
    import weather

    # Real orchestration, mocked I/O. No generated image, no QA, no Telegram API.
    with (
        patch.object(weather, "load_cyprus_visibility_diagnostics", return_value=None),
        patch.object(cyprus_visual_dedup, "ensure_pillow_for_visual_dedup", return_value=True),
        patch.object(cyprus_visual_dedup, "load_cyprus_visual_history", return_value=[]),
        patch.object(cyprus_visual_dedup, "load_cyprus_visual_reference_history", return_value=[]),
        patch.object(cyprus_visual_dedup, "record_cyprus_visual_publication") as history,
        patch.object(cyprus_image_recovery, "load_provider_health", return_value={"providers": {}}),
        patch.object(imagegen, "generate_astro_image_outcome_with_exclusions", side_effect=AssertionError("provider called")) as provider,
        patch.object(cyprus_image_recovery, "render_local_informative_cover", side_effect=AssertionError("renderer called")) as renderer,
        patch.object(cyprus_provider_image_qa, "evaluate_cyprus_provider_image_qa", side_effect=AssertionError("QA called")) as qa,
        patch.object(safe_module, "Bot", side_effect=AssertionError("Telegram called")) as bot,
        patch.object(safe_module, "TOKEN", "fixture-token"),
        patch.object(safe_module, "_cy_is_production_image_send", return_value=True),
        patch.object(safe_module, "_cy_write_image_delivery_receipt") as receipt,
        patch.object(safe_module, "_cy_write_image_diagnostics") as diagnostics,
    ):
        haze_message = "Кипр завтра (22.07.2026)\nЛимассол: +31°, ветер 3 м/с.\nЗавтра утром местами дымка."
        cases = (
            (AIR_ONLY_MESSAGE, False, "", True, False, "skipped_unknown_weather"),
            (AIR_ONLY_MESSAGE, True, "", True, False, "skipped_receipt_exists"),
            (AIR_ONLY_MESSAGE, False, safe_module.photo_delivery.DELIVERY_UNKNOWN, True, True, "skipped_delivery_unknown"),
            (AIR_ONLY_MESSAGE, False, "", False, True, "skipped_no_text_receipt"),
            (AIR_ONLY_MESSAGE, False, "", True, True, "skipped_unknown_weather"),
            (haze_message, True, "", True, False, "skipped_receipt_exists"),
            (haze_message, False, safe_module.photo_delivery.DELIVERY_UNKNOWN, True, True, "skipped_delivery_unknown"),
            (haze_message, False, "", False, True, "skipped_no_text_receipt"),
        )
        for text, delivered, state, text_delivered, recovery, expected in cases:
            with (
                patch.object(safe_module, "is_valid_cy_image_receipt", return_value=delivered),
                patch.object(safe_module, "cy_image_delivery_state", return_value=state),
                patch.object(safe_module, "has_valid_cy_text_delivery", return_value=text_delivered),
            ):
                result = asyncio.run(safe_module._build_safe_test_image(
                    text, "evening", generate_image=True,
                    send_image_to_test=False, send_image_to_chat=True, image_chat_id=777,
                    image_only_recovery=recovery, provider_semantic_qa_evaluator=None,
                ))
            assert result["result"] == expected, result
            assert result["message_ids"] == []
            assert safe_module.cy_morning_image_phase_for_result(expected) == "image_skipped"
            assert diagnostics.call_args.kwargs["result"] == expected
            if expected == "skipped_unknown_weather":
                assert result["backend_call_count"] == 0
                assert diagnostics.call_args.kwargs["prompt_metadata"]["primary_weather"] == "unknown"
        for guard in (provider, renderer, qa, bot, receipt, history):
            guard.assert_not_called()

    # The existing text transport remains usable after a deliberate image skip.
    class TextOnlyBot:
        async def send_message(self, **_kwargs):
            return types.SimpleNamespace(message_id=82001)

    assert asyncio.run(safe_module._send_telegram_text_chunks(
        TextOnlyBot(), chat_id=777, chunks=["Кипр завтра"], add_test_label=False,
    )) == [82001]


def forecast_scene_haze_provider_only_contract() -> None:
    from curated_fallback_cy import scenario_for_context, select_asset
    from image_prompt_cy_scene import build_cyprus_visual_decision
    from visual_context_cy import has_forecast_scene_haze

    header = "Кипр сегодня (27.06.2026)\nЛимассол: +31°, ветер 3 м/с.\n"
    positive = (
        "Утром местами локальная дымка/туман, AQI 35, PM₂.₅ 8, PM₁₀ 14.",
        "Ларнака: локальная утренняя дымка/туман, AQI 40, море у побережья.",
        "Ларнака: утром локальная дымка, море спокойно.",
    )
    for line in positive:
        d = build_cyprus_visual_decision(header + line + "\n🌊 Море: волна спокойная.", post_type="morning")
        assert d.context.primary_weather == "unknown"
        assert has_forecast_scene_haze(d.context), line
        assert scenario_for_context(d.context) == "unknown"
        assert "soft humid haze" in d.prompt.lower()
        assert "clear mediterranean sky" not in d.prompt.lower()
        try:
            select_asset(d.context, target_date="2026-06-27", post_type="morning")
        except ValueError:
            pass
        else:
            raise AssertionError("legacy haze must not choose a clear or fog asset")
    for line in (
        "Утром дымка не ожидается.",
        "Утром возможна дымка.",
        "Вчера утром местами дымка.",
        "Сейчас дымка.",
        "Утром проверить видимость при дымке.",
        "Троодос: утром местами дымка.",
        "Москва: утром местами дымка.",
        "Утром местами дымка.\nУтром дымка не ожидается.",
        "✅ План: утром местами дымка.",
    ):
        d = build_cyprus_visual_decision(header + line, post_type="morning")
        assert not has_forecast_scene_haze(d.context), line
    for line, eligible in (("Завтра утром местами дымка.", True),
                           ("Утром местами дымка.", False),
                           ("Сегодня утром местами дымка.", False)):
        d = build_cyprus_visual_decision("Кипр завтра (16.07.2026)\nЛимассол: +31°, ветер 3 м/с.\n" + line,
                                         post_type="evening")
        assert has_forecast_scene_haze(d.context) == eligible, line
        assert scenario_for_context(d.context) == "unknown"


def haze_provider_success_and_failure_without_unsafe_fallback() -> None:
    from unittest.mock import patch
    import weather

    message = "Кипр завтра (16.07.2026)\nЛимассол: +31°, ветер 3 м/с.\nЗавтра утром местами локальная дымка/туман.\n🌊 Море: волна спокойная."
    with (patch.object(weather, "load_cyprus_visibility_diagnostics", return_value=None),
          patch.object(cyprus_image_recovery, "render_local_informative_cover",
                       side_effect=AssertionError("unsafe curated renderer called")) as renderer):
        with tempfile.TemporaryDirectory() as name:
            ok = _run_stage_failure_case(Path(name), message=message, seed_stale_provider_cache=True,
                                         repeat_after_failure=True,
                                         semantic_qa_evaluator=lambda *_a, **_kw: _semantic_qa_checks())
        assert ok["result"]["result"] == "sent", ok["result"]
        assert ok["result"]["backend"] == "pollinations"
        assert ok["result"]["backend_call_count"] >= 1
        assert ok["receipt"]["telegram_message_id"] == 4242
        assert ok["photo_calls"] == 1
        assert ok["repeat_result"]["result"] == "skipped_receipt_exists"
        for kwargs in (
            {"force_provider_failure": True},
            {"semantic_qa_evaluator": lambda *_a, **_kw: _semantic_qa_checks(weather_compatible=False)},
            {"semantic_qa_evaluator": lambda *_a, **_kw: {"checks": {}}},
        ):
            with tempfile.TemporaryDirectory() as name:
                failed = _run_stage_failure_case(Path(name), message=message, seed_stale_provider_cache=True, **kwargs)
            result = failed["result"]
            assert result["result"] == "skipped_no_compatible_fallback", result
            assert result["backend_call_count"] >= 1
            assert result["message_ids"] == []
            assert failed["receipt"] is None and failed["photo_calls"] == 0
            assert failed["history_entries"] == []
            assert result["local_fallback_generated"] is False
            assert result["local_render_failed"] is False
            assert safe_module.cy_morning_image_phase_for_result(result["result"]) == "image_skipped"
        renderer.assert_not_called()


def provider_semantic_qa_structured_request_contract() -> None:
    valid = json.dumps(_semantic_qa_checks())
    fake = _FakeOpenAISDK({
        "gemini-3.7-flash": _sdk_timeout(),
        "gemini-2.5-flash": valid,
    })
    with _patched_openai_sdk(fake):
        verdict = _evaluate_default_semantic_qa_with(None)
    assert verdict.accepted and verdict.model == "gemini-2.5-flash"
    assert fake.models == ["gemini-3.7-flash", "gemini-2.5-flash"]
    _assert_single_attempt_clients(fake)
    expected_schema = {
        "type": "object",
        "properties": {"checks": {
            "type": "object",
            "properties": {key: {"type": "boolean"} for key in cyprus_provider_image_qa.QA_CHECK_KEYS},
            "required": list(cyprus_provider_image_qa.QA_CHECK_KEYS),
            "additionalProperties": False,
        }},
        "required": ["checks"],
        "additionalProperties": False,
    }
    for call in fake.calls:
        assert call["max_tokens"] == 4096
        assert call["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "cyprus_provider_image_qa", "strict": True, "schema": expected_schema},
        }
        assert "reasoning_effort" not in call
        assert call["messages"][0]["content"][1]["type"] == "image_url"
    assert "temperature" not in fake.calls[0]
    assert fake.calls[1]["temperature"] == 0


def provider_semantic_qa_incomplete_response_fails_closed() -> None:
    valid = json.dumps(_semantic_qa_checks())
    usage = types.SimpleNamespace(completion_tokens=4096, prompt_tokens=800, total_tokens=4896,
                                  completion_tokens_details=types.SimpleNamespace(reasoning_tokens=4000))
    for reason, expected in (("length", "length"), ("content_filter", "content_filter"),
                             ("tool_calls", "tool_calls"), ("function_call", "function_call"),
                             (None, "missing"), ("UNTRUSTED_SENTINEL", "other")):
        response = _sdk_message(valid)
        response.choices[0].finish_reason = reason
        response.usage = usage
        fake = _FakeOpenAISDK({"gemini-3.7-flash": response, "gemini-2.5-flash": valid})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert not verdict.accepted and verdict.status == "unavailable"
        assert fake.models == ["gemini-3.7-flash"]
        assert verdict.diagnostics["response_finish_reason"] == expected
        assert verdict.diagnostics["response_completion_tokens"] == 4096
        assert verdict.diagnostics["response_reasoning_tokens"] == 4000
        assert verdict.diagnostics["response_content_sha256"] == hashlib.sha256(valid.encode()).hexdigest()
        assert verdict.diagnostics["response_requested_max_tokens"] == 4096
        assert "UNTRUSTED_SENTINEL" not in json.dumps(verdict.to_dict())
        assert valid not in json.dumps(verdict.to_dict())
    refusal = _sdk_message(valid)
    refusal.choices[0].message.refusal = "REFUSAL_SENTINEL"
    multiple = _sdk_message(valid)
    multiple.choices.append(multiple.choices[0])
    for response in (refusal, multiple, types.SimpleNamespace(choices=[]), _sdk_message(""),
                     _sdk_message(None), types.SimpleNamespace()):
        fake = _FakeOpenAISDK({"gemini-3.7-flash": response})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert verdict.status == "unavailable" and not verdict.accepted
        assert fake.models == ["gemini-3.7-flash"]
        assert "REFUSAL_SENTINEL" not in json.dumps(verdict.to_dict())
    # Normal completion still accepts the same nine checks.
    fake = _FakeOpenAISDK({"gemini-3.7-flash": valid})
    with _patched_openai_sdk(fake):
        verdict = _evaluate_default_semantic_qa_with(None)
    assert verdict.accepted and verdict.checks == _semantic_qa_checks()["checks"]


def provider_semantic_qa_malformed_transport_never_retries() -> None:
    valid = json.dumps(_semantic_qa_checks())
    # These are synthetic malformed responses, not reconstructed production bodies.
    malformed = (
        '```json\n{"checks":{"scene_family_present_and_dominant":true',
        valid + "\nprose",
        '{"x":' + " " * 498 + "!}",  # JSON error at char 503, not HTTP 503.
        valid.replace('"weather_compatible": true', '"weather_compatible": false, "weather_compatible": true'),
        '{"checks":{},' + valid[1:],  # Duplicate root key.
    )
    for content in malformed:
        response = _sdk_message(content)
        response.choices[0].finish_reason = "length" if content.startswith("```") else "stop"
        response.usage = types.SimpleNamespace(completion_tokens=4096, completion_tokens_details=None)
        fake = _FakeOpenAISDK({"gemini-3.7-flash": response, "gemini-2.5-flash": valid})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert not verdict.accepted and verdict.status == "unavailable", content[:32]
        assert verdict.error_type == "JSONDecodeError"
        assert fake.models == ["gemini-3.7-flash"]
        assert verdict.diagnostics["response_content_length"] == len(content)
        assert verdict.diagnostics["response_finish_reason"] == response.choices[0].finish_reason
    for payload in ({"checks": {}}, _semantic_qa_checks(weather_compatible=1),
                    {"checks": dict(_semantic_qa_checks()["checks"], unexpected=True)},
                    dict(_semantic_qa_checks(), unexpected=True), []):
        fake = _FakeOpenAISDK({"gemini-3.7-flash": json.dumps(payload)})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert not verdict.accepted and verdict.status == "unavailable"
        assert fake.models == ["gemini-3.7-flash"]
    # A rejected schema request or auth/quota response is not an availability retry.
    for status in (400, 401, 403, 429):
        error = RuntimeError("Invalid request: diagnostic mentions 503")
        error.status_code = status
        fake = _FakeOpenAISDK({"gemini-3.7-flash": error, "gemini-2.5-flash": valid})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert verdict.status == "unavailable" and not verdict.accepted
        assert fake.models == ["gemini-3.7-flash"]
    # Every existing semantic check remains a mandatory local veto, even with JSON Schema.
    for key, value in _semantic_qa_checks()["checks"].items():
        fake = _FakeOpenAISDK({"gemini-3.7-flash": json.dumps(_semantic_qa_checks(**{key: not value}))})
        with _patched_openai_sdk(fake):
            verdict = _evaluate_default_semantic_qa_with(None)
        assert verdict.status == "rejected" and not verdict.accepted, key
        assert fake.models == ["gemini-3.7-flash"]


def curated_rotation_respects_weather_pool_and_same_slot() -> None:
    from curated_fallback_cy import select_asset

    target = "2026-12-07"
    clear = types.SimpleNamespace(primary_weather="clear")
    kwargs = {"target_date": target, "post_type": "morning"}
    scenario, baseline, pool = select_asset(clear, **kwargs)
    assert scenario == "clear" and len(pool) == 2
    alternative = next(asset for asset in pool if asset != baseline)

    def record(asset, day="2026-12-06", mode="morning", scene="local_informative_cover"):
        return {"date": day, "post_type": mode, "selected_scene": scene, "curated_asset_id": asset}

    assert select_asset(clear, curated_history=[record(baseline)], **kwargs)[1] == alternative
    assert select_asset(clear, curated_history=[record(baseline, scene="provider")], **kwargs)[1] == baseline
    assert select_asset(clear, curated_history=[record(alternative, target), record(baseline)], **kwargs)[1] == alternative
    assert select_asset(clear, curated_history=[record(None, target), record(baseline)], **kwargs)[1] == baseline
    assert select_asset(clear, curated_history=[record("cy_rain_01", target)], **kwargs)[1] == baseline
    overcast = types.SimpleNamespace(primary_weather="overcast")
    _, _, clouds = select_asset(overcast, **kwargs)
    assert len(clouds) == 3
    history = [record(clouds[0], "2026-12-03"), record(clouds[1], "2026-12-04")]
    assert select_asset(overcast, curated_history=history, **kwargs)[1] == clouds[2]
    history.append(record(clouds[2], "2026-12-05"))
    assert select_asset(overcast, curated_history=history, **kwargs)[1] == clouds[0]
    rain = types.SimpleNamespace(actual_precipitation=True, primary_weather="clear")
    assert select_asset(rain, curated_history=history, **kwargs) == ("rain", "cy_rain_01", ("cy_rain_01",))
    try:
        select_asset(types.SimpleNamespace(primary_weather="unknown"), curated_history=history, **kwargs)
    except ValueError:
        pass
    else:
        raise AssertionError("history must not authorize unknown-weather fallback")


def curated_rotation_persists_identity_and_keeps_same_slot_bytes() -> None:
    from curated_fallback_cy import select_asset

    target = dt.date(2026, 7, 15)
    ctx = types.SimpleNamespace(primary_weather="clear")
    _, baseline, _ = select_asset(ctx, target_date=target.isoformat(), post_type="morning")
    # Choose a later slot whose old stateless hash would repeat this background.
    next_date = next(
        day.isoformat()
        for day in (target + dt.timedelta(days=i) for i in range(1, 31))
        if select_asset(ctx, target_date=day.isoformat(), post_type="morning")[1] == baseline
    )
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        history_path = tmp / "history.json"

        def render(name, day, history=()):
            return render_local_informative_cover(
                CLEAR_AIR_MESSAGE, target_date=day, post_type="morning",
                output_path=tmp / name, minimum_bytes=12000, curated_history=history,
            )

        first = render("first.png", target.isoformat())
        meta = first["metadata"]
        assert meta["curated_scenario"] == "clear" and meta["curated_asset_id"] == baseline
        recorded = cyprus_visual_dedup.record_cyprus_visual_publication(
            date_value=target.isoformat(), post_type="morning", image_path=first["path"],
            selected_scene="local_informative_cover", prompt_version=meta["renderer_version"],
            cache_key=meta["cache_key"], style_name="local_informative_cover",
            history_path=history_path, curated_asset_id=meta["curated_asset_id"],
        )
        history = cyprus_visual_dedup.load_cyprus_visual_reference_history([history_path])
        assert recorded["curated_asset_id"] == history[0]["curated_asset_id"] == baseline
        replay = render("replay.png", target.isoformat(), history)
        assert _sha256(Path(first["path"])) == _sha256(Path(replay["path"]))
        rotated = render("rotated.png", next_date, history)
        assert rotated["metadata"]["curated_pool"] == meta["curated_pool"]
        assert rotated["metadata"]["curated_asset_id"] != baseline
        assert rotated["metadata"]["cache_key"] != meta["cache_key"]
        with Image.open(rotated["path"]) as image:
            assert image.size == (1080, 1350)
            assert image.info["curated_asset_id"] == rotated["metadata"]["curated_asset_id"]


def curated_rotation_is_wired_to_publication_history() -> None:
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmp_name:
        with patch.object(
            cyprus_image_recovery, "render_local_informative_cover",
            wraps=cyprus_image_recovery.render_local_informative_cover,
        ) as renderer:
            outcome = _run_stage_failure_case(Path(tmp_name), force_provider_failure=True)
        assert renderer.call_args.kwargs["curated_history"] == []
    assert outcome["result"]["result"] == "sent"
    assert outcome["receipt"]["history_recorded"] is True
    assert outcome["history_entries"][-1]["curated_asset_id"] == "cy_windy_sea_01"
    ack = dt.datetime.fromisoformat(outcome["history_entries"][-1]["published_at_utc"])
    assert ack.utcoffset() == dt.timedelta(0)


def curated_rotation_retains_later_forecast_on_delayed_recovery() -> None:
    from curated_fallback_cy import select_asset

    ctx = types.SimpleNamespace(primary_weather="overcast")
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        history_path = tmp / "history.json"
        image_path = tmp / "fixture.png"
        Image.new("RGB", (64, 64), "navy").save(image_path)
        cyprus_visual_dedup.save_cyprus_visual_history([
            {"date": "2026-10-01", "post_type": "morning", "sha256": "old"},
            {"date": "2026-12-05", "post_type": "morning", "sha256": "legacy"},
        ], history_path)
        slots = (
            ("2026-12-06", "morning", "2026-12-06T03:10:00+00:00"),
            ("2026-12-08", "evening", "2026-12-07T12:10:00+00:00"),
            ("2026-12-07", "morning", "2026-12-07T12:20:00+00:00"),
        )
        chosen = []
        for day, mode, ack in slots:
            history = cyprus_visual_dedup.load_cyprus_visual_reference_history([history_path])
            _, asset, _ = select_asset(ctx, target_date=day, post_type=mode, curated_history=history)
            chosen.append(asset)
            cyprus_visual_dedup.record_cyprus_visual_publication(
                date_value=day, post_type=mode, image_path=image_path,
                selected_scene="local_informative_cover", prompt_version="fixture",
                cache_key=f"{day}-{mode}", style_name="local_informative_cover",
                history_path=history_path, curated_asset_id=asset, published_at_utc=ack,
            )
        history = cyprus_visual_dedup.load_cyprus_visual_reference_history([history_path])
        assert len(set(chosen)) == 3
        assert [e["date"] for e in history] == ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08"]
        assert history[-1]["curated_asset_id"] == chosen[1]
        assert history[-1]["published_at_utc"] == slots[1][2]
        assert not cyprus_visual_dedup._within_days(history[-1], dt.date(2026, 12, 7), 14)
        assert not cyprus_visual_dedup._within_days(history[-1], dt.date(2026, 12, 7), 30)
        assert select_asset(ctx, target_date="2026-12-08", post_type="morning", curated_history=history)[1] == chosen[0]


def curated_rotation_uses_ack_order_without_reordering_dedup_history() -> None:
    from curated_fallback_cy import select_asset

    ctx = types.SimpleNamespace(primary_weather="clear")
    day = "2026-12-08"
    _, baseline, pool = select_asset(ctx, target_date=day, post_type="morning")
    a, b = pool

    def row(asset, date_value, mode, ack, digest):
        return {"date": date_value, "post_type": mode, "selected_scene": "local_informative_cover",
                "curated_asset_id": asset, "published_at_utc": ack, "sha256": digest}

    evening = row(a, day, "evening", "2026-12-07T14:10:00.100000+02:00", "a")
    recovery = row(b, "2026-12-07", "morning", "2026-12-07T12:10:00.200000Z", "b")
    legacy = row(a, "2026-12-09", "evening", "bad timestamp", "legacy")
    with tempfile.TemporaryDirectory() as tmp_name:
        history_path = Path(tmp_name) / "history.json"
        cyprus_visual_dedup.save_cyprus_visual_history([evening, recovery, legacy], history_path)
        history = cyprus_visual_dedup.load_cyprus_visual_reference_history([history_path])
    assert [entry["sha256"] for entry in history] == ["b", "a", "legacy"]
    assert select_asset(ctx, target_date=day, post_type="morning", curated_history=history)[1] == a
    # Same-slot identity takes priority over LRU, even if list order is reversed.
    assert select_asset(ctx, target_date=day, post_type="evening", curated_history=history)[1] == a
    newer_same_slot = row(b, day, "evening", "2026-12-07T12:11:00Z", "new")
    assert select_asset(ctx, target_date=day, post_type="evening", curated_history=[newer_same_slot, evening])[1] == b
    # Missing and naive timestamps are legacy: preserve supplied order and old hash behavior.
    missing = {key: value for key, value in evening.items() if key != "published_at_utc"}
    naive = dict(recovery, published_at_utc="2026-12-07T12:10:00")
    assert select_asset(ctx, target_date=day, post_type="morning", curated_history=[missing, naive])[1] == a
    assert select_asset(ctx, target_date=day, post_type="morning")[1] == baseline



def structured_visual_weather_reaches_canonical_context() -> None:
    """P1-C R4: the orchestrator feeds the structured target-day forecast to the
    canonical context; without it the production-derived post stays unknown."""
    from unittest.mock import patch
    import curated_fallback_cy
    import weather

    tests_dir = str(ROOT / "tools")
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import test_visual_cy as visual_tests  # production-derived fixture (not production evidence)

    text = visual_tests.P1C_R4_FORMAT_V2_0812
    structured = visual_tests._r4_structured()
    captured: list[object] = []

    class _StopAfterContext(Exception):
        pass

    real_scenario = curated_fallback_cy.scenario_for_context

    def spy(ctx):
        captured.append(ctx)
        if getattr(ctx, "structured_weather_status", "absent") == "valid":
            raise _StopAfterContext("stop before any provider work")
        return real_scenario(ctx)

    with (
        patch.object(weather, "load_cyprus_visibility_diagnostics",
                     return_value=dict(visual_tests.P1C_R4_VISIBILITY_0812)),
        patch.object(curated_fallback_cy, "scenario_for_context", side_effect=spy),
        patch.object(cyprus_visual_dedup, "ensure_pillow_for_visual_dedup", return_value=True),
        patch.object(cyprus_visual_dedup, "load_cyprus_visual_history", return_value=[]),
        patch.object(cyprus_visual_dedup, "load_cyprus_visual_reference_history", return_value=[]),
        patch.object(cyprus_visual_dedup, "record_cyprus_visual_publication") as history,
        patch.object(cyprus_image_recovery, "load_provider_health", return_value={"providers": {}}),
        patch.object(imagegen, "generate_astro_image_outcome_with_exclusions",
                     side_effect=AssertionError("provider called")) as provider,
        patch.object(cyprus_image_recovery, "render_local_informative_cover",
                     side_effect=AssertionError("renderer called")) as renderer,
        patch.object(cyprus_provider_image_qa, "evaluate_cyprus_provider_image_qa",
                     side_effect=AssertionError("QA called")) as qa,
        patch.object(safe_module, "Bot", side_effect=AssertionError("Telegram called")) as bot,
        patch.object(safe_module, "TOKEN", "fixture-token"),
        patch.object(safe_module, "_cy_is_production_image_send", return_value=True),
        patch.object(safe_module, "_cy_write_image_delivery_receipt") as receipt,
        patch.object(safe_module, "_cy_write_image_diagnostics") as diagnostics,
        patch.object(safe_module, "is_valid_cy_image_receipt", return_value=False),
        patch.object(safe_module, "cy_image_delivery_state", return_value=""),
        patch.object(safe_module, "has_valid_cy_text_delivery", return_value=True),
    ):
        # Production behaviour (no structured context): skipped, zero provider calls.
        result = asyncio.run(safe_module._build_safe_test_image(
            text, "morning", generate_image=True, send_image_to_test=False,
            send_image_to_chat=True, image_chat_id=777, provider_semantic_qa_evaluator=None,
        ))
        assert result["result"] == "skipped_unknown_weather", result
        assert result["backend_call_count"] == 0
        metadata = diagnostics.call_args.kwargs["prompt_metadata"]
        assert metadata["primary_weather"] == "unknown"
        assert metadata["structured_weather_status"] == "absent"
        assert captured and captured[-1].primary_weather == "unknown"
        # Same post with the structured forecast: the canonical context is no longer unknown.
        asyncio.run(safe_module._build_safe_test_image(
            text, "morning", generate_image=True, send_image_to_test=False,
            send_image_to_chat=True, image_chat_id=777, provider_semantic_qa_evaluator=None,
            structured_visual_weather=structured,
        ))
        ctx = captured[-1]
        assert ctx.primary_weather == "mixed" and ctx.sky_source == "structured_daily_forecast"
        assert ctx.weather_code == 0  # the single hourly code is carried, not used for sky
        for guard in (provider, renderer, qa, bot, receipt, history):
            guard.assert_not_called()

    # The orchestrator helper derives the target date from the post type only.
    evidence = {"city_checks": [visual_tests._r4_city("Limassol", 2, "2026-12-08")],
                "city_expected_checks": 1}
    class _Day:  # duck-typed local date; the helper only needs add()/to_date_string()
        def __init__(self, value: dt.date) -> None:
            self.value = value

        def add(self, *, days: int) -> "_Day":
            return _Day(self.value + dt.timedelta(days=days))

        def to_date_string(self) -> str:
            return self.value.isoformat()

    base = _Day(dt.date(2026, 12, 8))
    morning = safe_module._cy_structured_visual_weather(evidence, "morning", base)
    evening = safe_module._cy_structured_visual_weather(evidence, "evening", base)
    assert morning["target_date"] == "2026-12-08" and morning["post_type"] == "morning"
    assert evening["target_date"] == "2026-12-09" and evening["post_type"] == "evening"
    # P1-C R4.1: the orchestrator supplies the mandatory city set with read multiplicity.
    assert morning["expected_city_reads"] == {"Limassol": 2, "Pafos": 2, "Paralimni": 2, "Larnaca": 2,
                                              "Nicosia": 1, "Troodos": 1}
    assert evening["expected_city_reads"] == {"Limassol": 1, "Pafos": 1, "Paralimni": 1, "Larnaca": 1,
                                              "Nicosia": 1, "Troodos": 1}
    assert safe_module._cy_structured_visual_weather(evidence, "weekly", base) is None
    assert safe_module._cy_structured_visual_weather({}, "morning", base) is None
    assert safe_module._cy_structured_visual_weather(evidence, "morning", "not-a-date") is None
    source = inspect.getsource(safe_module.main)
    assert "_cy_structured_visual_weather(weather_evidence, mode, base_date)" in source
    assert "structured_visual_weather=structured_visual_weather" in source


def main() -> None:
    checks = (
        curated_rotation_retains_later_forecast_on_delayed_recovery,
        curated_rotation_uses_ack_order_without_reordering_dedup_history,
        curated_rotation_respects_weather_pool_and_same_slot,
        curated_rotation_persists_identity_and_keeps_same_slot_bytes,
        curated_rotation_is_wired_to_publication_history,
        provider_semantic_qa_structured_request_contract,
        provider_semantic_qa_incomplete_response_fails_closed,
        provider_semantic_qa_malformed_transport_never_retries,
        forecast_scene_haze_provider_only_contract,
        haze_provider_success_and_failure_without_unsafe_fallback,
        unknown_weather_truth_and_curated_routes,
        unknown_weather_skips_generation_without_delivery,
        structured_visual_weather_reaches_canonical_context,
        provider_semantic_qa_structured_verdicts_are_deterministic,
        provider_semantic_qa_fenced_json_sdk_contract,
        provider_semantic_qa_json_decode_diagnostics_are_bounded_and_classified,
        provider_semantic_qa_json_decode_diagnostics_do_not_expand_fallback,
        provider_semantic_qa_503_falls_back_to_25_accept,
        provider_semantic_qa_503_falls_back_to_25_reject,
        provider_semantic_qa_primary_and_fallback_unavailable_fail_closed,
        provider_semantic_qa_valid_primary_does_not_call_fallback,
        provider_semantic_qa_malformed_primary_does_not_call_fallback,
        provider_semantic_qa_explicit_nondefault_primary_is_not_overridden,
        provider_semantic_qa_offline_sdk_stub_mirrors_real_sdk,
        provider_semantic_qa_sdk_timeout_falls_back_to_25_accept,
        provider_semantic_qa_sdk_timeout_falls_back_to_25_reject,
        provider_semantic_qa_double_sdk_timeout_fails_closed,
        provider_semantic_qa_double_sdk_timeout_publishes_local_informative_cover,
        provider_semantic_qa_non_availability_failures_do_not_fall_back,
        provider_semantic_qa_sdk_timeout_on_explicit_nondefault_primary_does_not_fall_back,
        drizzle_and_thunderstorm_cover_copy_preserves_factual_intensity,
        image_delivery_receipt_survives_history_and_enrichment_failures,
        ambiguous_photo_and_lost_receipt_block_primary_and_recovery,
        local_cover_exact_duplicate_contract_is_exact_only,
        semantic_qa_rejection_exhausts_provider_candidates_then_uses_local_cover,
        semantic_qa_unavailable_is_called_once_and_fails_closed_to_local_cover,
        ai_primary_presentation_full_bleed_metadata_and_fact_counts_are_safe,
        ai_primary_presentation_header_respects_telegram_safe_top,
        ai_primary_presentation_keeps_raw_history_and_published_receipt_separate,
        ai_presentation_failure_falls_through_to_existing_local_cover,
        forecast_threshold_warning_copy_is_provenance_safe,
        informative_cover_variants_rotate_and_keep_preview_contrast,
        local_informative_cover_is_valid_deterministic_and_factual,
        informative_cover_long_facts_fit_pixel_bounds,
        local_cover_graphics_and_cache_follow_confirmed_facts,
        provider_health_is_date_and_namespace_scoped,
        primary_evening_incident_sends_local_visual_before_text,
        image_receipt_recheck_closes_primary_and_recovery_send_race,
        informative_cover_failure_falls_through_to_text_without_stale_image,
        local_cover_reuses_precomputed_context_without_reparse,
        canonical_decision_is_not_rebuilt_after_provider_success,
        error_stage_reports_the_failing_lifecycle_stage,
        error_stage_is_none_on_successful_send,
    )
    for check in checks:
        check()
        print(f"PASS: {check.__name__}")
    print(f"OK: {len(checks)} Cyprus local image fallback checks passed")


if __name__ == "__main__":
    main()
