"""Carrier adapter base class and the normalized tracking result schema.

Every carrier — whether it is backed by a real API (DHL/UPS/FedEx) or only a
web deep-link (DPD/Hermes/GLS) — returns the SAME normalized dict so the agent
and the frontend never have to branch on the carrier.
"""

from __future__ import annotations

import abc

# Canonical, carrier-independent status codes. Each adapter maps its own raw
# status onto exactly one of these so downstream consumers stay carrier-agnostic.
STATUS_PRE_TRANSIT = "pre_transit"       # label created, not yet picked up
STATUS_TRANSIT = "transit"               # on the way
STATUS_OUT_FOR_DELIVERY = "out_for_delivery"
STATUS_DELIVERED = "delivered"
STATUS_EXCEPTION = "exception"           # problem / failure / returned
STATUS_UNKNOWN = "unknown"               # carrier reached, status not classifiable

# Non-result meta states (the carrier API was NOT successfully consulted):
STATUS_NOT_FOUND = "not_found"           # carrier reached, number unknown
STATUS_NOT_CONFIGURED = "not_configured"  # adapter has no API credentials
STATUS_LINK_ONLY = "link_only"           # no API — only a web tracking link
STATUS_ERROR = "error"                   # network/parse error

CANONICAL_STATUSES = {
    STATUS_PRE_TRANSIT,
    STATUS_TRANSIT,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_DELIVERED,
    STATUS_EXCEPTION,
    STATUS_UNKNOWN,
}


def make_event(
    *,
    timestamp: str | None = None,
    status: str | None = None,
    location: str | None = None,
    description: str | None = None,
) -> dict:
    """Build one normalized tracking event, dropping empty fields."""
    event = {
        "timestamp": timestamp,
        "status": status,
        "location": location,
        "description": description,
    }
    return {k: v for k, v in event.items() if v}


def make_result(
    *,
    tracking_number: str,
    carrier: str,
    carrier_name: str,
    status: str,
    status_description: str | None = None,
    estimated_delivery: str | None = None,
    origin: str | None = None,
    destination: str | None = None,
    events: list[dict] | None = None,
    web_url: str | None = None,
    success: bool | None = None,
    error: str | None = None,
) -> dict:
    """Assemble the normalized tracking result.

    ``success`` defaults to True for the real result statuses and False for the
    meta states (not_found / error / not_configured), unless explicitly given.
    """
    events = events or []
    if success is None:
        success = status in CANONICAL_STATUSES
    result = {
        "tracking_number": tracking_number,
        "carrier": carrier,
        "carrier_name": carrier_name,
        "status": status,
        "status_description": status_description,
        "estimated_delivery": estimated_delivery,
        "origin": origin,
        "destination": destination,
        "last_event": events[0] if events else None,
        "events": events,
        "web_url": web_url,
        "success": success,
        "error": error,
    }
    # Drop keys that are None to keep the payload compact (but always keep the
    # core identity + status + success fields).
    keep_always = {"tracking_number", "carrier", "carrier_name", "status", "success"}
    return {k: v for k, v in result.items() if v is not None or k in keep_always}


class CarrierAdapter(abc.ABC):
    """Base class for a single carrier.

    Subclasses set ``code``/``name`` and implement :meth:`track`. They may
    override :meth:`detect` (number-format heuristic) and :meth:`web_url`.
    """

    code: str = ""
    name: str = ""

    @property
    def configured(self) -> bool:
        """Whether this adapter has the credentials it needs.

        Link-only adapters have no credentials and are always 'configured'
        (they only ever return a web link). Override in API adapters.
        """
        return True

    def detect(self, tracking_number: str) -> bool:
        """Return True if ``tracking_number`` confidently matches this carrier.

        Default: no confident match. Carriers with an unambiguous prefix
        (e.g. UPS '1Z') override this.
        """
        return False

    def web_url(self, tracking_number: str) -> str | None:
        """Public web tracking URL for this number, if the carrier has one."""
        return None

    @abc.abstractmethod
    async def track(self, tracking_number: str) -> dict:
        """Return a normalized tracking result (see :func:`make_result`)."""
        raise NotImplementedError

    # --- shared helpers -------------------------------------------------

    def _not_configured(self, tracking_number: str) -> dict:
        return make_result(
            tracking_number=tracking_number,
            carrier=self.code,
            carrier_name=self.name,
            status=STATUS_NOT_CONFIGURED,
            error=f"{self.name} adapter is not configured (missing API credentials).",
            web_url=self.web_url(tracking_number),
            success=False,
        )
