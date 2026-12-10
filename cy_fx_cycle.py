"""Shared Cyprus scheduled FX/quiz slot. The cron is not an occurrence ID.

A delay landing in a later open local-day window cannot be distinguished from
that day's run (including variable-length DST days). Never re-anchor a run.
"""
from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo

from cy_cycle_date import latest_daily_occurrence, local_slot

TZ = ZoneInfo("Asia/Nicosia")
SCHEDULE = "10 10 * * *"
ANCHOR = "CY_FX_SLOT_DATE"


class FxCycleError(ValueError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"CY_FX_BLOCKED: {reason}")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local_now(now: datetime | None = None) -> datetime:
    clock = utc_now() if now is None else now
    if clock.tzinfo is None or clock.utcoffset() is None:
        raise FxCycleError("naive_clock")
    return clock.astimezone(TZ)


def _check_trigger(env: Mapping[str, str]) -> None:
    if env.get("GITHUB_EVENT_NAME") != "schedule" or env.get("GITHUB_EVENT_SCHEDULE") != SCHEDULE:
        raise FxCycleError("unexpected_schedule")
    if env.get("GITHUB_RUN_ATTEMPT") != "1":
        raise FxCycleError("scheduled_rerun_or_attempt_unknown")
    if env.get("WORK_DATE"):
        raise FxCycleError("scheduled_date_override")


@dataclass(frozen=True)
class FxCycle:
    slot_date: date

    def require_open(self, now: datetime | None = None) -> datetime:
        local = local_now(now)
        slot = local_slot(self.slot_date, 10, 10, TZ)
        if slot is None:
            raise FxCycleError("unresolvable_local_slot")
        if local < slot:
            raise FxCycleError("before_slot")
        if local.date() != self.slot_date:
            raise FxCycleError("slot_expired")
        return local

    def require_target(self, target: date) -> None:
        if target != self.slot_date:
            raise FxCycleError("target_date_mismatch")


def resolve_fx_cycle(env: Mapping[str, str], now: datetime | None = None) -> FxCycle:
    _check_trigger(env)
    if env.get(ANCHOR):
        raise FxCycleError("anchor_already_set")
    local = local_now(now)
    slot = latest_daily_occurrence(local, 10, 10, TZ)
    if slot is None:
        raise FxCycleError("unresolvable_local_slot")
    cycle = FxCycle(slot.date())
    cycle.require_open(local)
    return cycle


def active_fx_cycle(env: Mapping[str, str] | None = None, *, now: datetime | None = None) -> FxCycle | None:
    source = os.environ if env is None else env
    if source.get("GITHUB_EVENT_NAME") != "schedule":
        return None
    _check_trigger(source)
    raw = source.get(ANCHOR, "")
    try:
        day = date.fromisoformat(raw)
        if day.isoformat() != raw:
            raise ValueError("noncanonical date")
    except ValueError as exc:
        raise FxCycleError("anchor_missing_or_invalid") from exc
    cycle = FxCycle(day)
    cycle.require_open(now)
    return cycle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github-env", required=True)
    args = parser.parse_args(argv)
    try:
        cycle = resolve_fx_cycle(os.environ)
    except FxCycleError as exc:
        print(str(exc))
        return 3
    with Path(args.github_env).open("a", encoding="utf-8") as handle:
        handle.write(f"{ANCHOR}={cycle.slot_date.isoformat()}\n")
    print(f"CY_FX_CYCLE_VALID: slot={cycle.slot_date}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
