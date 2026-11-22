import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

import messagebox.dashboard.app as dashboard
from messagebox.peer_protocol import encode_receipt
from messagebox.peer_receipts import PeerReceiptStore
from messagebox.peer_service import PeerApplication


PAIR_ID = "33" * 16
LOCAL_DEVICE = "11" * 16
PEER_DEVICE = "22" * 16
MESSAGE_ID = "44" * 16
SECRET = "55" * 32
PHRASE = "BBP1.private-offer-material"
OFFER_ID = "ab" * 32
ORIGIN = "http://button-box.local"


def configuration():
    return {
        "version": 1,
        "revision": 1,
        "pair_id": PAIR_ID,
        "local_device": LOCAL_DEVICE,
        "peer_device": PEER_DEVICE,
        "local_node": {"id": "local-node", "address": "100.64.0.2"},
        "peer_node": {"id": "peer-node", "address": "100.64.0.1"},
        "peer_label": "Family",
        "secret": SECRET,
        "paired_at": 1,
    }


def pairing(status, label=None):
    return {
        "status": status,
        "peer_label": label,
        "pairing_phrase": PHRASE if status == "offer" else None,
        "offer_id": OFFER_ID if status == "offer" else None,
        "pair_id": PAIR_ID,
        "peer_device": PEER_DEVICE,
        "peer_node": {"id": "peer-node", "address": "100.64.0.1"},
        "secret": SECRET,
    }


def voice(status, label=None):
    complete = status == "complete"
    return {
        "status": status,
        "peer_label": label,
        "proof": {
            "received": complete,
            "played": complete,
            "replied": complete,
            "message_id": MESSAGE_ID,
            "received_file": "private.wav",
        },
        "pair_id": PAIR_ID,
    }


class FakeEngine:
    def __init__(self):
        self.document = pairing("paired", "Family")
        self.voice_document = voice("complete", "Family")
        self.calls = []

    def public_state(self):
        self.calls.append(("status",))
        return dict(self.document)

    def start_offer(self):
        self.calls.append(("start_offer",))
        self.document = pairing("offer")
        return dict(self.document)

    def cancel(self):
        self.calls.append(("cancel",))
        self.document = pairing("unpaired")
        return dict(self.document)

    def join(self, phrase):
        self.calls.append(("join", phrase))
        self.document = pairing("paired", "Family")
        self.voice_document = voice("testing", "Family")
        return dict(self.document)

    def unpair(self, *args, **kwargs):
        expected = kwargs.get("expected_pair_id", args[0] if args else None)
        self.calls.append(("unpair", expected) if expected is not None else ("unpair",))
        self.document = pairing("unpaired")
        self.voice_document = voice("unpaired")
        return dict(self.document)

    def voice_state(self):
        self.calls.append(("voice_state",))
        return dict(self.voice_document)


class FakeSetup:
    def __init__(self):
        self.document = voice("complete", "Family")
        self.calls = []

    def public_state_for(self, configuration):
        self.calls.append(configuration)
        return dict(self.document)


class FakeHealth:
    def __init__(self):
        self.calls = []
        self.error = None

    def health(self, *, pair_id):
        self.calls.append(pair_id)
        if self.error is not None:
            raise self.error
        return {"version": 1, "status": "ok", "pair_id": pair_id}


