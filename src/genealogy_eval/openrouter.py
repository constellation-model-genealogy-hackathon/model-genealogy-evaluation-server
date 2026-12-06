"""Read team-level billing and model analytics from OpenRouter."""

import json
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from http.client import HTTPException, HTTPSConnection
from math import isfinite
from time import monotonic

from .errors import OrganizerError

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def fetch_data(key: str, path: str, payload: dict | None = None):
    conn = HTTPSConnection("openrouter.ai", timeout=8)
    try:
        conn.request(
            "POST" if payload is not None else "GET",
            "/api/v1" + path,
            body=json.dumps(payload) if payload is not None else None,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("OpenRouter request failed.")
        content = response.read(MAX_RESPONSE_BYTES + 1)
        if len(content) > MAX_RESPONSE_BYTES:
            raise ValueError("OpenRouter response exceeded its size limit.")
        return json.loads(content)["data"]
    finally:
        conn.close()


def number(value) -> float:
    parsed = float(value)
    if not isfinite(parsed):
        raise ValueError("Invalid OpenRouter amount.")
    return parsed


class OpenRouterUsage:
    def __init__(self, management_key: str):
        self.management_key = management_key
        self._read = lru_cache(maxsize=64)(self._read)

    def check_inference_key(self, api_key: str) -> None:
        try:
            metadata = fetch_data(api_key, "/key")
            if metadata["is_management_key"] is False and not metadata.get("is_provisioning_key"):
                return
        except (OSError, HTTPException, KeyError, TypeError, ValueError, OverflowError):
            pass
        raise OrganizerError(400, "invalid_openrouter_key", "Use a valid OpenRouter inference key.")

    def for_key(self, key_hash: str, api_key: str | None = None) -> dict[str, object]:
        credential = None if self.management_key else api_key
        if not self.management_key and credential is None:
            raise OrganizerError(503, "openrouter_unavailable", "OpenRouter usage is unavailable.")
        try:
            return self._read(key_hash, credential, int(monotonic()) // 60)
        except (OSError, HTTPException, KeyError, TypeError, ValueError, OverflowError):
            raise OrganizerError(
                502, "openrouter_unavailable", "OpenRouter usage is temporarily unavailable."
            ) from None

    def _read(self, key_hash: str, credential: str | None, _minute: int) -> dict[str, object]:
        if credential is None:
            key = fetch_data(self.management_key, f"/keys/{key_hash}")
            if key["hash"] != key_hash:
                raise ValueError("OpenRouter returned a different key.")
        else:
            key = fetch_data(credential, "/key")
        limit = None if key["limit"] is None else number(key["limit"])
        remaining = None if key["limit_remaining"] is None else number(key["limit_remaining"])
        if limit is not None and remaining is not None:
            used = max(0, limit - remaining)
            remaining = max(0, remaining)
        else:
            used = number(key["usage"])
        now = datetime.now(UTC)
        models, partial = None, False
        if credential is None:
            try:
                models, partial = self._models(key_hash, key, now)
            except (OSError, HTTPException, KeyError, TypeError, ValueError, OverflowError):
                pass
        return {
            "budget_usd": limit,
            "spent_usd": used,
            "remaining_usd": remaining,
            "models": models,
            "models_partial": partial,
            "as_of": now.isoformat(),
        }

    def _models(self, key_hash: str, key: dict, now: datetime) -> tuple[list, bool]:
        earliest = now - timedelta(days=30)
        created = datetime.fromisoformat(key["created_at"]).astimezone(UTC)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        window_start = {
            "daily": midnight,
            "weekly": midnight - timedelta(days=midnight.weekday()),
            "monthly": midnight.replace(day=1),
        }.get(key.get("limit_reset"), earliest)
        start = max(earliest, created, window_start)
        if start >= now:
            return [], False
        metric = "total_usage" if key.get("include_byok_in_limit") else "credits_usage"
        analytics = fetch_data(
            self.management_key,
            "/analytics/query",
            {
                "metrics": [metric, "request_count"],
                "dimensions": ["model"],
                "filters": [{"field": "api_key_id", "operator": "eq", "value": key_hash}],
                "time_range": {
                    "start": start.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                    "end": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                },
                "order_by": {"field": metric, "direction": "desc"},
                "limit": 200,
            },
        )
        rows = [
            {
                "model": row["model"] or "Unknown model",
                "spent_usd": number(row[metric] if row[metric] is not None else 0),
                "requests": int(row["request_count"]),
            }
            for row in analytics["data"]
        ]
        return rows, bool(analytics["metadata"]["truncated"])
