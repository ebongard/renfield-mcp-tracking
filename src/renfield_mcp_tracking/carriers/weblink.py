"""Link-only adapters for carriers without a clean public tracking API.

DPD, Hermes and GLS do not offer a free, openly-accessible parcel-tracking API
to private end users (access requires a business contract, or would mean
scraping their web trackers — fragile and ToS-grey). Rather than fake API data,
these adapters return a normalized ``link_only`` result whose ``web_url`` deep-
links into the carrier's own web tracker with the number pre-filled.

When real API access becomes available, drop in a proper CarrierAdapter
subclass (like dhl/ups/fedex) and register it in ``carriers/__init__.py`` — no
other code changes needed.
"""

from __future__ import annotations

from .base import STATUS_LINK_ONLY, CarrierAdapter, make_result


class WebLinkAdapter(CarrierAdapter):
    """A carrier that can only be tracked via its public web page."""

    # Subclasses set these.
    url_template = ""  # must contain '{tn}'
    note = ""

    @property
    def configured(self) -> bool:
        # Always 'available' — it only ever returns a link, never API data.
        return True

    def web_url(self, tracking_number: str) -> str | None:
        if not self.url_template:
            return None
        return self.url_template.format(tn=tracking_number)

    async def track(self, tracking_number: str) -> dict:
        return make_result(
            tracking_number=tracking_number,
            carrier=self.code,
            carrier_name=self.name,
            status=STATUS_LINK_ONLY,
            status_description=self.note
            or f"{self.name} has no public tracking API — open the link to see live status.",
            web_url=self.web_url(tracking_number),
            success=True,
        )


class DPDAdapter(WebLinkAdapter):
    code = "dpd"
    name = "DPD"
    url_template = "https://tracking.dpd.de/status/de_DE/parcel/{tn}"
    note = (
        "DPD bietet keine frei zugängliche Tracking-API für Privatkunden. "
        "Live-Status über den DPD-Link öffnen."
    )

    def detect(self, tracking_number: str) -> bool:
        # DPD parcel numbers are 14 digits — but so are several others, so this
        # is only used as a weak hint, never as a confident auto-detect.
        return False


class HermesAdapter(WebLinkAdapter):
    code = "hermes"
    name = "Hermes"
    url_template = (
        "https://www.myhermes.de/empfangen/sendungsverfolgung/"
        "sendungsinformation/#{tn}"
    )
    note = (
        "Hermes bietet keine frei zugängliche Tracking-API für Privatkunden. "
        "Live-Status über den Hermes-Link öffnen."
    )


class GLSAdapter(WebLinkAdapter):
    code = "gls"
    name = "GLS"
    url_template = "https://gls-group.com/DE/de/paketverfolgung?match={tn}"
    note = (
        "GLS bietet keine frei zugängliche Tracking-API für Privatkunden. "
        "Live-Status über den GLS-Link öffnen."
    )
