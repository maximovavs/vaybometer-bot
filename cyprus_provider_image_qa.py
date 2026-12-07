#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strict provider-only semantic QA for Cyprus generated images."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import json
import mimetypes
import os
import re
from pathlib import Path
from typing import Any


QA_CHECK_KEYS = (
    "scene_family_present_and_dominant",
    "composition_present_and_dominant",
    "cyprus_mediterranean_character",
    "tropical_or_jungle_mismatch",
    "major_landscape_or_architecture_malformed",
    "weather_compatible",
    "visible_text_logo_or_watermark",
    "screenshot_or_ui",
    "photographic_editorial_realism",
)


DEFAULT_QA_MODEL = "gemini-3.7-flash"
DEFAULT_QA_AVAILABILITY_FALLBACK_MODEL = "gemini-2.5-flash"
_RETRYABLE_QA_AVAILABILITY_STATUS_CODES = frozenset({502, 503, 504})
# A reasoning model can spend the old 500-token cap before emitting the checks.
# Keep a bounded budget; timeout and model-availability retry policy are unchanged.
_QA_MAX_OUTPUT_TOKENS = 4096


@dataclass(frozen=True)
class ProviderImageQAVerdict:
    status: str
    accepted: bool
    reason: str
    checks: dict[str, bool]
    model: str = ""
    error_type: str = ""
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "accepted": self.accepted,
            "reason": self.reason,
            "checks": dict(self.checks),
            "model": self.model,
            "error_type": self.error_type,
            "diagnostics": dict(self.diagnostics),
        }


def _context_value(context: object, key: str) -> Any:
    if isinstance(context, Mapping):
        return context.get(key)
    return getattr(context, key, None)


def build_provider_image_qa_request(
    *,
    selected_scene: str,
    composition: str,
    visual_context: object,
) -> dict[str, Any]:
    """Build a narrow factual request without secrets or image bytes."""
    hazards = _context_value(visual_context, "hazards")
    if not isinstance(hazards, (list, tuple)):
        hazards = []
    return {
        "requested_scene_family": str(selected_scene or "").strip(),
        "required_dominant_composition": str(composition or "").strip(),
        "weather_context": {
            "post_type": _context_value(visual_context, "post_type"),
            "weather_main": _context_value(visual_context, "weather_main"),
            "hazards": [str(item) for item in hazards],
            "visibility_condition": _context_value(visual_context, "visibility_condition"),
            "visibility_haze": bool(_context_value(visual_context, "visibility_haze")),
            "actual_precipitation": bool(_context_value(visual_context, "actual_precipitation")),
            "strong_wind": bool(_context_value(visual_context, "strong_wind")),
            "severe_wind": bool(_context_value(visual_context, "severe_wind")),
            "explicit_storm": bool(_context_value(visual_context, "explicit_storm")),
            "sea_state_hint": _context_value(visual_context, "sea_state_hint"),
        },
    }


_QA_EXCEPTION_DIAGNOSTIC_KEYS = (
    "response_shape",
    "response_content_length",
    "response_content_sha256",
    "json_error_msg",
    "json_error_pos",
    "json_error_lineno",
    "json_error_colno",
    "response_finish_reason",
    "response_choice_count",
    "response_requested_max_tokens",
    "response_completion_tokens",
    "response_reasoning_tokens",
    "response_prompt_tokens",
    "response_total_tokens",
)


def _response_diagnostics(response: object, content: object, finish_reason: object) -> dict[str, Any]:
    """Record only bounded transport metadata, never response text or image bytes."""
    reason = finish_reason if isinstance(finish_reason, str) and finish_reason in {
        "stop", "length", "content_filter", "tool_calls", "function_call",
    } else "missing" if finish_reason is None else "other"
    diagnostics: dict[str, Any] = {
        "response_finish_reason": reason,
        "response_requested_max_tokens": _QA_MAX_OUTPUT_TOKENS,
    }
    choices = getattr(response, "choices", None)
    if isinstance(choices, (list, tuple)):
        diagnostics["response_choice_count"] = len(choices)
    if isinstance(content, str):
        diagnostics["response_content_length"] = len(content)
        diagnostics["response_content_sha256"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
    usage = getattr(response, "usage", None)
    for key in ("completion_tokens", "prompt_tokens", "total_tokens"):
        value = getattr(usage, key, None)
        if type(value) is int and 0 <= value <= 2**31 - 1:
            diagnostics[f"response_{key}"] = value
    reasoning = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None)
    if type(reasoning) is int and 0 <= reasoning <= 2**31 - 1:
        diagnostics["response_reasoning_tokens"] = reasoning
    return diagnostics


