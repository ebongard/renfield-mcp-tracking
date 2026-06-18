"""DHL / Deutsche Post adapter — Shipment Tracking - Unified API.

Docs: https://developer.dhl.com/api-reference/shipment-tracking
- Free of charge, works against PRODUCTION with a real API key (no sandbox for
  externals). Initial quota: 250 calls/day, 1 call / 5 s.
- One endpoint covers DHL Paket, DHL Express, Deutsche Post, DHL Freight, etc.

Env:
    DHL_API_KEY  — the 'DHL-API-Key' from a DHL Developer Portal app
    DHL_TRACKING_BASE_URL  — override (default https://api-eu.dhl.com)
"""

from __future__ import annotations

import logging
import os

import httpx

from .base import (
    STATUS_DELIVERED,
    STATUS_EXCEPTION,
    STATUS_PRE_TRANSIT,
    STATUS_TRANSIT,
    STATUS_UNKNOWN,
    STATUS_NOT_FOUND,
    STATUS_ERROR,
    CarrierAdapter,
    make_event,
    make_result,
)

logger = logging.getLogger("renfield-mcp-tracking.dhl")

# DHL's unified statusCode -> our canonical status.
_DHL_STATUS_MAP = {
    "pre-transit": STATUS_PRE_TRANSIT,
    "transit": STATUS_TRANSIT,
    "delivered": STATUS_DELIVERED,
    "failure": STATUS_EXCEPTION,
    "unknown": STATUS_UNKNOWN,
}


class DHLAdapter(CarrierAdapter):
    code = "dhl"
    name = "DHL"

    def __init__(self) -> None:
        self.api_key = os.environ.get("DHL_API_KEY", "")
        self.base_url = os.environ.get(
            "DHL_TRACKING_BASE_URL", "https://api-eu.dhl.com"
        ).rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def detect(self, tracking_number: str) -> bool:
        tn = tracking_number.upper()
        # DHL Express air waybills are 10 digits; the unified API also accepts
        # the JJD/JD-prefixed German DHL piece codes. Plain numeric is too
        # ambiguous to claim confidently here (FedEx/DPD/GLS overlap).
        return tn.startswith(("JJD", "JD"))

    def web_url(self, tracking_number: str) -> str | None:
        return (
            "https://www.dhl.de/de/privatkunden/dhl-sendungsverfolgung.html"
            f"?piececode={tracking_number}"
        )

    async def track(self, tracking_number: str) -> dict:
        if not self.configured:
            return self._not_configured(tracking_number)

        url = f"{self.base_url}/track/shipments"
        headers = {"DHL-API-Key": self.api_key, "Accept": "application/json"}
        params = {"trackingNumber": tracking_number, "language": "de"}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers, params=params)
            if resp.status_code == 404:
                return make_result(
                    tracking_number=tracking_number,
                    carrier=self.code,
                    carrier_name=self.name,
                    status=STATUS_NOT_FOUND,
                    error="No shipment found for this tracking number at DHL.",
                    web_url=self.web_url(tracking_number),
                    success=False,
                )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.warning("DHL track failed for %s: %s", tracking_number, exc)
            return make_result(
                tracking_number=tracking_number,
                carrier=self.code,
                carrier_name=self.name,
                status=STATUS_ERROR,
                error=str(exc),
                web_url=self.web_url(tracking_number),
                success=False,
            )

        return self._parse(tracking_number, data)

    def _parse(self, tracking_number: str, data: dict) -> dict:
        shipments = data.get("shipments") or []
        if not shipments:
            return make_result(
                tracking_number=tracking_number,
                carrier=self.code,
                carrier_name=self.name,
                status=STATUS_NOT_FOUND,
                error="No shipment found for this tracking number at DHL.",
                web_url=self.web_url(tracking_number),
                success=False,
            )

        s = shipments[0]
        status_block = s.get("status") or {}
        raw_code = (status_block.get("statusCode") or "").lower()
        status = _DHL_STATUS_MAP.get(raw_code, STATUS_UNKNOWN)
        status_desc = status_block.get("description") or status_block.get("status")

        events = [
            make_event(
                timestamp=ev.get("timestamp"),
                status=ev.get("statusCode") or ev.get("status"),
                location=_loc(ev.get("location")),
                description=ev.get("description") or ev.get("status"),
            )
            for ev in (s.get("events") or [])
        ]
        # DHL returns events oldest-first; we want newest-first.
        events.reverse()

        return make_result(
            tracking_number=tracking_number,
            carrier=self.code,
            carrier_name=self.name,
            status=status,
            status_description=status_desc,
            estimated_delivery=s.get("estimatedTimeOfDelivery"),
            origin=_loc((s.get("origin") or {}).get("address")),
            destination=_loc((s.get("destination") or {}).get("address")),
            events=events,
            web_url=self.web_url(tracking_number),
        )


def _loc(location: dict | None) -> str | None:
    """Flatten a DHL location/address block to a short human string."""
    if not location:
        return None
    addr = location.get("address") if "address" in location else location
    if not isinstance(addr, dict):
        return None
    parts = [
        addr.get("addressLocality"),
        addr.get("postalCode"),
        addr.get("countryCode"),
    ]
    text = ", ".join(p for p in parts if p)
    return text or None
