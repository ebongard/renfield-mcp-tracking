"""FedEx adapter — OAuth client-credentials + Track API.

Docs: https://developer.fedex.com/api/en-us/catalog/track.html
- Token:  POST {base}/oauth/token  (form: grant_type=client_credentials,
          client_id, client_secret)
- Track:  POST {base}/track/v1/trackingnumbers  (JSON body)

Env:
    FEDEX_CLIENT_ID, FEDEX_CLIENT_SECRET
    FEDEX_TRACKING_BASE_URL  — override (default https://apis.fedex.com;
                               use https://apis-sandbox.fedex.com for sandbox)
"""

from __future__ import annotations

import logging
import os
import time

import httpx

from .base import (
    STATUS_DELIVERED,
    STATUS_EXCEPTION,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_PRE_TRANSIT,
    STATUS_TRANSIT,
    STATUS_UNKNOWN,
    STATUS_NOT_FOUND,
    STATUS_ERROR,
    CarrierAdapter,
    make_event,
    make_result,
)

logger = logging.getLogger("renfield-mcp-tracking.fedex")

# FedEx derivedStatusCode -> canonical.
_FEDEX_STATUS_MAP = {
    "IN": STATUS_PRE_TRANSIT,   # Initiated / label created
    "PU": STATUS_TRANSIT,       # Picked up
    "IT": STATUS_TRANSIT,       # In transit
    "OD": STATUS_OUT_FOR_DELIVERY,
    "DL": STATUS_DELIVERED,
    "DE": STATUS_EXCEPTION,     # Delivery exception
    "SE": STATUS_EXCEPTION,     # Shipment exception
    "CA": STATUS_EXCEPTION,     # Cancelled
    "RS": STATUS_EXCEPTION,     # Return to shipper
}


class FedExAdapter(CarrierAdapter):
    code = "fedex"
    name = "FedEx"

    def __init__(self) -> None:
        self.client_id = os.environ.get("FEDEX_CLIENT_ID", "")
        self.client_secret = os.environ.get("FEDEX_CLIENT_SECRET", "")
        self.base_url = os.environ.get(
            "FEDEX_TRACKING_BASE_URL", "https://apis.fedex.com"
        ).rstrip("/")
        self._token: str | None = None
        self._token_expiry: float = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def web_url(self, tracking_number: str) -> str | None:
        return f"https://www.fedex.com/fedextrack/?trknbr={tracking_number}"

    async def _get_token(self, client: httpx.AsyncClient) -> str:
        now = time.time()
        if self._token and now < self._token_expiry - 30:
            return self._token
        resp = await client.post(
            f"{self.base_url}/oauth/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        payload = resp.json()
        self._token = payload["access_token"]
        self._token_expiry = now + float(payload.get("expires_in", 3600))
        return self._token

    async def track(self, tracking_number: str) -> dict:
        if not self.configured:
            return self._not_configured(tracking_number)

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                token = await self._get_token(client)
                resp = await client.post(
                    f"{self.base_url}/track/v1/trackingnumbers",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                        "X-locale": "de_DE",
                    },
                    json={
                        "includeDetailedScans": True,
                        "trackingInfo": [
                            {"trackingNumberInfo": {"trackingNumber": tracking_number}}
                        ],
                    },
                )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.warning("FedEx track failed for %s: %s", tracking_number, exc)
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

    def _not_found(self, tracking_number: str, error: str | None = None) -> dict:
        return make_result(
            tracking_number=tracking_number,
            carrier=self.code,
            carrier_name=self.name,
            status=STATUS_NOT_FOUND,
            error=error or "No shipment found for this tracking number at FedEx.",
            web_url=self.web_url(tracking_number),
            success=False,
        )

    def _parse(self, tracking_number: str, data: dict) -> dict:
        results = (data.get("output") or {}).get("completeTrackResults") or []
        if not results:
            return self._not_found(tracking_number)
        track_results = results[0].get("trackResults") or []
        if not track_results:
            return self._not_found(tracking_number)

        tr = track_results[0]
        # FedEx reports unknown numbers as an error block inside trackResults.
        err = tr.get("error")
        if err:
            return self._not_found(
                tracking_number, error=err.get("message") or "Tracking number not found."
            )

        latest = tr.get("latestStatusDetail") or {}
        status = _FEDEX_STATUS_MAP.get(
            latest.get("derivedCode") or latest.get("code", ""), STATUS_UNKNOWN
        )
        status_desc = latest.get("description") or latest.get("statusByLocale")

        events = []
        for scan in tr.get("scanEvents") or []:
            events.append(
                make_event(
                    timestamp=scan.get("date"),
                    status=scan.get("derivedStatusCode") or scan.get("eventType"),
                    location=_fedex_loc(scan.get("scanLocation")),
                    description=scan.get("eventDescription"),
                )
            )

        eta = None
        for dt in tr.get("dateAndTimes") or []:
            if dt.get("type") in ("ESTIMATED_DELIVERY", "ACTUAL_DELIVERY"):
                eta = dt.get("dateTime")
                break

        return make_result(
            tracking_number=tracking_number,
            carrier=self.code,
            carrier_name=self.name,
            status=status,
            status_description=status_desc,
            estimated_delivery=eta,
            events=events,
            web_url=self.web_url(tracking_number),
        )


def _fedex_loc(location: dict | None) -> str | None:
    if not location:
        return None
    parts = [
        location.get("city"),
        location.get("stateOrProvinceCode"),
        location.get("countryCode"),
    ]
    text = ", ".join(p for p in parts if p)
    return text or None