class _QAResponseError(RuntimeError):
    """An invalid/incomplete response, not a model availability error."""


def _json_decode_diagnostics(content: str, exc: json.JSONDecodeError) -> dict[str, Any]:
    stripped = str(content).strip()
    if stripped.startswith("```"):
        response_shape = "code_fenced_json"
    elif not stripped.startswith("{"):
        response_shape = "non_json_prose"
    elif not stripped.endswith("}"):
        response_shape = "truncated_or_incomplete_json"
    else:
        response_shape = "syntax_invalid_json"
    return {
        "response_shape": response_shape,
        "response_content_length": len(content),
        "response_content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "json_error_msg": str(exc.msg),
        "json_error_pos": int(exc.pos),
        "json_error_lineno": int(exc.lineno),
        "json_error_colno": int(exc.colno),
    }


def _exception_diagnostics(exc: Exception) -> dict[str, Any]:
    raw = getattr(exc, "qa_diagnostics", None)
    if not isinstance(raw, Mapping):
        return {}
    diagnostics: dict[str, Any] = {}
    for key in _QA_EXCEPTION_DIAGNOSTIC_KEYS:
        value = raw.get(key)
        if isinstance(value, (str, int, bool)):
            diagnostics[key] = value
    return diagnostics


def _unavailable(
    reason: str,
    *,
    model: str = "",
    error_type: str = "",
    diagnostics: Mapping[str, Any] | None = None,
) -> ProviderImageQAVerdict:
    return ProviderImageQAVerdict(
        status="unavailable",
        accepted=False,
        reason=reason,
        checks={},
        model=model,
        error_type=error_type,
        diagnostics=dict(diagnostics or {}),
    )


def _structured_verdict(payload: object, *, model: str = "") -> ProviderImageQAVerdict:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return _unavailable("invalid_structured_response", model=model, error_type="JSONDecodeError")
    if not isinstance(payload, Mapping):
        return _unavailable("invalid_structured_response", model=model, error_type="TypeError")
    checks = payload.get("checks")
    if not isinstance(checks, Mapping) or set(checks) != set(QA_CHECK_KEYS):
        return _unavailable("invalid_structured_response", model=model, error_type="SchemaError")
    normalized: dict[str, bool] = {}
    for key in QA_CHECK_KEYS:
        value = checks.get(key)
        if type(value) is not bool:
            return _unavailable("invalid_structured_response", model=model, error_type="SchemaError")
        normalized[key] = value

    failures: list[str] = []
    if not normalized["scene_family_present_and_dominant"]:
        failures.append("requested_scene_not_dominant")
    if not normalized["composition_present_and_dominant"]:
        failures.append("required_composition_not_dominant")
    if not normalized["cyprus_mediterranean_character"]:
        failures.append("cyprus_mediterranean_character_missing")
    if normalized["tropical_or_jungle_mismatch"]:
        failures.append("tropical_jungle_mismatch")
    if normalized["major_landscape_or_architecture_malformed"]:
        failures.append("malformed_major_structure")
    if not normalized["weather_compatible"]:
        failures.append("weather_mismatch")
    if normalized["visible_text_logo_or_watermark"]:
        failures.append("visible_text_logo_watermark")
    if normalized["screenshot_or_ui"]:
        failures.append("screenshot_ui")
    if not normalized["photographic_editorial_realism"]:
        failures.append("non_photographic_or_fantasy")

    if failures:
        return ProviderImageQAVerdict(
            status="rejected",
            accepted=False,
            reason=failures[0],
            checks=normalized,
            model=model,
        )
    return ProviderImageQAVerdict(
        status="accepted",
        accepted=True,
        reason="accepted",
        checks=normalized,
        model=model,
    )



def _provider_image_qa_primary_model() -> str:
    return (
        (os.getenv("CY_PROVIDER_IMAGE_QA_MODEL") or "").strip()
        or (os.getenv("GEMINI_MODEL") or "").strip()
        or DEFAULT_QA_MODEL
    )


