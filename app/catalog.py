from __future__ import annotations

import time

import httpx


class OddsApiIoBookmakerCatalog:
    """Cached public provider catalogue; provider presence is not jurisdiction proof."""

    def __init__(self, ttl_seconds: int = 300):
        self.ttl_seconds = ttl_seconds
        self._items: list[dict] = []
        self._loaded_at = 0.0

    async def items(self, force: bool = False) -> list[dict]:
        if not force and self._items and time.monotonic() - self._loaded_at < self.ttl_seconds:
            return self._items
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                response = await client.get("https://api.odds-api.io/v3/bookmakers")
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPError as error:
            if self._items:
                return self._items
            raise RuntimeError(f"Bookmaker catalogue unavailable: {type(error).__name__}") from None
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise RuntimeError("Bookmaker catalogue returned an unexpected payload")
        self._items = [
            {
                "name": str(row.get("name")),
                "active": bool(row.get("active", True)),
                "status": row.get("status") or "unknown",
                "reason": row.get("reason"),
                "provider": "odds-api-io",
            }
            for row in rows if row.get("name")
        ]
        self._loaded_at = time.monotonic()
        return self._items
