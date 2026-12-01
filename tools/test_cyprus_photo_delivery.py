#!/usr/bin/env python3
"""Offline regressions for the daily photo ambiguity guard (no real Bot calls)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cyprus_photo_delivery as guard
import httpx

try:
    from telegram.error import BadRequest, Forbidden, InvalidToken, NetworkError, RetryAfter, TimedOut
except ImportError:
    # Lightweight local harness only; canonical CI installs PTB 20.x.
    class NetworkError(Exception): pass
    class TimedOut(NetworkError): pass
    class BadRequest(NetworkError): pass
    class Forbidden(Exception): pass
    class InvalidToken(Exception): pass
    class RetryAfter(Exception):
        def __init__(self, seconds): self.retry_after = seconds
    guard._RetryAfter = RetryAfter
    guard._REJECTED = (BadRequest, Forbidden, InvalidToken)
    print("PTB unavailable: concrete local test doubles (not PTB integration)")
else:
    import telegram
    print(f"Real PTB exceptions: {telegram.__version__}")


class Bot:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.calls = 0
        self.remote_messages = 0

    async def send_photo(self, **kwargs):
        self.calls += 1
        assert kwargs["photo"].read() == b"fixture photo"
        result = next(self.outcomes)
        if isinstance(result, BaseException):
            if isinstance(result, (TimedOut, NetworkError)) and not isinstance(result, BadRequest):
                self.remote_messages += 1  # Model accepted remotely, no local acknowledgement.
            raise result
        self.remote_messages += 1
        return result


def fail_network(*_args, **_kwargs):
    raise AssertionError("OFFLINE_NETWORK_FORBIDDEN")


def check(outcomes, *, error=None, calls=1, pending=True, sleep_count=0):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        receipt = base / "2026-11-20-evening.json"
        image = base / "photo.png"
        image.write_bytes(b"fixture photo")
        assert guard.delivery_state(receipt, delivered=False) == guard.NO_ATTEMPT_RECORD
        reservation = guard.arm_pending(receipt, "2026-11-20", "evening")
        assert guard.delivery_state(receipt, delivered=False) == guard.DELIVERY_UNKNOWN
        bot = Bot(outcomes)
        sleeps = []
        async def fake_sleep(seconds): sleeps.append(seconds)
        with patch.object(guard.asyncio, "sleep", fake_sleep):
            try:
                message, attempts = asyncio.run(guard.send_photo_with_retry(
                    bot, chat_id=777, image_path=image, caption="fixture", reservation=reservation))
            except Exception as exc:
                assert error is not None and isinstance(exc, error), repr(exc)
            else:
                assert error is None and guard.valid_message_id(message.message_id)
                assert attempts[-1]["result"] == "sent"
                assert guard.delivery_state(receipt, delivered=True) == guard.DELIVERED
        assert bot.calls == calls, bot.calls
        assert len(sleeps) == sleep_count, sleeps
        assert reservation.exists() is pending
        assert not receipt.exists(), "reservation must not fabricate a receipt"
        if pending:
            try:
                guard.arm_pending(receipt, "2026-11-20", "evening")
            except guard.PhotoDeliveryUnknown:
                pass
            else:
                raise AssertionError("ambiguous slot was reserved twice")
            # Recovery on a fresh runner, even without a visual history file.
            restored_dir = base / "runner2"
            assert guard.restore_pending(base, restored_dir) == 1
            restored = restored_dir / receipt.name
            assert guard.delivery_state(restored, delivered=False) == guard.DELIVERY_UNKNOWN
            assert guard.delivery_state(restored, delivered=True) == guard.DELIVERED
            assert guard.delivery_state(restored_dir / "2026-11-21-evening.json", delivered=False) == guard.NO_ATTEMPT_RECORD
            assert guard.delivery_state(restored_dir / "2026-11-20-morning.json", delivered=False) == guard.NO_ATTEMPT_RECORD
            assert guard.restore_pending(base, restored_dir) == 0
        return bot.remote_messages


def main():
    timeout = NetworkError("mock read timeout")
    timeout.__cause__ = httpx.ReadTimeout("mock")
    cases = [
        ("accepted remotely then ReadTimeout", [timeout], dict(error=guard.PhotoDeliveryUnknown)),
        ("PTB TimedOut", [TimedOut()], dict(error=guard.PhotoDeliveryUnknown)),
        ("raw ReadTimeout", [httpx.ReadTimeout("mock")], dict(error=guard.PhotoDeliveryUnknown)),
        ("generic connection error", [ConnectionError("mock")], dict(error=guard.PhotoDeliveryUnknown)),
        ("unrecognised error", [RuntimeError("mock")], dict(error=guard.PhotoDeliveryUnknown)),
        ("missing receipt", [SimpleNamespace()], dict(error=guard.PhotoDeliveryUnknown)),
        ("bool receipt", [SimpleNamespace(message_id=True)], dict(error=guard.PhotoDeliveryUnknown)),
        ("zero receipt", [SimpleNamespace(message_id=0)], dict(error=guard.PhotoDeliveryUnknown)),
        ("positive receipt", [SimpleNamespace(message_id=2063)], dict()),
        ("429 then success", [RetryAfter(2), SimpleNamespace(message_id=2063)], dict(calls=2, sleep_count=1)),
        ("429 then ambiguity", [RetryAfter(2), timeout], dict(error=guard.PhotoDeliveryUnknown, calls=2, sleep_count=1)),
        ("429 exhausted", [RetryAfter(2)] * 4, dict(error=RetryAfter, calls=4, sleep_count=3, pending=False)),
        ("BadRequest rejection", [BadRequest("mock")], dict(error=BadRequest, pending=False)),
        ("Forbidden rejection", [Forbidden("mock")], dict(error=Forbidden, pending=False)),
        ("InvalidToken rejection", [InvalidToken("mock")], dict(error=InvalidToken, pending=False)),
    ]
    with patch.object(socket.socket, "connect", fail_network), patch.object(socket.socket, "connect_ex", fail_network), patch.object(socket, "getaddrinfo", fail_network):
        for label, outcomes, kwargs in cases:
            remote_count = check(outcomes, **kwargs)
            if label == "accepted remotely then ReadTimeout":
                assert remote_count == 1
            print("PASS", label)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            receipt = base / "2026-11-20-evening.json"
            reservation = guard.arm_pending(receipt, "2026-11-20", "evening")
            bot = Bot([])
            try:
                asyncio.run(guard.send_photo_with_retry(bot, chat_id=777, image_path=base / "missing", caption="fixture", reservation=reservation))
            except FileNotFoundError:
                pass
            else:
                raise AssertionError("missing file accepted")
            assert not reservation.exists() and bot.calls == 0
            guard.arm_pending(receipt, "2026-11-20", "evening")
            # A valid authoritative receipt takes precedence over an old reservation.
            assert guard.delivery_state(receipt, delivered=True) == guard.DELIVERED
            guard.clear_pending(reservation)
            assert not reservation.exists()
            # Malformed/foreign slot marker cannot be restored as evidence.
            reservation.write_text(json.dumps({"delivery_state": guard.DELIVERY_UNKNOWN, "target_date": "2026-11-21"}))
            assert guard.restore_pending(base, base / "restore") == 0
            # A complete marker for another slot must not be restored under this slot's name.
            reservation.write_text(json.dumps({
                "target_date": "2026-11-21", "post_type": "evening", "chat_type": "production",
                "delivery_state": guard.DELIVERY_UNKNOWN, "created_at_utc": "2026-11-20T18:00:00+00:00",
            }))
            assert guard.restore_pending(base, base / "restore") == 0
            print("PASS pre-send failure, receipt precedence and malformed marker")
    print(f"OK: {len(cases) + 1} photo delivery checks")


if __name__ == "__main__":
    main()
