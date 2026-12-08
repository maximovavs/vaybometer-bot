from __future__ import annotations

from datetime import date, datetime, timezone
import base64
import hashlib
import io
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from PIL import Image, ImageDraw, ImageFont, ImageStat, PngImagePlugin

CATALOG_VERSION = "cy_curated_fallback_v1"
ASSET_ROOT = Path(__file__).resolve().parent / "assets" / "fallback" / "cy"
MANIFEST_PATH = ASSET_ROOT / "manifest.json"
OUTPUT_SIZE = (1080, 1350)
BRANDING = "VAYBOMETER · CYPRUS"

def _manifest() -> dict[str, Any]:
    payload = json.loads(MANIFEST_PATH.read_text("utf-8"))
    if payload.get("version") != CATALOG_VERSION:
        raise RuntimeError("invalid Cyprus curated fallback manifest version")
    if payload.get("canvas") != [1080, 1350]:
        raise RuntimeError("invalid Cyprus curated fallback canvas")
    return payload

_MANIFEST = _manifest()
_ASSET_ORDER = tuple(str(value) for value in _MANIFEST["asset_order"])
_SCENARIO_POOLS = {
    str(key): tuple(str(value) for value in values)
    for key, values in _MANIFEST["scenario_pools"].items()
}
ATLAS_CELL_SIZE = tuple(int(value) for value in _MANIFEST["cell_size"])

def _asset_box(asset_id: str) -> tuple[int, int, int, int]:
    index = _ASSET_ORDER.index(asset_id)
    col, row = index % int(_MANIFEST["columns"]), index // int(_MANIFEST["columns"])
    w, h = ATLAS_CELL_SIZE
    return col * w, row * h, (col + 1) * w, (row + 1) * h

def _load_atlas() -> Image.Image:
    encoded = "".join(
        (ASSET_ROOT / str(name)).read_text("ascii")
        for name in _MANIFEST["atlas_parts"]
    )
    raw = base64.b64decode(encoded, validate=True)
    with Image.open(io.BytesIO(raw)) as atlas:
        expected = tuple(int(value) for value in _MANIFEST["atlas_size"])
        if atlas.size != expected:
            raise RuntimeError(f"invalid Cyprus curated atlas size: {atlas.size}; expected {expected}")
        return atlas.convert("RGB")

def scenario_for_context(ctx: Any) -> str:
    visibility = str(getattr(ctx, "visibility_condition", "") or "").lower()
    dust_class = str(getattr(ctx, "dust_vs_fog_classification", "") or "").lower()
    if bool(getattr(ctx, "explicit_storm", False)) or bool(getattr(ctx, "inland_thunder_risk", False)):
        return "thunderstorm"
    if bool(getattr(ctx, "actual_precipitation", False)):
        return "rain"
    if visibility in {"dense_fog", "fog", "mist"} or dust_class in {"fog", "mist", "dense_fog"}:
        return "fog"
    dust = (
        visibility == "dust_haze"
        or bool(getattr(ctx, "dust_hint", None))
        or str(getattr(ctx, "primary_weather", "")) == "dusty"
        or dust_class == "dust_haze"
    )
    if dust:
        values = [getattr(ctx, "current_visibility_m", None), getattr(ctx, "morning_min_visibility_m", None)]
        visible = [float(value) for value in values if isinstance(value, (int, float))]
        if visible and min(visible) <= 4000:
            return "dust_extreme"
        return "dust"
    if (
        bool(getattr(ctx, "severe_wind", False))
        or bool(getattr(ctx, "strong_wind", False))
        or str(getattr(ctx, "sea_state_hint", "")) == "rough"
    ):
        return "strong_wind"
    primary = str(getattr(ctx, "primary_weather", "") or "").lower()
    temp_max = getattr(ctx, "temp_max", None)
    if primary == "hot" or (isinstance(temp_max, (int, float)) and float(temp_max) >= 33.0):
        return "hot"
    if primary in {"cloudy", "overcast"}:
        return "overcast"
    if primary in {"mixed", "partly_cloudy"}:
        return "partly_cloudy"
    # Time of day and good visibility do not establish clear sky. Preserve
    # the confirmed hazard/heat/cloud scenarios above; fail closed otherwise.
    if primary != "clear":
        return "unknown"
    period = str(getattr(ctx, "visual_forecast_period", "") or "").lower()
    if any(token in period for token in ("sunset", "twilight")):
        return "sunset"
    return "clear"