def _provider_image_qa_availability_fallback_model(primary_model: str) -> str:
    """Fallback only for the canonical 3.7 primary; explicit non-default models stay single-model."""
    return (
        DEFAULT_QA_AVAILABILITY_FALLBACK_MODEL
        if str(primary_model or "").strip() == DEFAULT_QA_MODEL
        else ""
    )


def _exception_status_code(exc: Exception) -> int | None:
    raw = getattr(exc, "status_code", None)
    if raw is None:
        raw = getattr(getattr(exc, "response", None), "status_code", None)
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _is_openai_request_timeout(exc: Exception) -> bool:
    """True only for the OpenAI SDK's own request timeout, not other connection errors."""
    try:
        from openai import APITimeoutError  # type: ignore
    except Exception:
        return False
    return isinstance(exc, APITimeoutError)


def _is_retryable_model_availability_failure(exc: Exception) -> bool:
    # A JSONDecodeError may contain "503" as a character offset. It is not HTTP 503.
    if isinstance(exc, (json.JSONDecodeError, _QAResponseError)):
        return False
    # A timed-out primary call is a temporary availability failure: the SDK runs
    # with max_retries=0, so the single 2.5 fallback is the only retry.
    if _is_openai_request_timeout(exc):
        return True
    status_code = _exception_status_code(exc)
    if status_code in _RETRYABLE_QA_AVAILABILITY_STATUS_CODES:
        return True
    if status_code in {400, 401, 403, 429}:
        return False
    message = str(exc).casefold()
    return any(
        token in message
        for token in (
            "503",
            "service unavailable",
            "temporarily unavailable",
            "high demand",
            "overloaded",
        )
    )


def _parse_single_json_document(content: str) -> Mapping[str, Any]:
    """Accept only an entire JSON object, optionally in one JSON code fence.

    Never extract embedded JSON from prose or concatenate separate objects. Schema,
    semantic weather truth and all visual guards remain separate mandatory checks.
    """
    document = content.strip()
    if document.startswith("```"):
        fence = re.fullmatch(
            r"```(?:json)?[ \t]*\r?\n(?P<body>.*?)\r?\n```",
            document,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if fence is None:
            raise json.JSONDecodeError("Invalid fenced JSON document", content, 0)
        document = fence.group("body")
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise json.JSONDecodeError("Duplicate JSON object key", document, 0)
            result[key] = value
        return result

    parsed = json.loads(document, object_pairs_hook=unique_keys)
    if not isinstance(parsed, Mapping):
        raise _QAResponseError("Gemini semantic QA returned non-object JSON")
    return parsed


def _gemini_structured_evaluator(
    image_path: Path,
    request: Mapping[str, Any],
    *,
    model: str | None = None,
) -> Mapping[str, Any]:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    try:
        from openai import OpenAI  # type: ignore
    except Exception as exc:
        raise RuntimeError("OpenAI SDK is unavailable") from exc

    model = str(model or _provider_image_qa_primary_model()).strip()
    mime_type = mimetypes.guess_type(image_path.name)[0] or "image/jpeg"
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    data_url = f"data:{mime_type};base64,{encoded}"

    schema_example = {
        "checks": {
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
    }
    instructions = (
        "Inspect this weather editorial image only for the requested semantic contract. "
        "Do not score beauty or aesthetics. Return JSON only, with exactly the schema shown. "
        "Every value in checks must be a JSON boolean. Scene family and composition must be "
        "present and visually dominant, not merely possible. Cyprus/Mediterranean character "
        "must be geographically plausible. Reject incompatible tropical/jungle character, "
        "major malformed landscape/architecture, weather contradiction, visible text/logo/"
        "watermark, screenshot/UI, illustration/fantasy, or failure of photographic editorial realism.\n"
        f"REQUEST={json.dumps(dict(request), ensure_ascii=False, sort_keys=True)}\n"
        f"SCHEMA={json.dumps(schema_example, ensure_ascii=False, sort_keys=True)}"
    )
    client = OpenAI(
        api_key=api_key,
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        timeout=25.0,
        max_retries=0,
    )
    call: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": instructions},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        "max_tokens": _QA_MAX_OUTPUT_TOKENS,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "cyprus_provider_image_qa",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "checks": {
                            "type": "object",
                            "properties": {key: {"type": "boolean"} for key in QA_CHECK_KEYS},
                            "required": list(QA_CHECK_KEYS),
                            "additionalProperties": False,
                        },
                    },
                    "required": ["checks"],
                    "additionalProperties": False,
                },
            },
        },
    }
    if not model.startswith("gemini-3"):
        call["temperature"] = 0
    response = client.chat.completions.create(**call)
    choices = getattr(response, "choices", None)
    choice = choices[0] if isinstance(choices, (list, tuple)) and len(choices) == 1 else None
    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)
    finish_reason = getattr(choice, "finish_reason", None)
    diagnostics = _response_diagnostics(response, content, finish_reason)
    try:
        if choice is None or not isinstance(content, str) or not content.strip():
            raise _QAResponseError("Gemini semantic QA returned no single nonempty response")
        if getattr(message, "refusal", None):
            raise _QAResponseError("Gemini semantic QA refused the request")
        # Preserve the existing strict JSON diagnostics for malformed/truncated documents.
        parsed = _parse_single_json_document(content)
        # Even a complete-looking object is not authoritative when generation was cut off.
        if finish_reason != "stop":
            raise _QAResponseError("Gemini semantic QA response did not finish normally")
        if set(parsed) != {"checks"}:
            raise _QAResponseError("Gemini semantic QA returned unexpected top-level keys")
    except json.JSONDecodeError as exc:
        exc.qa_diagnostics = {**diagnostics, **_json_decode_diagnostics(content, exc)}
        raise
    except _QAResponseError as exc:
        exc.qa_diagnostics = diagnostics
        raise
    return parsed



