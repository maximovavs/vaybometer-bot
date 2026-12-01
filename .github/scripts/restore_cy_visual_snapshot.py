#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Merge Cyprus visual history and delivery receipts from the newest valid snapshot."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import zipfile

# This script is also executed directly from .github/scripts before dependencies.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from cyprus_photo_delivery import restore_pending


SNAPSHOT_PREFIX = "cyprus-visual-history-prod-snapshot"
HISTORY_NAME = "cyprus_visual_history_prod.json"
TEST_HISTORY_NAME = "cyprus_visual_history_test.json"
PROVIDER_HEALTH_BACKENDS = ("pollinations", "stable_horde", "custom")
PROVIDER_HEALTH_COUNTERS = ("duplicate_count", "invalid_response_count", "consecutive_failures")


def _parse_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _parse_time(value: object) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _history_source_path(source_root: Path, filename: str) -> Path:
    root_path = source_root / filename
    if root_path.exists():
        return root_path
    return source_root / ".cache" / filename


def _valid_history_entry(entry: Any) -> bool:
    return (
        isinstance(entry, dict)
        and _parse_date(entry.get("date")) is not None
        and str(entry.get("post_type") or "").strip() in {"morning", "evening"}
        and bool(str(entry.get("sha256") or "").strip())
    )


def _load_valid_history(path: Path) -> list[dict[str, Any]]:
    try:
        data = _load_json(path)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [entry for entry in data if _valid_history_entry(entry)]


def _latest_entry_date(entries: list[dict[str, Any]]) -> date | None:
    dates = [_parse_date(entry.get("date")) for entry in entries]
    known = [value for value in dates if value is not None]
    return max(known) if known else None


def _history_sort_key(indexed: tuple[int, dict[str, Any]]) -> tuple[str, int, str, str, int]:
    index, entry = indexed
    post_order = {"morning": 0, "evening": 1}.get(str(entry.get("post_type") or ""), 9)
    sent_at = str(entry.get("sent_at_utc") or entry.get("created_at") or "")
    return (str(entry.get("date") or ""), post_order, sent_at, str(entry.get("sha256") or ""), index)


def _merge_history(local_entries: list[dict[str, Any]], snapshot_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    today = datetime.now(timezone.utc).date()
    cutoff = today - timedelta(days=45)
    merged_by_key: dict[tuple[str, str, str], tuple[int, dict[str, Any]]] = {}

    for source_offset, entry in enumerate(local_entries):
        entry_date = _parse_date(entry.get("date"))
        if entry_date is not None and not (cutoff <= entry_date <= today + timedelta(days=7)):
            continue
        key = (str(entry.get("date") or ""), str(entry.get("post_type") or ""), str(entry.get("sha256") or ""))
        merged_by_key[key] = (source_offset, dict(entry))

    base = len(local_entries) + 1000
    for source_offset, entry in enumerate(snapshot_entries):
        entry_date = _parse_date(entry.get("date"))
        if entry_date is not None and not (cutoff <= entry_date <= today + timedelta(days=7)):
            continue
        key = (str(entry.get("date") or ""), str(entry.get("post_type") or ""), str(entry.get("sha256") or ""))
        if key in merged_by_key:
            continue
        merged_by_key[key] = (base + source_offset, dict(entry))

    ordered = sorted(merged_by_key.values(), key=_history_sort_key)
    return [entry for _index, entry in ordered]


def _positive_int_list(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, int) and item > 0]


def _valid_text_receipt(data: Any, *, target_date: str | None = None, post_type: str | None = None) -> bool:
    if not isinstance(data, dict):
        return False
    if target_date and data.get("target_date") != target_date:
        return False
    if post_type and data.get("post_type") != post_type:
        return False
    if data.get("chat_type") != "production":
        return False
    chunk_count = data.get("text_chunk_count")
    if not isinstance(chunk_count, int) or chunk_count < 1:
        return False
    if len(_positive_int_list(data.get("telegram_message_ids"))) < chunk_count:
        return False
    return isinstance(data.get("sent_at_utc"), str) and bool(str(data.get("sent_at_utc")).strip())


