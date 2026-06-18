"""Carrier registry + auto-detection.

The registry is the single place that knows every supported carrier. Adding a
new carrier = add its adapter module and append one line to ``_build_registry``.
"""

from __future__ import annotations

import os

from .base import CarrierAdapter
from .dhl import DHLAdapter
from .fedex import FedExAdapter
from .ups import UPSAdapter
from .weblink import DPDAdapter, GLSAdapter, HermesAdapter

# Detection precedence: confident, prefix-based carriers first (UPS '1Z', DHL
# 'JJD'). Numeric-only carriers can't be told apart reliably, so they are never
# auto-detected — the caller picks them explicitly or relies on DEFAULT_CARRIER.
_DETECT_ORDER = ["ups", "dhl"]


def _build_registry() -> dict[str, CarrierAdapter]:
    adapters: list[CarrierAdapter] = [
        DHLAdapter(),
        UPSAdapter(),
        FedExAdapter(),
        DPDAdapter(),
        HermesAdapter(),
        GLSAdapter(),
    ]
    return {a.code: a for a in adapters}


# Built once at import. Adapters read their own env at construction.
REGISTRY: dict[str, CarrierAdapter] = _build_registry()

# Fallback carrier when auto-detect is inconclusive (German household → DHL).
DEFAULT_CARRIER = os.environ.get("TRACKING_DEFAULT_CARRIER", "dhl").lower()


def get_adapter(code: str) -> CarrierAdapter | None:
    return REGISTRY.get(code.lower())


def detect_carrier(tracking_number: str) -> str | None:
    """Best-effort carrier code from the number format, else None.

    Only returns a carrier it can claim *confidently* (UPS '1Z', DHL 'JJD').
    Ambiguous numbers return None so the caller can fall back to DEFAULT_CARRIER.
    """
    tn = (tracking_number or "").strip()
    if not tn:
        return None
    for code in _DETECT_ORDER:
        adapter = REGISTRY.get(code)
        if adapter and adapter.detect(tn):
            return code
    return None


def resolve_carrier(tracking_number: str, carrier: str = "auto") -> str:
    """Resolve which carrier code to use for a track request.

    - explicit (non-'auto') carrier → that code (lowercased)
    - 'auto' → confident detection, else DEFAULT_CARRIER
    """
    carrier = (carrier or "auto").strip().lower()
    if carrier and carrier != "auto":
        return carrier
    return detect_carrier(tracking_number) or DEFAULT_CARRIER
