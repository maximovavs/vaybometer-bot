"""Fail-closed photo delivery guard for Cyprus daily publication slots."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
import json
from pathlib import Path
from typing import Callable

try:
    from telegram.error import RetryAfter as _RetryAfter
except ImportError:  # Offline lightweight telegram stub.
    _RetryAfter = None
try:
    from telegram.error import BadRequest, Forbidden, InvalidToken
except ImportError:  # Offline lightweight telegram stub.
    _REJECTED = ()
else:
    _REJECTED = (BadRequest, Forbidden, InvalidToken)

DELIVERED = "DELIVERED"
NOT_DELIVERED = "NOT_DELIVERED"
NO_ATTEMPT_RECORD = "NO_ATTEMPT_RECORD"
DELIVERY_UNKNOWN = "DELIVERY_UNKNOWN"


class PhotoDeliveryUnknown(RuntimeError):
    """A photo may have reached Telegram; do not retry or record a receipt."""


def valid_message_id(value: object) -> bool:
    return type(value) is int and value > 0


def pending_path(receipt_path: Path) -> Path:
    return receipt_path.with_suffix(".unknown.json")


def delivery_state(receipt_path: Path, *, delivered: bool) -> str:
    if delivered:
        return DELIVERED
    if pending_path(receipt_path).exists():
        return DELIVERY_UNKNOWN
    # No recorded send/receipt: eligible for normal recovery, not proof that
    # a lost runner or legacy send never reached Telegram.
    return NO_ATTEMPT_RECORD


def _write_pending(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation also prevents a second local sender claiming this slot.
    # No send is allowed until the complete marker has been written and closed.
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)


def arm_pending(receipt_path: Path, target_date: str, post_type: str) -> Path:
    path = pending_path(receipt_path)
    payload = {
        "target_date": target_date,
        "post_type": post_type,
        "chat_type": "production",
        "delivery_state": DELIVERY_UNKNOWN,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    try:
        _write_pending(path, payload)
    except FileExistsError:
        raise PhotoDeliveryUnknown("existing photo delivery reservation") from None
    return path


def clear_pending(path: Path | None) -> None:
    if path is not None:
        path.unlink(missing_ok=True)


def restore_pending(source_dir: Path, destination_dir: Path) -> int:
    """Carry unresolved reservations forward independently of visual history."""
    restored = 0
    for source in sorted(source_dir.glob("*.unknown.json")):
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            day = data.get("target_date")
            mode = data.get("post_type")
            stamp = data.get("created_at_utc")
            if (
                not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
                or mode not in ("morning", "evening")
                or source.name != f"{day}-{mode}.unknown.json"
                or data.get("chat_type") != "production"
                or data.get("delivery_state") != DELIVERY_UNKNOWN
                or not isinstance(stamp, str)
                or datetime.fromisoformat(stamp).tzinfo is None
            ):
                continue
        except (OSError, ValueError, TypeError):
            continue
        destination = destination_dir / source.name
        try:
            _write_pending(destination, {key: data[key] for key in (
                "target_date", "post_type", "chat_type", "delivery_state", "created_at_utc"
            )})
        except FileExistsError:
            continue  # Never replace a local unresolved reservation.
        restored += 1
    return restored


async def send_photo_with_retry(
    bot: object, *, chat_id: int, image_path: Path, caption: str,
    reservation: Path | None = None,
    before_attempt: Callable[[], None] | None = None,
) -> tuple[object, list[dict]]:
    """Only a concrete Telegram 429 is retryable after invoking send_photo."""
    attempts: list[dict] = []
    for index in range(1, 5):
        if before_attempt is not None:
            try:
                before_attempt()
            except Exception:
                # No request in this attempt; every preceding attempt was a definite 429.
                clear_pending(reservation)
                raise
        try:
            photo = image_path.open("rb")
        except OSError:
            # Opening failed before the network invocation.
            clear_pending(reservation)
            print(f"CY_PHOTO_DELIVERY_STATE: {NOT_DELIVERED} reason=local_open_failure")
            raise
        try:
            with photo:
                message = await bot.send_photo(chat_id=chat_id, photo=photo, caption=caption)
        except Exception as exc:
            if _RetryAfter is not None and isinstance(exc, _RetryAfter):
                print(f"CY_PHOTO_DELIVERY_STATE: {NOT_DELIVERED} reason=retry_after")
                if index >= 4:
                    clear_pending(reservation)
                    raise
                delay = exc.retry_after
                delay = delay.total_seconds() if hasattr(delay, "total_seconds") else float(delay)
                attempts.append({"attempt": index, "result": "retry", "error_type": "RetryAfter",
                                 "sleep_seconds": delay})
                await asyncio.sleep(delay)
                continue
            if isinstance(exc, _REJECTED):
                # Explicit API rejection: no immediate retry; normal recovery is allowed.
                clear_pending(reservation)
                print(f"CY_PHOTO_DELIVERY_STATE: {NOT_DELIVERED} reason=api_rejection")
                raise
            # Timeouts, connection/read/write errors, 5xx, unrecognised exceptions
            # and failures after invoking send_photo cannot prove non-delivery.
            raise PhotoDeliveryUnknown(f"photo send outcome unknown: {type(exc).__name__}") from None
        if not valid_message_id(getattr(message, "message_id", None)):
            raise PhotoDeliveryUnknown("photo send returned no valid message_id")
        attempts.append({"attempt": index, "result": "sent"})
        return message, attempts
    raise RuntimeError("unreachable Telegram send retry state")