def _valid_image_receipt(data: Any, *, target_date: str | None = None, post_type: str | None = None) -> bool:
    if not isinstance(data, dict):
        return False
    if target_date and data.get("target_date") != target_date:
        return False
    if post_type and data.get("post_type") != post_type:
        return False
    if data.get("chat_type") != "production":
        return False
    if type(data.get("telegram_message_id")) is not int or data.get("telegram_message_id") <= 0:
        return False
    if not str(data.get("sha256") or "").strip():
        return False
    if not str(data.get("selected_scene") or "").strip():
        return False
    return isinstance(data.get("sent_at_utc"), str) and bool(str(data.get("sent_at_utc")).strip())


def _valid_quiz_receipt(data: Any) -> bool:
    if not isinstance(data, dict) or data.get("chat_type") != "production":
        return False
    slot = str(data.get("quiz_slot") or "")
    if slot not in {"evening_general", "fx_economy"}:
        return False
    if data.get("state") not in {"reserved", "sent"}:
        return False
    if not str(data.get("quiz_date") or "").strip():
        return False
    if slot == "evening_general" and not str(data.get("weather_target_date") or "").strip():
        return False
    if slot == "fx_economy" and not str(data.get("publication_date") or "").strip():
        return False
    if not str(data.get("question_id") or "").strip() or not str(data.get("bank_version") or "").strip():
        return False
    if not str(data.get("reserved_at_utc") or "").strip():
        return False
    if data.get("state") == "sent":
        if not isinstance(data.get("telegram_message_id"), int) or data.get("telegram_message_id") <= 0:
            return False
        if not str(data.get("poll_id") or "").strip() or not str(data.get("sent_at_utc") or "").strip():
            return False
    return True

def _valid_provider_health(
    data: Any,
    *,
    target_date: str | None = None,
    post_type: str | None = None,
    namespace: str | None = None,
) -> bool:
    if not isinstance(data, dict):
        return False
    if target_date and data.get("target_date") != target_date:
        return False
    if post_type and data.get("post_type") != post_type:
        return False
    if namespace and data.get("namespace") != namespace:
        return False
    if data.get("namespace") not in {"prod", "test"}:
        return False
    providers = data.get("providers")
    if not isinstance(providers, dict):
        return False
    return all(isinstance(providers.get(name), dict) for name in PROVIDER_HEALTH_BACKENDS)


def _receipt_is_newer_or_equal(local_data: dict[str, Any], snapshot_data: dict[str, Any]) -> bool:
    local_time = _parse_time(local_data.get("sent_at_utc"))
    snapshot_time = _parse_time(snapshot_data.get("sent_at_utc"))
    if local_time and snapshot_time:
        return local_time >= snapshot_time
    return True


def _provider_health_time(data: dict[str, Any]) -> datetime | None:
    updated_at = _parse_time(data.get("updated_at_utc"))
    if updated_at is not None:
        return updated_at
    providers = data.get("providers")
    if not isinstance(providers, dict):
        return None
    attempts = [
        parsed
        for name in PROVIDER_HEALTH_BACKENDS
        if isinstance(providers.get(name), dict)
        for parsed in [_parse_time(providers[name].get("last_attempt_utc"))]
        if parsed is not None
    ]
    return max(attempts) if attempts else None


def _provider_health_is_newer_or_equal(
    local_data: dict[str, Any],
    snapshot_data: dict[str, Any],
) -> bool:
    local_time = _provider_health_time(local_data)
    if local_time is None:
        return False
    snapshot_time = _provider_health_time(snapshot_data)
    return snapshot_time is None or local_time >= snapshot_time


def _provider_counter(record: dict[str, Any], field: str) -> int:
    value = record.get(field)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _later_time_value(first: object, second: object) -> str:
    candidates = [
        (parsed, str(raw).strip())
        for raw in (first, second)
        for parsed in [_parse_time(raw)]
        if parsed is not None
    ]
    return max(candidates, key=lambda item: item[0])[1] if candidates else ""


def _merge_provider_record(
    local_record: dict[str, Any],
    snapshot_record: dict[str, Any],
) -> dict[str, Any]:
    local_attempt = _parse_time(local_record.get("last_attempt_utc"))
    snapshot_attempt = _parse_time(snapshot_record.get("last_attempt_utc"))
    if local_attempt is not None and (snapshot_attempt is None or local_attempt >= snapshot_attempt):
        newer = local_record
    else:
        newer = snapshot_record

    merged = dict(newer)
    for field in PROVIDER_HEALTH_COUNTERS:
        merged[field] = max(_provider_counter(local_record, field), _provider_counter(snapshot_record, field))
    merged["excluded_until_utc"] = _later_time_value(
        local_record.get("excluded_until_utc"),
        snapshot_record.get("excluded_until_utc"),
    )
    return merged


