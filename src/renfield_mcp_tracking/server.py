#!/usr/bin/env python3
"""renfield-mcp-tracking — multi-carrier parcel tracking MCP server.

Talks DIRECTLY to carrier APIs (DHL/Deutsche Post, UPS, FedEx) — no third-party
aggregator. DPD/Hermes/GLS, which have no free public API, are surfaced as
deep-links into their own web trackers (same normalized shape).

Tools:
    track_parcel(tracking_number, carrier="auto")  — primary
    list_carriers()                                 — supported + configured
    detect_carrier(tracking_number)                 — guess from number format

Environment variables:
    DHL_API_KEY
    UPS_CLIENT_ID / UPS_CLIENT_SECRET
    FEDEX_CLIENT_ID / FEDEX_CLIENT_SECRET
    TRACKING_DEFAULT_CARRIER  — fallback when auto-detect is inconclusive (dhl)
"""

import logging
import sys

from mcp.server.fastmcp import FastMCP

from .carriers import (
    REGISTRY,
    detect_carrier as _detect,
    get_adapter,
    resolve_carrier,
)

# MCP stdio servers must NEVER write to stdout — log to stderr only.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("renfield-mcp-tracking")

mcp = FastMCP("tracking")


@mcp.tool()
async def track_parcel(tracking_number: str, carrier: str = "auto") -> dict:
    """Track a parcel and return its current status, ETA and event history.

    Args:
        tracking_number: The carrier tracking number / piece code.
        carrier: Carrier code (dhl, ups, fedex, dpd, hermes, gls) or "auto"
            to detect from the number format. Default "auto".

    Returns a normalized result with: status (pre_transit / transit /
    out_for_delivery / delivered / exception / unknown / not_found /
    link_only / not_configured / error), status_description, estimated_delivery,
    events (newest first), web_url, and success.
    """
    tracking_number = (tracking_number or "").strip()
    if not tracking_number:
        return {"success": False, "error": "tracking_number must not be empty"}

    code = resolve_carrier(tracking_number, carrier)
    adapter = get_adapter(code)
    if adapter is None:
        return {
            "success": False,
            "tracking_number": tracking_number,
            "error": f"Unknown carrier '{code}'. Supported: {', '.join(sorted(REGISTRY))}.",
        }

    logger.info("Tracking %s via %s", tracking_number, code)
    return await adapter.track(tracking_number)


@mcp.tool()
async def list_carriers() -> list[dict]:
    """List supported carriers and whether each is configured/usable.

    'api' carriers need credentials (configured=False means missing keys).
    'link' carriers always work but only return a web tracking link.
    """
    out: list[dict] = []
    for code, adapter in REGISTRY.items():
        kind = "link" if code in {"dpd", "hermes", "gls"} else "api"
        out.append(
            {
                "code": code,
                "name": adapter.name,
                "kind": kind,
                "configured": adapter.configured,
            }
        )
    out.sort(key=lambda c: (c["kind"], c["code"]))
    return out


@mcp.tool()
async def detect_carrier(tracking_number: str) -> dict:
    """Guess the carrier from a tracking-number format (best effort).

    Confident only for UPS ('1Z…') and DHL ('JJD…/JD…'). For ambiguous numeric
    numbers it returns the configured fallback carrier and confident=False.

    Args:
        tracking_number: The number to classify.
    """
    tracking_number = (tracking_number or "").strip()
    if not tracking_number:
        return {"success": False, "error": "tracking_number must not be empty"}

    detected = _detect(tracking_number)
    resolved = resolve_carrier(tracking_number, "auto")
    return {
        "tracking_number": tracking_number,
        "carrier": resolved,
        "confident": detected is not None,
        "success": True,
    }


def main():
    """Entry point for console script and python -m."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