class DashboardPeerTests(unittest.TestCase):
    def setUp(self):
        self.configuration = configuration()
        self.engine = FakeEngine()
        self.setup = FakeSetup()
        self.health = FakeHealth()
        dashboard.clear_peer_health_cache()
        self.addCleanup(dashboard.clear_peer_health_cache)
        store = SimpleNamespace(load=lambda: self.configuration)
        for name, value in (
            ("pairing_engine", self.engine),
            ("peer_setup", self.setup),
            ("peer_store", store),
            ("peer_client", self.health),
        ):
            patcher = patch.object(dashboard, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def request(self, method, path, fields=None, headers=None):
        body = urlencode(fields or {}).encode() if fields is not None else b""
        handler = dashboard.Handler.__new__(dashboard.Handler)
        handler.path = path
        handler.headers = {
            "Content-Length": str(len(body)),
            "Content-Type": "application/x-www-form-urlencoded",
            "Host": "button-box.local",
            "Origin": ORIGIN,
            **(headers or {}),
        }
        handler.client_address = ("192.168.1.20", 12345)
        handler.local_host = "button-box.local"
        handler.tailscale_host = None
        handler.rfile = io.BytesIO(body)
        responses = []
        handler._send = lambda code, data, ctype="application/json": responses.append(
            (code, json.loads(data))
        )
        getattr(handler, f"do_{method}")()
        return responses[0]

    def test_runtime_peer_health_is_sanitized_cached_and_pair_scoped(self):
        with patch.object(dashboard.time, "monotonic", return_value=100), patch.object(
            dashboard, "runtime_running", return_value=True
        ), patch.object(dashboard, "read_box_id", return_value="BOX-42"):
            first = self.request("GET", "/api/state")
            second = self.request("GET", "/api/state")

        self.assertEqual(first[0], 200)
        self.assertEqual(first, second)
        self.assertEqual(self.health.calls, [PAIR_ID])
        self.assertEqual(self.setup.calls, [self.configuration, self.configuration])
        state = first[1]
        self.assertEqual(
            set(state), {"mode", "phase", "product", "box_id", "setup", "health"}
        )
        self.assertEqual(set(state["setup"]), {"wifi", "peer", "voice_test"})
        self.assertEqual(
            set(state["health"]),
            {"wifi", "network_name", "peer", "runtime", "software_version"},
        )
        self.assertEqual(state["setup"]["peer"], "complete")
        self.assertEqual(state["setup"]["voice_test"], "complete")
        self.assertEqual(state["health"]["peer"], "reachable")
        rendered = json.dumps(state)
        for private in (
            PAIR_ID,
            LOCAL_DEVICE,
            PEER_DEVICE,
            MESSAGE_ID,
            SECRET,
            "local-node",
            "peer-node",
            "100.64.0.1",
            "100.64.0.2",
            "private.wav",
        ):
            self.assertNotIn(private, rendered)

        self.health.error = RuntimeError("raw network error must stay private")
        with patch.object(dashboard.time, "monotonic", return_value=106), patch.object(
            dashboard, "runtime_running", return_value=True
        ):
            degraded = self.request("GET", "/api/state")
            repeated = self.request("GET", "/api/state")
        self.assertEqual(degraded[1]["health"]["peer"], "degraded")
        self.assertEqual(repeated[1]["health"]["peer"], "degraded")
        self.assertEqual(self.health.calls, [PAIR_ID, PAIR_ID])
        self.assertNotIn("raw network error", json.dumps(degraded))

    def test_unpaired_and_stale_voice_states_have_no_old_proof(self):
        self.configuration = None
        self.engine.document = pairing("unpaired")
        code, payload = self.request("GET", "/api/peer")
        self.assertEqual(code, 200)
        self.assertEqual(payload["peer"], {"status": "unpaired", "peer_label": None})
        self.assertEqual(payload["voice_test"], dashboard.empty_voice_state())
        self.assertEqual(payload["health"], {"peer": "unpaired"})
        self.assertEqual(self.health.calls, [])

        self.configuration = configuration()
        self.setup.document = voice("unpaired")
        code, stale = self.request("GET", "/api/peer")
        self.assertEqual(code, 200)
        self.assertEqual(stale["peer"]["status"], "paired")
        self.assertEqual(stale["voice_test"], dashboard.empty_voice_state())
        self.assertEqual(self.setup.calls[-1], self.configuration)

    def test_offer_phrase_is_only_in_direct_start_response(self):
        self.configuration = None
        self.engine.document = pairing("offer")
        code, state = self.request("GET", "/api/peer")
        self.assertEqual(code, 200)
        self.assertEqual(state["peer"], {"status": "offer", "offer_id": OFFER_ID, "peer_label": None})
        self.assertNotIn(PHRASE, json.dumps(state))
        self.assertNotIn("pairing_phrase", state["peer"])

        code, started = self.request("POST", "/peer/offer/start", {})
        self.assertEqual(code, 200)
        self.assertEqual(
            started,
            {"status": "offer", "offer_id": OFFER_ID, "peer_label": None, "pairing_phrase": PHRASE},
        )
        self.assertNotIn(PAIR_ID, json.dumps(started))
        code, ordinary = self.request("GET", "/api/peer")
        self.assertEqual(code, 200)
        self.assertNotIn(PHRASE, json.dumps(ordinary))

    def test_pairing_mutations_are_sanitized_and_require_same_origin(self):
        paths = {
            "/peer/offer/start": {},
            "/peer/offer/cancel": {},
            "/peer/join": {"phrase": PHRASE},
            "/peer/unpair": {},
            "/peer/voice-test": {},
        }
        for path, fields in paths.items():
            with self.subTest(path=path, origin="cross-site"):
                before = list(self.engine.calls)
                code, payload = self.request(
                    "POST", path, fields, headers={"Origin": "http://attacker.invalid"}
                )
                self.assertEqual(code, 403)
                self.assertEqual(payload["error"], "cross-site request rejected")
                self.assertEqual(self.engine.calls, before)

        code, joined = self.request("POST", "/peer/join", {"phrase": PHRASE})
        self.assertEqual(code, 200)
        self.assertEqual(joined, {"status": "paired", "peer_label": "Family"})
        self.assertIn(("join", PHRASE), self.engine.calls)

        code, rejected = self.request(
            "POST", "/peer/unpair", {"pair_id": PAIR_ID}
        )
        self.assertEqual(code, 400)
        self.assertFalse(any(call[0] == "unpair" for call in self.engine.calls))

        _code, current = self.request("GET", "/api/peer")
        token = current["unpair_token"]
        code, unpaired = self.request("POST", "/peer/unpair", {"token": token})
        self.assertEqual(code, 200)
        self.assertEqual(unpaired, {"status": "unpaired", "peer_label": None})
        self.assertIn(("unpair", PAIR_ID), self.engine.calls)

        self.configuration = {**configuration(), "pair_id": "66" * 16}
        self.engine.document = pairing("paired", "Family")
        code, stale = self.request("POST", "/peer/unpair", {"token": token})
        self.assertEqual(code, 409)
        self.assertEqual(stale["error"], "Peer pairing cannot be updated now")

        self.engine.voice_document = voice("testing", "Family")
        code, tested = self.request("POST", "/peer/voice-test", {})
        self.assertEqual(code, 200)
        self.assertEqual(tested["status"], "testing")
        self.assertEqual(
            tested["proof"], {"received": False, "played": False, "replied": False}
        )
        self.assertNotIn(MESSAGE_ID, json.dumps(tested))

    def test_legacy_and_completion_routes_are_not_registered(self):
        routes = (
            "/api/whatsapp",
            "/api/recipients",
            "/api/contacts",
            "/api/listeners",
            "/api/nfc-runtime",
            "/api/wacli-receipt",
            "/whatsapp/pair/start",
            "/whatsapp/pair/cancel",
            "/whatsapp/unlink",
            "/recipients/select",
            "/recipients/add-number",
            "/nfc/enroll",
            "/nfc/cancel-runtime",
            "/peer/complete",
        )
        for route in routes:
            for method in ("GET", "POST"):
                with self.subTest(route=route, method=method):
                    code, _payload = self.request(method, route, {})
                    self.assertEqual(code, 404)


class PeerReceiptObservabilityTests(unittest.TestCase):
    def test_replay_correlation_uses_original_id_not_an_older_generation(self):
        old_pair = "66" * 16
        reply_id = "77" * 16
        events = [
            {"type": "received", "ts": 50, "protocol": "p2p-v1", "pair_id": old_pair, "origin_device": "88" * 16, "message_id": "99" * 16, "file": "old.wav"},
            {"type": "received", "ts": 100, "protocol": "p2p-v1", "pair_id": PAIR_ID, "origin_device": PEER_DEVICE, "message_id": MESSAGE_ID, "file": "original.wav"},
            {"type": "guided_session_started", "ts": 110, "session_id": "replay-session", "flow": "reply", "source_file": "3000-replay-new.wav"},
            {"type": "guided_inbound_played", "ts": 111, "session_id": "replay-session"},
            {"type": "guided_approved", "ts": 112, "session_id": "replay-session", "flow": "reply", "message_id": reply_id},
            {"type": "sent", "ts": 113, "pair_id": PAIR_ID, "target": PEER_DEVICE, "message_id": reply_id},
            {"type": "listen_receipt", "ts": 114, "pair_id": PAIR_ID, "message_id": reply_id, "listener": "Family"},
        ]
        result = dashboard.build_guided_observability(
            events,
            configuration(),
            now=200,
            replay_history={"3000-replay-new.wav": MESSAGE_ID},
        )
        interaction = result["interactions"][0]
        self.assertEqual(interaction["outcome"], "delivered")
        self.assertEqual(interaction["chat"], "Family")
        self.assertEqual(interaction["listeners"], ["Family"])
        self.assertEqual(interaction["source_confidence"], "exact")

    def test_receipt_event_is_deduplicated_and_correlated_by_message_id(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            config = configuration()
            receipts = PeerReceiptStore(directory)
            self.assertTrue(receipts.track_sent(config, MESSAGE_ID, sent_at=100))
            events = []
            application = PeerApplication(
                store=SimpleNamespace(load=lambda: config),
                inbox=object(),
                receipts=receipts,
                fallback_clip="fallback.wav",
                event_sink=events.append,
            )
            receipt = {
                "version": 1,
                "pair_id": PAIR_ID,
                "origin_device": PEER_DEVICE,
                "recipient_device": LOCAL_DEVICE,
                "message_id": MESSAGE_ID,
                "played_at": 200,
            }
            body = encode_receipt(receipt)
            first = application.dispatch(
                "POST", "/v1/receipts/played", "application/json", body, config
            )
            second = application.dispatch(
                "POST", "/v1/receipts/played", "application/json", body, config
            )

            self.assertEqual(first, second)
            self.assertEqual(receipts.pending_count(), 1)
            self.assertEqual(
                events,
                [
                    {
                        "type": "listen_receipt",
                        "listener": "Family",
                        "pair_id": PAIR_ID,
                        "message_id": MESSAGE_ID,
                        "ts": 200,
                    }
                ],
            )

            guided = [
                {
                    "type": "guided_session_started",
                    "ts": 100,
                    "session_id": "private-session",
                    "flow": "standalone",
                },
                {
                    "type": "guided_approved",
                    "ts": 110,
                    "session_id": "private-session",
                    "message_id": MESSAGE_ID,
                },
                {
                    "type": "sent",
                    "ts": 120,
                    "pair_id": PAIR_ID,
                    "target": PEER_DEVICE,
                    "message_id": MESSAGE_ID,
                },
                *events,
            ]
            result = dashboard.build_guided_observability(guided, config, now=300)
            interaction = result["interactions"][0]
            self.assertEqual(interaction["outcome"], "delivered")
            self.assertEqual(interaction["listeners"], ["Family"])
            rendered = json.dumps(result)
            for private in (PAIR_ID, PEER_DEVICE, MESSAGE_ID, "private-session"):
                self.assertNotIn(private, rendered)


if __name__ == "__main__":
    unittest.main()