def _merge_provider_health(
    local_data: dict[str, Any],
    snapshot_data: dict[str, Any],
    *,
    local_is_newer_or_equal: bool,
) -> dict[str, Any]:
    preferred = local_data if local_is_newer_or_equal else snapshot_data
    merged = dict(preferred)
    local_providers = local_data["providers"]
    snapshot_providers = snapshot_data["providers"]
    merged["providers"] = {
        name: _merge_provider_record(local_providers[name], snapshot_providers[name])
        for name in PROVIDER_HEALTH_BACKENDS
    }
    merged["updated_at_utc"] = _later_time_value(
        local_data.get("updated_at_utc"),
        snapshot_data.get("updated_at_utc"),
    )
    if not merged["updated_at_utc"]:
        merged["updated_at_utc"] = _later_time_value(
            max(
                (record.get("last_attempt_utc") for record in local_providers.values()),
                key=lambda value: _parse_time(value) or datetime.min.replace(tzinfo=timezone.utc),
                default="",
            ),
            max(
                (record.get("last_attempt_utc") for record in snapshot_providers.values()),
                key=lambda value: _parse_time(value) or datetime.min.replace(tzinfo=timezone.utc),
                default="",
            ),
        )
    return merged


def _receipt_source_dir(source_root: Path, name: str) -> Path:
    direct = source_root / name
    if direct.exists():
        return direct
    return source_root / ".cache" / name


def _restore_receipts(
    source_root: Path,
    destination_cache: Path,
    *,
    dir_name: str,
    validator,
    target_date: str | None,
    post_type: str | None,
) -> tuple[int, str]:
    source_dir = _receipt_source_dir(source_root, dir_name)
    if not source_dir.is_dir():
        return 0, "missing"

    if target_date and post_type:
        candidates = [source_dir / f"{target_date}-{post_type}.json"]
    else:
        candidates = sorted(source_dir.glob("*.json"))

    restored = 0
    status = "missing"
    destination_dir = destination_cache / dir_name
    for source in candidates:
        if not source.is_file() or (dir_name == "cy_image_delivery" and source.name.endswith(".unknown.json")):
            continue
        try:
            snapshot_data = _load_json(source)
        except Exception:
            status = "invalid"
            continue
        if not validator(snapshot_data, target_date=target_date, post_type=post_type):
            status = "invalid"
            continue
        destination = destination_dir / source.name
        local_data = None
        try:
            local_data = _load_json(destination)
        except Exception:
            local_data = None
        if validator(local_data, target_date=target_date, post_type=post_type) and _receipt_is_newer_or_equal(local_data, snapshot_data):
            status = "already_newer"
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        restored += 1
        status = "restored"
    if not (target_date and post_type) and restored:
        status = "bulk_restored"
    return restored, status


def _restore_quiz_receipts(source_root: Path, destination_cache: Path) -> tuple[int, str]:
    source_dir = _receipt_source_dir(source_root, "cy_quiz_delivery")
    if not source_dir.is_dir():
        return 0, "missing"
    restored = 0
    status = "missing"
    destination_dir = destination_cache / "cy_quiz_delivery"
    for source in sorted(source_dir.rglob("*.json")):
        if not source.is_file():
            continue
        relative = source.relative_to(source_dir)
        if len(relative.parts) != 2 or relative.parts[0] not in {"evening_general", "fx_economy"}:
            status = "invalid"
            continue
        try:
            snapshot_data = _load_json(source)
        except Exception:
            status = "invalid"
            continue
        if not _valid_quiz_receipt(snapshot_data) or snapshot_data.get("quiz_slot") != relative.parts[0]:
            status = "invalid"
            continue
        destination = destination_dir / relative
        if destination.exists():
            status = "already_present"
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        restored += 1
        status = "restored"
    if restored:
        status = "bulk_restored"
    return restored, status

