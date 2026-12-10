"""Quest-only Pollinations transport. No alternate host, payment, or retry path."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import re
import threading
from urllib.parse import quote, urlencode
import uuid

import requests

ORIGIN = "https://gen.pollinations.ai"
BASE_URL = ORIGIN + "/image/"
MODEL = "tongyi-mai/z-image-turbo"
PRICE = Decimal("0.004")  # reviewed flat rate; a price change requires review
CATALOG = ORIGIN + "/v1/models?source=official&category=image&limit=100"
MAX_URL = 3500
MAX_METADATA = 2 * 1024 * 1024
MAX_IMAGE = 15 * 1024 * 1024


class Refusal(Exception):
    """Fixed safe classification; never store the provider body or exception."""
    def __init__(self, category, status=None):
        super().__init__(category)
        self.status = status


def image_url(prompt, size, nonce):
    width, height = size
    if (type(width) is not int or type(height) is not int
            or min(width, height) < 256 or width * height > 2359296):
        raise Refusal("invalid_dimensions")
    if not isinstance(prompt, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise Refusal("invalid_prompt")
    path = quote(f"{prompt} :: {nonce}", safe="")
    return BASE_URL + path + "?" + urlencode({"model": MODEL, "width": width, "height": height})


def _get(url, headers, timeout, limit):
    # Session is local, with no inherited proxy/netrc and no redirect/retry.
    with requests.Session() as session:
        session.trust_env = False
        with session.get(url, headers=headers, timeout=timeout,
                         allow_redirects=False, stream=True) as response:
            status = response.status_code
            if status != 200:
                return status, "", b""
            mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            data = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                if len(data) + len(chunk) > limit:
                    raise Refusal("response_too_large")
                data.extend(chunk)
            return status, mime, bytes(data)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Refusal("invalid_metadata")
        result[key] = value
    return result


def _amount(value, *, string=False):
    if string:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
            raise Refusal("invalid_metadata")
    elif type(value) not in (int, float, Decimal):
        raise Refusal("invalid_metadata")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise Refusal("invalid_metadata") from None
    if not number.is_finite():
        raise Refusal("invalid_metadata")
    return number


def _status(status):
    return {401: "authentication_rejected", 402: "financial_gate_rejected",
            403: "permission_rejected", 429: "rate_limited"}.get(
                status, "server_error" if status >= 500 else "submission_rejected")


class QuestClient:
    """One serialized transport per process. Any failure latches closed.

    This is not a distributed circuit breaker: new scheduled processes must
    independently requalify their key, model and spendable balance.
    """
    def __init__(self):
        self._blocked = False
        self._awaiting_validation = False
        self._lock = threading.Lock()

    def _json(self, url, headers, timeout):
        status, mime, body = _get(url, {**headers, "Accept": "application/json"}, timeout, MAX_METADATA)
        if status != 200:
            raise Refusal(_status(status), status)
        if mime != "application/json" or len(body) > MAX_METADATA:
            raise Refusal("invalid_metadata")
        try:
            value = json.loads(body, object_pairs_hook=_unique, parse_float=Decimal,
                               parse_constant=lambda _: (_ for _ in ()).throw(Refusal("invalid_metadata")))
        except (ValueError, UnicodeError, RecursionError):
            raise Refusal("invalid_metadata") from None
        if not isinstance(value, dict):
            raise Refusal("invalid_metadata")
        return value

    def _preflight(self, headers, timeout):
        key = self._json(ORIGIN + "/account/key", headers, timeout)
        if (key.get("valid") is not True or key.get("type") != "secret"
                or key.get("questPollenOnly") is not True or key.get("byopApp") is not None):
            raise Refusal("quest_key_not_qualified")
        perms = key.get("permissions")
        if not isinstance(perms, dict) or not isinstance(perms.get("account"), list) or "usage" not in perms["account"]:
            raise Refusal("account_usage_required")
        models = perms.get("models", False)
        if models is not None and (not isinstance(models, list) or not all(isinstance(x, str) for x in models)
                                   or not ({"image", MODEL} & set(models))):
            raise Refusal("model_permission_rejected")
        if "pollenBudget" not in key:
            raise Refusal("invalid_metadata")
        budget = key["pollenBudget"]
        if budget is not None and _amount(budget) < PRICE:
            raise Refusal("key_budget_insufficient")
        catalog = self._json(CATALOG, headers, timeout)
        rows = catalog.get("data")
        if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
            raise Refusal("invalid_metadata")
        matches = [x for x in rows if x.get("id") == MODEL]
        if len(matches) != 1:
            raise Refusal("model_not_qualified")
        row = matches[0]
        if (row.get("category") != "image" or row.get("paid_only") is not False
                or row.get("community", False) is not False
                or not isinstance(row.get("supported_endpoints"), list)
                or "/image/{prompt}" not in row["supported_endpoints"]
                or row.get("pricing_adjustments") or row.get("pricing_variants") or row.get("pricing_units")):
            raise Refusal("model_not_qualified")
        pricing = row.get("pricing")
        if (not isinstance(pricing, dict) or set(pricing) != {"currency", "completionImageTokens"}
                or pricing["currency"] != "pollen" or _amount(pricing["completionImageTokens"], string=True) != PRICE):
            raise Refusal("model_price_changed")
        # Read spendable balance last, immediately before generation. The
        # provider additionally enforces its Quest-only reservation atomically.
        info = self._json(ORIGIN + "/account/balance", headers, timeout)
        balances = info.get("accountBalance")
        if not isinstance(balances, dict) or balances.get("questPollenRestricted", False) is not False:
            raise Refusal("quest_balance_unavailable")
        if _amount(balances.get("paid")) != 0:
            raise Refusal("paid_balance_not_zero")
        if _amount(balances.get("tier")) < PRICE:
            raise Refusal("quest_balance_insufficient")
        if budget is not None and _amount(info.get("balance")) < PRICE:
            raise Refusal("key_budget_insufficient")

    def generate(self, prompt, size, token, timeout, *, enabled, base_url, query_auth=False):
        with self._lock:
            if self._blocked:
                raise Refusal("pollinations_circuit_open")
            # Latch before any request; clear only after technical image validation.
            self._blocked = True
            if not enabled or base_url != BASE_URL or query_auth:
                raise Refusal("quest_migration_disabled_or_unsafe_config")
            if not isinstance(token, str) or not re.fullmatch(r"sk_[A-Za-z0-9_-]+", token):
                raise Refusal("quest_key_not_qualified")
            url = image_url(prompt, size, uuid.uuid4().hex)
            if len(url) > MAX_URL:
                raise Refusal("url_too_long")
            headers = {"Authorization": "Bearer " + token, "Accept": "image/jpeg,image/png"}
            try:
                timeout = min(30.0, max(1.0, float(timeout)))
                self._preflight(headers, min(8.0, timeout))
                status, mime, data = _get(url, headers, timeout, MAX_IMAGE)
                if status != 200:
                    raise Refusal(_status(status), status)
                if mime not in ("image/jpeg", "image/png") or not data or len(data) > MAX_IMAGE:
                    raise Refusal("invalid_response")
            except Refusal:
                raise
            except Exception:
                raise Refusal("provider_transport_ambiguous") from None
            self._awaiting_validation = True
            return status, mime, data

    @property
    def blocked(self):
        with self._lock:
            return self._blocked

    def accept_image(self):
        """Reopen only after the complete body passes existing technical guards."""
        with self._lock:
            if not self._awaiting_validation:
                raise Refusal("invalid_validation_state")
            self._awaiting_validation = False
            self._blocked = False
