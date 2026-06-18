"""Tests for renfield-mcp-tracking."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from renfield_mcp_tracking import carriers
from renfield_mcp_tracking import server
from renfield_mcp_tracking.carriers import base
from renfield_mcp_tracking.carriers.dhl import DHLAdapter
from renfield_mcp_tracking.carriers.fedex import FedExAdapter
from renfield_mcp_tracking.carriers.ups import UPSAdapter
from renfield_mcp_tracking.carriers.weblink import DPDAdapter, GLSAdapter, HermesAdapter


# ---------------------------------------------------------------------------
# Normalized result helpers
# ---------------------------------------------------------------------------


class TestMakeResult:
    def test_canonical_status_is_success(self):
        r = base.make_result(
            tracking_number="X", carrier="dhl", carrier_name="DHL",
            status=base.STATUS_TRANSIT,
        )
        assert r["success"] is True
        assert r["status"] == "transit"

    def test_meta_status_is_failure(self):
        r = base.make_result(
            tracking_number="X", carrier="dhl", carrier_name="DHL",
            status=base.STATUS_NOT_FOUND, error="nope",
        )
        assert r["success"] is False
        assert r["error"] == "nope"

    def test_last_event_is_first(self):
        events = [base.make_event(status="a"), base.make_event(status="b")]
        r = base.make_result(
            tracking_number="X", carrier="dhl", carrier_name="DHL",
            status=base.STATUS_TRANSIT, events=events,
        )
        assert r["last_event"] == events[0]

    def test_none_fields_dropped_but_core_kept(self):
        r = base.make_result(
            tracking_number="X", carrier="dhl", carrier_name="DHL",
            status=base.STATUS_TRANSIT,
        )
        assert "estimated_delivery" not in r  # was None, dropped
        assert "tracking_number" in r and "status" in r and "success" in r

    def test_make_event_drops_empty(self):
        ev = base.make_event(status="transit", location="", description=None)
        assert ev == {"status": "transit"}


# ---------------------------------------------------------------------------
# Auto-detection + carrier resolution
# ---------------------------------------------------------------------------


class TestDetection:
    def test_ups_1z_confident(self):
        assert carriers.detect_carrier("1Z999AA10123456784") == "ups"

    def test_dhl_jjd_confident(self):
        assert carriers.detect_carrier("JJD000390007054021440") == "dhl"

    def test_ambiguous_numeric_is_none(self):
        assert carriers.detect_carrier("00340434127894561234") is None

    def test_empty_is_none(self):
        assert carriers.detect_carrier("") is None
        assert carriers.detect_carrier("   ") is None

    def test_resolve_explicit_overrides_auto(self):
        assert carriers.resolve_carrier("1Z999AA10123456784", "fedex") == "fedex"

    def test_resolve_auto_uses_detection(self):
        assert carriers.resolve_carrier("1Z999AA10123456784", "auto") == "ups"

    def test_resolve_auto_falls_back_to_default(self, monkeypatch):
        monkeypatch.setattr(carriers, "DEFAULT_CARRIER", "dhl")
        assert carriers.resolve_carrier("123456789012", "auto") == "dhl"

    def test_resolve_case_insensitive(self):
        assert carriers.resolve_carrier("X", "DHL") == "dhl"


# ---------------------------------------------------------------------------
# DHL adapter
# ---------------------------------------------------------------------------


class TestDHL:
    def _adapter(self, key="testkey"):
        a = DHLAdapter()
        a.api_key = key
        return a

    def test_not_configured(self):
        a = self._adapter(key="")
        assert a.configured is False

    async def test_not_configured_track_returns_meta(self):
        a = self._adapter(key="")
        r = await a.track("123")
        assert r["status"] == base.STATUS_NOT_CONFIGURED
        assert r["success"] is False
        assert r["web_url"]  # link still offered

    def test_detect_jjd(self):
        assert self._adapter().detect("JJD123") is True
        assert self._adapter().detect("123456") is False

    def test_web_url(self):
        url = self._adapter().web_url("ABC123")
        assert "piececode=ABC123" in url

    def test_parse_delivered(self):
        data = {
            "shipments": [
                {
                    "id": "JJD123",
                    "status": {
                        "statusCode": "delivered",
                        "description": "Zustellung erfolgreich",
                    },
                    "estimatedTimeOfDelivery": "2026-06-20T12:00:00",
                    "origin": {"address": {"addressLocality": "Bonn", "countryCode": "DE"}},
                    "destination": {"address": {"addressLocality": "Köln", "countryCode": "DE"}},
                    "events": [
                        {"timestamp": "2026-06-18T08:00:00", "statusCode": "transit",
                         "description": "Abgeholt", "location": {"address": {"addressLocality": "Bonn"}}},
                        {"timestamp": "2026-06-20T11:55:00", "statusCode": "delivered",
                         "description": "Zugestellt", "location": {"address": {"addressLocality": "Köln"}}},
                    ],
                }
            ]
        }
        r = self._adapter()._parse("JJD123", data)
        assert r["status"] == base.STATUS_DELIVERED
        assert r["status_description"] == "Zustellung erfolgreich"
        assert r["estimated_delivery"] == "2026-06-20T12:00:00"
        assert r["origin"] == "Bonn, DE"
        # newest-first: last_event is the delivery
        assert r["last_event"]["description"] == "Zugestellt"
        assert len(r["events"]) == 2

    def test_parse_empty_is_not_found(self):
        r = self._adapter()._parse("JJD123", {"shipments": []})
        assert r["status"] == base.STATUS_NOT_FOUND
        assert r["success"] is False

    def test_parse_unknown_status_maps_to_unknown(self):
        data = {"shipments": [{"status": {"statusCode": "weird"}, "events": []}]}
        r = self._adapter()._parse("X", data)
        assert r["status"] == base.STATUS_UNKNOWN

    async def test_track_404_is_not_found(self):
        a = self._adapter()
        resp = MagicMock()
        resp.status_code = 404
        with patch("httpx.AsyncClient") as cls:
            client = AsyncMock()
            client.get.return_value = resp
            client.__aenter__ = AsyncMock(return_value=client)
            client.__aexit__ = AsyncMock(return_value=False)
            cls.return_value = client
            r = await a.track("JJD123")
        assert r["status"] == base.STATUS_NOT_FOUND

    async def test_track_http_error_is_error(self):
        import httpx
        a = self._adapter()
        with patch("httpx.AsyncClient") as cls:
            client = AsyncMock()
            client.get.side_effect = httpx.ConnectError("boom")
            client.__aenter__ = AsyncMock(return_value=client)
            client.__aexit__ = AsyncMock(return_value=False)
            cls.return_value = client
            r = await a.track("JJD123")
        assert r["status"] == base.STATUS_ERROR
        assert "boom" in r["error"]


# ---------------------------------------------------------------------------
# UPS adapter
# ---------------------------------------------------------------------------


class TestUPS:
    def _adapter(self):
        a = UPSAdapter()
        a.client_id = "id"
        a.client_secret = "secret"
        return a

    def test_detect_1z(self):
        assert self._adapter().detect("1Z999AA10123456784") is True
        assert self._adapter().detect("1Z123") is False  # wrong length

    def test_configured(self):
        a = UPSAdapter()
        a.client_id = ""
        assert a.configured is False

    def test_parse_in_transit(self):
        data = {
            "trackResponse": {
                "shipment": [
                    {
                        "package": [
                            {
                                "currentStatus": {"type": "I", "description": "In Transit"},
                                "deliveryDate": [{"date": "20260620"}],
                                "activity": [
                                    {
                                        "date": "20260618",
                                        "time": "081500",
                                        "status": {"type": "I", "description": "Departed"},
                                        "location": {"address": {"city": "Köln", "countryCode": "DE"}},
                                    }
                                ],
                            }
                        ]
                    }
                ]
            }
        }
        r = self._adapter()._parse("1Z...", data)
        assert r["status"] == base.STATUS_TRANSIT
        assert r["estimated_delivery"] == "2026-06-20"
        assert r["events"][0]["timestamp"] == "2026-06-18T08:15:00"
        assert r["events"][0]["location"] == "Köln, DE"

    def test_parse_delivered_type(self):
        data = {"trackResponse": {"shipment": [{"package": [
            {"currentStatus": {"type": "D", "description": "Delivered"}, "activity": []}
        ]}]}}
        r = self._adapter()._parse("X", data)
        assert r["status"] == base.STATUS_DELIVERED

    def test_parse_empty_not_found(self):
        r = self._adapter()._parse("X", {"trackResponse": {"shipment": []}})
        assert r["status"] == base.STATUS_NOT_FOUND

    async def test_token_cached(self):
        import httpx
        a = self._adapter()
        token_resp = MagicMock()
        token_resp.raise_for_status.return_value = None
        token_resp.json.return_value = {"access_token": "T", "expires_in": 3600}
        client = AsyncMock(spec=httpx.AsyncClient)
        client.post.return_value = token_resp
        t1 = await a._get_token(client)
        t2 = await a._get_token(client)
        assert t1 == t2 == "T"
        client.post.assert_called_once()  # cached second time


# ---------------------------------------------------------------------------
# FedEx adapter
# ---------------------------------------------------------------------------


class TestFedEx:
    def _adapter(self):
        a = FedExAdapter()
        a.client_id = "id"
        a.client_secret = "secret"
        return a

    def test_parse_out_for_delivery(self):
        data = {
            "output": {
                "completeTrackResults": [
                    {
                        "trackResults": [
                            {
                                "latestStatusDetail": {"derivedCode": "OD", "description": "On FedEx vehicle for delivery"},
                                "dateAndTimes": [{"type": "ESTIMATED_DELIVERY", "dateTime": "2026-06-20T18:00:00"}],
                                "scanEvents": [
                                    {"date": "2026-06-20T07:00:00", "derivedStatusCode": "OD",
                                     "eventDescription": "On vehicle",
                                     "scanLocation": {"city": "Frankfurt", "countryCode": "DE"}},
                                ],
                            }
                        ]
                    }
                ]
            }
        }
        r = self._adapter()._parse("123", data)
        assert r["status"] == base.STATUS_OUT_FOR_DELIVERY
        assert r["estimated_delivery"] == "2026-06-20T18:00:00"
        assert r["events"][0]["location"] == "Frankfurt, DE"

    def test_parse_error_block_is_not_found(self):
        data = {"output": {"completeTrackResults": [
            {"trackResults": [{"error": {"code": "TRACKING.TRACKINGNUMBER.NOTFOUND",
                                         "message": "Tracking number not found"}}]}
        ]}}
        r = self._adapter()._parse("123", data)
        assert r["status"] == base.STATUS_NOT_FOUND
        assert "not found" in r["error"].lower()

    def test_parse_empty_not_found(self):
        r = self._adapter()._parse("X", {"output": {"completeTrackResults": []}})
        assert r["status"] == base.STATUS_NOT_FOUND


# ---------------------------------------------------------------------------
# Web-link-only carriers
# ---------------------------------------------------------------------------


class TestWebLink:
    @pytest.mark.parametrize("cls,frag", [
        (DPDAdapter, "tracking.dpd.de"),
        (HermesAdapter, "myhermes.de"),
        (GLSAdapter, "gls-group.com"),
    ])
    async def test_link_only_result(self, cls, frag):
        a = cls()
        r = await a.track("12345")
        assert r["status"] == base.STATUS_LINK_ONLY
        assert r["success"] is True
        assert frag in r["web_url"]
        assert "12345" in r["web_url"]

    def test_always_configured(self):
        assert DPDAdapter().configured is True


# ---------------------------------------------------------------------------
# MCP server tools
# ---------------------------------------------------------------------------


class TestServerTools:
    async def test_track_parcel_empty(self):
        r = await server.track_parcel("")
        assert r["success"] is False

    async def test_track_parcel_routes_to_adapter(self):
        fake = AsyncMock(return_value={"ok": True})
        with patch.object(server, "get_adapter") as ga:
            adapter = MagicMock()
            adapter.track = fake
            ga.return_value = adapter
            r = await server.track_parcel("1Z999AA10123456784")
        assert r == {"ok": True}
        fake.assert_awaited_once()

    async def test_track_parcel_unknown_carrier(self):
        r = await server.track_parcel("123", carrier="lufthansa")
        assert r["success"] is False
        assert "Unknown carrier" in r["error"]

    async def test_list_carriers_shape(self):
        out = await server.list_carriers()
        codes = {c["code"] for c in out}
        assert {"dhl", "ups", "fedex", "dpd", "hermes", "gls"} <= codes
        dpd = next(c for c in out if c["code"] == "dpd")
        assert dpd["kind"] == "link"
        dhl = next(c for c in out if c["code"] == "dhl")
        assert dhl["kind"] == "api"

    async def test_detect_carrier_confident(self):
        r = await server.detect_carrier("1Z999AA10123456784")
        assert r["carrier"] == "ups"
        assert r["confident"] is True

    async def test_detect_carrier_ambiguous(self, monkeypatch):
        monkeypatch.setattr(carriers, "DEFAULT_CARRIER", "dhl")
        r = await server.detect_carrier("123456789012")
        assert r["confident"] is False
        assert r["carrier"] == "dhl"

    async def test_detect_carrier_empty(self):
        r = await server.detect_carrier("")
        assert r["success"] is False