def _local_receipt_valid(
    destination_cache: Path,
    *,
    dir_name: str,
    validator,
    target_date: str | None,
    post_type: str | None,
) -> bool:
    if not (target_date and post_type):
        return True
    path = destination_cache / dir_name / f"{target_date}-{post_type}.json"
    try:
        data = _load_json(path)
    except Exception:
        return False
    return validator(data, target_date=target_date, post_type=post_type)


def _restore_provider_health(
    source_root: Path,
    destination_cache: Path,
    *,
    target_date: str | None,
    post_type: str | None,
) -> tuple[int, str]:
    source_dir = _receipt_source_dir(source_root, "cy_image_provider_health")
    if not source_dir.is_dir():
        return 0, "missing"
    restored = 0
    status = "missing"
    for namespace in ("prod", "test"):
        namespace_dir = source_dir / namespace
        if target_date and post_type:
            candidates = [namespace_dir / f"{target_date}-{post_type}.json"]
        else:
            candidates = sorted(namespace_dir.glob("*.json")) if namespace_dir.is_dir() else []
        for source in candidates:
            if not source.is_file():
                continue
            try:
                snapshot_data = _load_json(source)
            except Exception:
                status = "invalid"
                continue
            if not _valid_provider_health(
                snapshot_data,
                target_date=target_date,
                post_type=post_type,
                namespace=namespace,
            ):
                status = "invalid"
                continue
            destination = destination_cache / "cy_image_provider_health" / namespace / source.name
            try:
                local_data = _load_json(destination)
            except Exception:
                local_data = None
            if _valid_provider_health(
                local_data,
                target_date=target_date,
                post_type=post_type,
                namespace=namespace,
            ):
                local_is_newer = _provider_health_is_newer_or_equal(local_data, snapshot_data)
                merged_data = _merge_provider_health(
                    local_data,
                    snapshot_data,
                    local_is_newer_or_equal=local_is_newer,
                )
                if merged_data == local_data:
                    status = "already_newer" if local_is_newer else "already_merged"
                    continue
                _write_json_atomic(destination, merged_data)
                status = "merged"
            else:
                _write_json_atomic(destination, snapshot_data)
                status = "restored"
            restored += 1
    if not (target_date and post_type) and restored:
        status = "bulk_restored"
    return restored, status


def _gh_json(args: list[str]) -> dict[str, Any]:
    raw = subprocess.check_output(["gh", "api", *args], text=True)
    return json.loads(raw)


def _download_artifact(repo: str, artifact_id: int, target: Path) -> None:
    with target.open("wb") as fh:
        subprocess.check_call(
            ["gh", "api", f"repos/{repo}/actions/artifacts/{artifact_id}/zip"],
            stdout=fh,
        )


def _artifact_candidates() -> list[dict[str, Any]]:
    repo = os.getenv("GITHUB_REPOSITORY", "")
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token or not repo:
        print("No GitHub token/repository available for Cyprus visual snapshot restore.", file=sys.stderr)
        return []
    artifacts = _gh_json([f"repos/{repo}/actions/artifacts?per_page=100"]).get("artifacts", [])
    candidates = [
        item for item in artifacts
        if isinstance(item, dict)
        and not item.get("expired")
        and str(item.get("name") or "").startswith(SNAPSHOT_PREFIX)
    ]
    candidates.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return candidates