def _evaluate_default_gemini_with_availability_fallback(
    image_path: Path,
    request: Mapping[str, Any],
    *,
    evaluator: Callable[..., object] | None = None,
) -> ProviderImageQAVerdict:
    """Evaluate with one 3.7→2.5 retry only for temporary model availability failures.

    Availability failures are 502/503/504-style overload responses and the SDK's
    own request timeout. Auth, quota, JSON and schema failures never fall back.
    """
    call_evaluator = evaluator or _gemini_structured_evaluator
    primary_model = _provider_image_qa_primary_model()
    try:
        payload = call_evaluator(image_path, request, model=primary_model)
    except Exception as exc:
        fallback_model = _provider_image_qa_availability_fallback_model(primary_model)
        if not fallback_model or not _is_retryable_model_availability_failure(exc):
            return _unavailable(
                "qa_unavailable",
                model=primary_model,
                error_type=exc.__class__.__name__,
                diagnostics=_exception_diagnostics(exc),
            )
        try:
            fallback_payload = call_evaluator(image_path, request, model=fallback_model)
        except Exception as fallback_exc:
            return _unavailable(
                "qa_unavailable",
                model=fallback_model,
                error_type=fallback_exc.__class__.__name__,
                diagnostics=_exception_diagnostics(fallback_exc),
            )
        return _structured_verdict(fallback_payload, model=fallback_model)
    return _structured_verdict(payload, model=primary_model)


def evaluate_cyprus_provider_image_qa(
    image_path: str | Path,
    *,
    selected_scene: str,
    composition: str,
    visual_context: object,
    structured_evaluator: Callable[[Path, Mapping[str, Any]], object] | None = None,
) -> ProviderImageQAVerdict:
    """Return a strict deterministic verdict; QA failure never accepts an image."""
    path = Path(image_path)
    request = build_provider_image_qa_request(
        selected_scene=selected_scene,
        composition=composition,
        visual_context=visual_context,
    )
    if structured_evaluator is None:
        return _evaluate_default_gemini_with_availability_fallback(path, request)

    try:
        payload = structured_evaluator(path, request)
    except Exception as exc:
        return _unavailable(
            "qa_unavailable",
            model="injected",
            error_type=exc.__class__.__name__,
        )
    return _structured_verdict(payload, model="injected")


__all__ = [
    "ProviderImageQAVerdict",
    "QA_CHECK_KEYS",
    "build_provider_image_qa_request",
    "evaluate_cyprus_provider_image_qa",
]
