"""UPS adapter — OAuth client-credentials + Track API.

Docs: https://developer.ups.com/api/reference (Tracking)
- Token:  POST {base}/security/v1/oauth/token  (HTTP Basic client_id:secret)
- Track:  GET  {base}/api/track/v1/details/{trackingNumber}

Env:
    UPS_CLIENT_ID, UPS_CLIENT_SECRET
    UPS_TRACKING_BASE_URL  — override (default https://onlinetools.ups.com;
                             use https://wwwcie.ups.com for the CIE test env)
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

logger = logging.getLogger("renfield-mcp-tracking.ups")

# UPS currentStatus.code / activity status type -> canonical.
# UPS status "type" codes: I=In Transit, D=Delivered, X=Exception,
# P=Pickup, M=Manifest/Order Processed, O=Out For Delivery.
_UPS_TYPE_MAP = {
    "M": STATUS_PRE_TRANSIT,
    "P": STATUS_TRANSIT,
    "I": STATUS_TRANSIT,
    "O": STATUS_OUT_FOR_DELIVERY,
    "D": STATUS_DELIVERED,
    "X": STATUS_EXCEPTION,
    "RS": STATUS_EXCEPTION,
}


class UPSAdapter(CarrierAdapter):
    code = "ups"
    name = "UPS"

    def __init__(self) -> None:
        self.client_id = os.environ.get("UPS_CLIENT_ID", "")
        self.client_secret = os.environ.get("UPS_CLIENT_SECRET", "")
        self.base_url = os.environ.get(
            "UPS_TRACKING_BASE_URL", "https://onlinetools.ups.com"
        ).rstrip("/")
        self._token: str | None = None
        self._token_expiry: float = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def detect(self, tracking_number: str) -> bool:
        tn = tracking_number.upper()
        # UPS 1Z numbers are unambiguous: '1Z' + 16 alphanumerics.
        return len(tn) == 18 and tn.startswith("1Z")

    def web_url(self, tracking_number: str) -> str | None:
        return f"https://www.ups.com/track?tracknum={tracking_number}"

    async def _get_token(self, client: httpx.AsyncClient) -> str:
        now = time.time()
        if self._token and now < self._token_expiry - 30:
            return self._token
        resp = await client.post(
            f"{self.base_url}/security/v1/oauth/token",
            data={"grant_type": "client_credentials"},
            auth=(self.client_id, self.client_secret),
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
                resp = await client.get(
                    f"{self.base_url}/api/track/v1/details/{tracking_number}",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "transId": f"renfield-{int(time.time())}",
                        "transactionSrc": "renfield",
                        "Accept": "application/json",
                    },
                )
            if resp.status_code == 404:
                return self._not_found(tracking_number)
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.warning("UPS track failed for %s: %s", tracking_number, exc)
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

    def _not_found(self, tracking_number: str) -> dict:
        return make_result(
            tracking_number=tracking_number,
            carrier=self.code,
            carrier_name=self.name,
            status=STATUS_NOT_FOUND,
            error="No shipment found for this tracking number at UPS.",
            web_url=self.web_url(tracking_number),
            success=False,
        )

    def _parse(self, tracking_number: str, data: dict) -> dict:
        shipments = (data.get("trackResponse") or {}).get("shipment") or []
        if not shipments:
            return self._not_found(tracking_number)
        packages = shipments[0].get("package") or []
        if not packages:
            return self._not_found(tracking_number)

        pkg = packages[0]
        current = pkg.get("currentStatus") or {}
        status = _UPS_TYPE_MAP.get(current.get("type", ""), STATUS_UNKNOWN)
        status_desc = current.get("description")

        events = []
        for act in pkg.get("activity") or []:
            act_status = act.get("status") or {}
            events.append(
                make_event(
                    timestamp=_ups_ts(act.get("date"), act.get("time")),
                    status=act_status.get("type"),
                    location=_ups_loc(act.get("location")),
                    description=act_status.get("description"),
                )
            )

        delivery = pkg.get("deliveryDate") or []
        eta = delivery[0].get("date") if delivery else None

        return make_result(
            tracking_number=tracking_number,
            carrier=self.code,
            carrier_name=self.name,
            status=status,
            status_description=status_desc,
            estimated_delivery=_ups_date(eta),
            events=events,
            web_url=self.web_url(tracking_number),
        )


def _ups_loc(location: dict | None) -> str | None:
    if not location:
        return None
    addr = location.get("address") or {}
    parts = [addr.get("city"), addr.get("stateProvince"), addr.get("countryCode")]
    text = ", ".join(p for p in parts if p)
    return text or None


def _ups_ts(date: str | None, time_: str | None) -> str | None:
    """UPS date 'YYYYMMDD' + time 'HHMMSS' -> ISO-ish 'YYYY-MM-DDTHH:MM:SS'."""
    if not date or len(date) != 8:
        return None
    iso = f"{date[0:4]}-{date[4:6]}-{date[6:8]}"
    if time_ and len(time_) == 6:
        iso += f"T{time_[0:2]}:{time_[2:4]}:{time_[4:6]}"
    return iso


def _ups_date(date: str | None) -> str | None:
    if not date or len(date) != 8:
        return date
    return f"{date[0:4]}-{date[4:6]}-{date[6:8]}"