def main() -> int:
    history_path = Path(os.getenv("CYPRUS_VISUAL_HISTORY_PROD_PATH", ".cache/cyprus_visual_history_prod.json"))
    destination_cache = Path.cwd() / ".cache"
    target_date = (os.getenv("CY_RECOVERY_TARGET_DATE") or "").strip() or None
    post_type = (os.getenv("CY_RECOVERY_POST_TYPE") or "").strip() or None
    if post_type and post_type not in {"morning", "evening"}:
        print(f"Unsupported CY_RECOVERY_POST_TYPE={post_type}; ignoring targeted receipt restore.", file=sys.stderr)
        post_type = None

    local_entries = _load_valid_history(history_path)
    local_latest = _latest_entry_date(local_entries)
    if local_entries:
        print(f"Cyprus local visual history count={len(local_entries)} latest={local_latest}.")
    else:
        print("Cyprus visual history prod missing, empty, or malformed; trying snapshot artifact.", file=sys.stderr)

    repo = os.getenv("GITHUB_REPOSITORY", "")
    candidates = _artifact_candidates()
    if not candidates:
        return 0

    with tempfile.TemporaryDirectory(prefix="cy_visual_snapshot_") as tmp_name:
        tmp = Path(tmp_name)
        for artifact in candidates:
            artifact_id = int(artifact["id"])
            zip_path = tmp / f"{artifact_id}.zip"
            extract_dir = tmp / str(artifact_id)
            try:
                _download_artifact(repo, artifact_id, zip_path)
                extract_dir.mkdir()
                with zipfile.ZipFile(zip_path) as archive:
                    archive.extractall(extract_dir)

                # A failed/ambiguous send may not have recorded any visual history.
                # Restore its independent reservation before validating the history.
                pending_restored = restore_pending(
                    _receipt_source_dir(extract_dir, "cy_image_delivery"),
                    destination_cache / "cy_image_delivery",
                )
                if pending_restored:
                    print(f"Cyprus photo delivery reservations restored: {pending_restored}")
                snapshot_history_path = _history_source_path(extract_dir, HISTORY_NAME)
                snapshot_entries = _load_valid_history(snapshot_history_path)
                if not snapshot_entries:
                    print(f"Skipping invalid Cyprus visual snapshot artifact id={artifact_id}.", file=sys.stderr)
                    continue

                snapshot_latest = _latest_entry_date(snapshot_entries)
                merged = _merge_history(local_entries, snapshot_entries)
                if merged != local_entries:
                    _write_json_atomic(history_path, merged)
                test_history_path = _history_source_path(extract_dir, TEST_HISTORY_NAME)
                test_entries = _load_valid_history(test_history_path)
                if test_entries:
                    test_destination = destination_cache / TEST_HISTORY_NAME
                    local_test_entries = _load_valid_history(test_destination)
                    merged_test = _merge_history(local_test_entries, test_entries)
                    if merged_test != local_test_entries:
                        _write_json_atomic(test_destination, merged_test)

                text_restored, text_status = _restore_receipts(
                    extract_dir,
                    destination_cache,
                    dir_name="cy_text_delivery",
                    validator=_valid_text_receipt,
                    target_date=target_date,
                    post_type=post_type,
                )
                image_restored, image_status = _restore_receipts(
                    extract_dir,
                    destination_cache,
                    dir_name="cy_image_delivery",
                    validator=_valid_image_receipt,
                    target_date=target_date,
                    post_type=post_type,
                )
                health_restored, health_status = _restore_provider_health(
                    extract_dir,
                    destination_cache,
                    target_date=target_date,
                    post_type=post_type,
                )
                quiz_restored, quiz_status = _restore_quiz_receipts(
                    extract_dir,
                    destination_cache,
                )
                text_ok = _local_receipt_valid(
                    destination_cache,
                    dir_name="cy_text_delivery",
                    validator=_valid_text_receipt,
                    target_date=target_date,
                    post_type=post_type,
                )
                image_ok = _local_receipt_valid(
                    destination_cache,
                    dir_name="cy_image_delivery",
                    validator=_valid_image_receipt,
                    target_date=target_date,
                    post_type=post_type,
                )
                print(
                    "Cyprus visual snapshot checked: "
                    f"artifact_id={artifact_id}; local_count={len(local_entries)}; "
                    f"snapshot_count={len(snapshot_entries)}; merged_count={len(merged)}; "
                    f"local_latest={local_latest}; snapshot_latest={snapshot_latest}; "
                    f"text_receipt={text_status}; image_receipt={image_status}; "
                    f"text_receipts_restored={text_restored}; image_receipts_restored={image_restored}; "
                    f"provider_health={health_status}; provider_health_restored={health_restored}; "
                    f"quiz_receipt={quiz_status}; quiz_receipts_restored={quiz_restored}; "
                    f"final_text_receipt={text_ok}; final_image_receipt={image_ok}."
                )
                local_entries = merged
                local_latest = _latest_entry_date(local_entries)
                if target_date and post_type and not (text_ok and image_ok):
                    print(
                        f"Cyprus targeted receipt restore incomplete after artifact_id={artifact_id}; "
                        "checking older snapshot artifacts."
                    )
                    continue
                return 0
            except Exception as exc:
                print(
                    f"Skipping Cyprus visual snapshot artifact id={artifact_id}: {exc.__class__.__name__}: {exc}",
                    file=sys.stderr,
                )
    print("No valid Cyprus visual history snapshot artifact found.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