def _curated_publication_order(entry: Mapping[str, Any]) -> tuple[int, datetime]:
    """Order timestamped ACKs independently of forecast-date dedup history."""
    stamp = entry.get("published_at_utc")
    if isinstance(stamp, str):
        try:
            parsed = datetime.fromisoformat(stamp)
            if parsed.tzinfo is not None:
                return (1, parsed.astimezone(timezone.utc))
        except (ValueError, OverflowError):
            pass
    # Legacy rows have no reliable publication time. Keep their supplied order
    # before known ACKs; do not infer publication time from the forecast date.
    return (0, datetime.min.replace(tzinfo=timezone.utc))


def select_asset(
    ctx: Any,
    *,
    target_date: str,
    post_type: str,
    curated_history: Iterable[Mapping[str, Any]] = (),
) -> tuple[str, str, tuple[str, ...]]:
    scenario = scenario_for_context(ctx)
    if scenario == "unknown":
        raise ValueError("unknown Cyprus weather has no approved neutral curated asset")
    pool = _SCENARIO_POOLS[scenario]
    seed = hashlib.sha256(f"{target_date}|{post_type}|{scenario}|{CATALOG_VERSION}".encode("utf-8")).digest()
    offset = int.from_bytes(seed[:4], "big") % len(pool)
    ordered = pool[offset:] + pool[:offset]
    # The existing hash is the deterministic tie-breaker, including empty or
    # legacy history. Never use an asset outside the approved weather pool.
    last_used: dict[str, int] = {}
    same_slot: Mapping[str, Any] | None = None
    local_history = sorted(
        (entry for entry in curated_history
         if isinstance(entry, Mapping) and entry.get("selected_scene") == "local_informative_cover"),
        key=_curated_publication_order,
    )
    for index, entry in enumerate(local_history):
        if entry.get("date") == target_date and entry.get("post_type") == post_type:
            same_slot = entry
        asset = entry.get("curated_asset_id")
        if isinstance(asset, str) and asset in pool:
            last_used[asset] = index
    if same_slot is not None:
        # Keep a recovery of the same slot byte-stable when facts are unchanged.
        # Old history without asset identity retains the original hash choice.
        asset = same_slot.get("curated_asset_id")
        return scenario, asset if isinstance(asset, str) and asset in pool else ordered[0], pool
    asset_id = min(ordered, key=lambda asset: last_used.get(asset, -1))
    return scenario, asset_id, pool

def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    names = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size=size)
        except OSError:
            continue
    return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size=size)

def _text_color(image: Image.Image, box: tuple[int, int, int, int]) -> tuple[int, int, int]:
    sample = image.crop(box).resize((1, 1))
    r, g, b = ImageStat.Stat(sample).mean[:3]
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return (9, 31, 46) if luminance >= 145 else (250, 252, 250)

def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines

def render_curated_cover(
    ctx: Any,
    facts: Mapping[str, str],
    *,
    target_date: str,
    post_type: str,
    output_path: str | Path,
    minimum_bytes: int,
    extra_metadata: Mapping[str, Any] | None = None,
    curated_history: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    scenario, asset_id, pool = select_asset(
        ctx, target_date=target_date, post_type=post_type, curated_history=curated_history,
    )
    atlas = _load_atlas()
    image = atlas.crop(_asset_box(asset_id)).resize(OUTPUT_SIZE, Image.Resampling.LANCZOS)

    draw = ImageDraw.Draw(image)
    title_box = (42, 84, 710, 230)
    date_box = (865, 84, 1034, 240)
    facts_box = (38, 828, 762, 1232)
    title_color = _text_color(image, title_box)
    facts_color = _text_color(image, facts_box)
    date_color = _text_color(image, date_box)
    title_font = _font(49, bold=True)
    brand_font = _font(22, bold=False)
    date_font = _font(30, bold=True)
    fact_font = _font(40, bold=True)

    headline = str(facts.get("headline") or "КИПР СЕГОДНЯ")
    stroke = (255, 255, 255) if title_color[0] < 100 else (0, 0, 0)
    draw.text((70, 102), headline, font=title_font, fill=title_color, stroke_width=1, stroke_fill=stroke)
    draw.text((72, 166), BRANDING, font=brand_font, fill=title_color)
    date_label = date.fromisoformat(target_date).strftime("%d.%m")
    db = draw.textbbox((0, 0), date_label, font=date_font)
    dx = date_box[0] + (date_box[2] - date_box[0] - (db[2] - db[0])) // 2
    dy = date_box[1] + (date_box[3] - date_box[1] - (db[3] - db[1])) // 2
    draw.text((dx, dy), date_label, font=date_font, fill=date_color)

    values = [str(facts.get(key) or "") for key in ("primary_fact", "secondary_fact", "tertiary_fact")]
    values = [re.sub(r"^[^\wА-ЯЁ+]+\s*", "", value, flags=re.I) for value in values if value]
    y = 865
    layout: list[dict[str, Any]] = []
    for value in values[:3]:
        lines = _wrap(draw, value, fact_font, 645)
        font = fact_font
        if len(lines) > 2:
            font = _font(34, bold=True)
            lines = _wrap(draw, value, font, 645)
        origins = []
        for line in lines[:2]:
            stroke = (255, 255, 255) if facts_color[0] < 100 else (0, 0, 0)
            draw.text((78, y), line, font=font, fill=facts_color, stroke_width=1, stroke_fill=stroke)
            origins.append([78, y])
            y += 50 if font is fact_font else 44
        layout.append({"source_fact": value, "lines": lines[:2], "origins": origins})
        y += 22

    rendered_lines = [BRANDING, headline, *values]
    rendered_text = "\n".join(rendered_lines[:5])
    cache_payload = {
        "catalog_version": CATALOG_VERSION,
        "asset_id": asset_id,
        "scenario": scenario,
        "target_date": target_date,
        "post_type": post_type,
        "headline": headline,
        "facts": values,
    }
    cache_json = json.dumps(cache_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    cache_key = f"{CATALOG_VERSION}:{hashlib.sha256(cache_json.encode('utf-8')).hexdigest()}"
    output = Path(output_path).with_suffix(".png")
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = {
        "backend": "local_informative_cover",
        "renderer_version": CATALOG_VERSION,
        "generator_version": CATALOG_VERSION,
        "catalog_version": CATALOG_VERSION,
        "branding": BRANDING,
        "branding_bbox": json.dumps(list(title_box), separators=(",", ":")),
        "curated_scenario": scenario,
        "curated_asset_id": asset_id,
        "curated_pool": json.dumps(list(pool), ensure_ascii=False, separators=(",", ":")),
        "cover_variant": asset_id,
        "target_date": target_date,
        "post_type": post_type,
        "headline": headline,
        "primary_fact": str(facts.get("primary_fact") or ""),
        "secondary_fact": str(facts.get("secondary_fact") or ""),
        "tertiary_fact": str(facts.get("tertiary_fact") or ""),
        "fact_layout": json.dumps(layout, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        "rendered_text": rendered_text,
        "palette": scenario,
        "cache_key": cache_key,
    }
    if extra_metadata:
        metadata.update({str(key): value for key, value in extra_metadata.items()})
    info = PngImagePlugin.PngInfo()
    for key, value in metadata.items():
        info.add_text(key, str(value))
    image.save(output, format="PNG", pnginfo=info, compress_level=6)
    if output.stat().st_size <= int(minimum_bytes):
        image.save(output, format="PNG", pnginfo=info, compress_level=0)
    if output.stat().st_size <= int(minimum_bytes):
        raise RuntimeError(f"curated Cyprus fallback cover is too small: {output.stat().st_size}")
    return {"path": str(output), "bytes": output.stat().st_size, "metadata": metadata}
