import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from messagebox.onboarding.app import create_app
from messagebox.onboarding.peer import PairingError
from messagebox.onboarding.state import PEER_PROOFS, PROOFS, StateStore
from messagebox.settings import SettingsStore


HOST = "message-box-A7K2.local"
ORIGIN = f"http://{HOST}"
PHRASE = "BBP1.private-offer-material"
OFFER_ID = "ab" * 32


class FakeAdapter:
    def scan_networks(self):
        return []

    def connect_once(self, ssid, password):
        pass

    def delete_active_connection_once(self):
        pass


class FakePeer:
    def __init__(self):
        self.peer_document = self.unpaired()
        self.voice_document = self.voice("unpaired")
        self.activity = {
            "cards": {"sent_total": 0, "recv_total": 0, "plays": 0, "rings": 0},
            "interactions": [],
            "queue": [],
            "recently_played": [],
            "hold": [],
            "trash": [],
        }
        self.calls = []
        self.errors = {}

    @staticmethod
    def unpaired():
        return {
            "status": "unpaired",
            "pairing_phrase": None,
            "peer_label": None,
            "pair_id": "11" * 16,
            "local_node": {"id": "private-node", "address": "100.64.0.1"},
            "secret": "22" * 32,
        }

    @staticmethod
    def paired():
        return {
            "status": "paired",
            "pairing_phrase": None,
            "peer_label": "Alex's box",
            "pair_id": "33" * 16,
            "peer_device": "44" * 16,
            "peer_node": {"id": "private-peer", "address": "100.64.0.2"},
            "secret": "55" * 32,
        }

    @staticmethod
    def voice(status):
        paired = status != "unpaired"
        complete = status == "complete"
        return {
            "status": status,
            "peer_label": "Alex's box" if paired else None,
            "proof": {
                "received": complete,
                "played": complete,
                "replied": complete,
                "message_id": "66" * 16,
                "received_file": "private.wav",
            },
            "pair_id": "77" * 16,
        }

    def _call(self, name):
        self.calls.append((name,))
        error = self.errors.get(name)
        if error is not None:
            raise error

    def status(self):
        self._call("status")
        return copy.deepcopy(self.peer_document)

    def start_offer(self):
        self._call("start_offer")
        self.peer_document = {
            "status": "offer",
            "pairing_phrase": PHRASE,
            "offer_id": OFFER_ID,
            "peer_label": None,
            "pair_id": "88" * 16,
            "local_device": "99" * 16,
            "local_node": {"id": "private-node", "address": "100.64.0.1"},
            "code": "aa" * 32,
        }
        return copy.deepcopy(self.peer_document)

    def join(self, phrase):
        self.calls.append(("join", phrase))
        error = self.errors.get("join")
        if error is not None:
            raise error
        self.peer_document = self.paired()
        self.voice_document = self.voice("testing")
        return copy.deepcopy(self.peer_document)

    def cancel(self):
        self._call("cancel")
        self.peer_document = self.unpaired()
        return copy.deepcopy(self.peer_document)

    def unpair(self, *args):
        self.calls.append(("unpair", *args))
        error = self.errors.get("unpair")
        if error is not None:
            raise error
        self.peer_document = self.unpaired()
        self.voice_document = self.voice("unpaired")
        return copy.deepcopy(self.peer_document)

    def voice_state(self):
        self._call("voice_state")
        error = self.errors.get("voice_state")
        if error is not None:
            raise error
        return copy.deepcopy(self.voice_document)

    def activity_state(self):
        self._call("activity_state")
        return copy.deepcopy(self.activity)


class WSGIHarness:
    def __init__(self, application):
        self.application = application

    def request(self, method, path, *, body=b"", content_type="", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": "",
            "SERVER_NAME": "localhost",
            "SERVER_PORT": "80",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "HTTP_HOST": HOST,
            "REMOTE_ADDR": "10.41.0.100",
            "CONTENT_TYPE": content_type,
            "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": io.BytesIO(body),
            "wsgi.url_scheme": "http",
        }
        for name, value in (headers or {}).items():
            environ["HTTP_" + name.upper().replace("-", "_")] = value
        captured = {}

        def start_response(status, response_headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = response_headers

        iterable = self.application(environ, start_response)
        captured["body"] = b"".join(iterable)
        if hasattr(iterable, "close"):
            iterable.close()
        return captured

    def form(self, path, fields=None, *, headers=None):
        return self.request(
            "POST",
            path,
            body=urlencode(fields or {}),
            content_type="application/x-www-form-urlencoded",
            headers=headers,
        )


def document(response):
    return json.loads(response["body"])


class PeerOnboardingAPITests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.peer = FakePeer()
        self.completion_calls = []
        self.store = StateStore(self.root / "state.json", clock=lambda: 1000.0)
        self.store.initialize()
        self.make_peer_pending()
        self.client = self.make_client()

    def tearDown(self):
        self.temporary.cleanup()

    def make_peer_pending(self):
        state = self.store.begin_connect("Home")
        self.store.mark_associated(state["generation"])
        self.store.record_connectivity_result(PROOFS)

    def make_client(self, *, mode="HOME", store=None):
        settings = SettingsStore(self.root / "settings.json", environ={"TZ": "UTC"})
        application = create_app(
            mode=mode,
            config={"device_id": "A7K2"},
            state_store=store or self.store,
            adapter=FakeAdapter(),
            peer_client=self.peer,
            caregiver_settings=settings,
            completion_request=lambda: self.completion_calls.append("complete"),
        )
        return WSGIHarness(application)

    def test_state_is_sanitized_and_offer_phrase_is_direct_response_only(self):
        self.peer.peer_document = {
            "status": "offer",
            "pairing_phrase": PHRASE,
            "offer_id": OFFER_ID,
            "peer_label": None,
            "pair_id": "bb" * 16,
            "local_node": {"id": "node-private", "address": "100.64.0.9"},
            "code": "cc" * 32,
        }
        state_response = self.client.request("GET", "/api/state")
        self.assertEqual(state_response["status"], "200 OK")
        state = document(state_response)
        self.assertEqual(
            set(state), {"phase", "safe_error", "mode", "box_id", "setup", "peer", "voice_test"}
        )
        self.assertEqual(set(state["setup"]), {"wifi", "peer", "voice_test"})
        self.assertEqual(state["setup"]["wifi"]["status"], "PEER_PENDING")
        self.assertEqual(state["peer"], state["setup"]["peer"])
        self.assertEqual(state["voice_test"], state["setup"]["voice_test"])
        self.assertNotIn("pairing_phrase", state_response["body"].decode())
        self.assertNotIn(PHRASE, state_response["body"].decode())
        for private in ("bb" * 16, "cc" * 32, "node-private", "100.64.0.9"):
            self.assertNotIn(private, state_response["body"].decode())

        offer_response = self.client.form("/peer/offer/start", headers={"Origin": ORIGIN})
        self.assertEqual(offer_response["status"], "200 OK")
        self.assertEqual(
            document(offer_response),
            {"status": "offer", "offer_id": OFFER_ID, "peer_label": None, "pairing_phrase": PHRASE},
        )
        self.assertNotIn("pair_id", document(offer_response))

        ordinary_response = self.client.request("GET", "/api/state")
        self.assertNotIn(PHRASE, ordinary_response["body"].decode())
        self.assertNotIn("pairing_phrase", ordinary_response["body"].decode())

    def test_paired_status_marks_ready_but_does_not_complete_voice_test(self):
        self.peer.peer_document = self.peer.paired()
        self.peer.voice_document = self.peer.voice("testing")
        response = self.client.request("GET", "/api/state")
        state = document(response)
        self.assertEqual(state["phase"], "PEER_READY")
        self.assertEqual(self.store.load()["phase"], "PEER_READY")
        self.assertEqual(set(self.store.load()["proofs"]), set(PROOFS | PEER_PROOFS))
        self.assertEqual(state["voice_test"]["status"], "testing")
        self.assertEqual(
            state["voice_test"]["proof"],
            {"received": False, "played": False, "replied": False},
        )
        rendered = response["body"].decode()
        for private in ("66" * 16, "77" * 16, "private.wav", "100.64.0.2", "55" * 32):
            self.assertNotIn(private, rendered)

        completed = self.client.form("/peer/complete", headers={"Origin": ORIGIN})
        self.assertEqual(completed["status"], "409 Conflict")
        self.assertEqual(self.completion_calls, [])

    def test_join_unpair_voice_and_complete_gates(self):
        joined = self.client.form(
            "/peer/join", {"phrase": PHRASE}, headers={"Origin": ORIGIN}
        )
        self.assertEqual(joined["status"], "200 OK")
        self.assertIn(("join", PHRASE), self.peer.calls)
        self.assertEqual(self.store.load()["phase"], "PEER_READY")
        self.assertEqual(
            document(joined), {"status": "paired", "peer_label": "Alex's box"}
        )
        self.assertNotIn("pairing_phrase", joined["body"].decode())

        voice = self.client.form("/peer/voice-test", headers={"Origin": ORIGIN})
        self.assertEqual(voice["status"], "200 OK")
        self.assertEqual(document(voice)["status"], "testing")
        self.assertNotIn("message_id", document(voice)["proof"])

        rejected = self.client.form(
            "/peer/unpair", {"pair_id": "11" * 16}, headers={"Origin": ORIGIN}
        )
        self.assertEqual(rejected["status"], "400 Bad Request")
        self.assertFalse(any(call[0] == "unpair" for call in self.peer.calls))

        self.peer.voice_document = self.peer.voice("complete")
        complete = self.client.form("/peer/complete", headers={"Origin": ORIGIN})
        self.assertEqual(complete["status"], "202 Accepted")
        self.assertEqual(self.completion_calls, ["complete"])

        unpaired = self.client.form("/peer/unpair", headers={"Origin": ORIGIN})
        self.assertEqual(unpaired["status"], "200 OK")
        self.assertIn(("unpair",), self.peer.calls)
        self.assertEqual(self.store.load()["phase"], "PEER_PENDING")
        self.assertEqual(
            document(unpaired), {"status": "unpaired", "peer_label": None}
        )

    def test_every_peer_mutation_requires_same_origin(self):
        requests = {
            "/peer/offer/start": {},
            "/peer/offer/cancel": {},
            "/peer/join": {"phrase": PHRASE},
            "/peer/unpair": {},
            "/peer/voice-test": {},
            "/peer/complete": {},
        }
        for path, fields in requests.items():
            with self.subTest(path=path):
                before = list(self.peer.calls)
                response = self.client.form(
                    path, fields, headers={"Origin": "http://attacker.invalid"}
                )
                self.assertEqual(response["status"], "403 Forbidden")
                self.assertEqual(self.peer.calls, before)
                self.assertEqual(self.completion_calls, [])

        response = self.client.form(
            "/peer/join",
            {"phrase": PHRASE},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(response["status"], "403 Forbidden")

    def test_legacy_routes_are_not_registered(self):
        routes = (
            "/api/data",
            "/api/recipients",
            "/api/nfc",
            "/whatsapp/pair/start",
            "/whatsapp/pair/cancel",
            "/whatsapp/unlink",
            "/recipients/select",
            "/recipients/add-number",
            "/nfc/start",
            "/nfc/assign",
            "/onboarding/complete",
        )
        for route in routes:
            for method in ("GET", "POST"):
                with self.subTest(route=route, method=method):
                    response = self.client.request(
                        method, route, headers={"Origin": ORIGIN}
                    )
                    self.assertEqual(response["status"], "404 Not Found")

    def test_activity_uses_peer_projection_and_new_methods_are_bounded(self):
        self.peer.activity["interactions"] = [
            {"ts": 1000, "outcome_label": "Voice message received", "flow": "reply"}
        ]
        response = self.client.request("GET", "/api/activity")
        self.assertEqual(response["status"], "200 OK")
        self.assertEqual(document(response), self.peer.activity)
        self.assertIn(("activity_state",), self.peer.calls)

        wrong_method = self.client.request("GET", "/peer/offer/start")
        self.assertEqual(wrong_method["status"], "405 Method Not Allowed")
        self.assertIn(("Allow", "POST"), wrong_method["headers"])

    def test_pairing_errors_do_not_echo_phrase_network_or_worker_details(self):
        self.peer.errors["join"] = PairingError("invalid_pairing_phrase")
        invalid = self.client.form(
            "/peer/join", {"phrase": PHRASE}, headers={"Origin": ORIGIN}
        )
        self.assertEqual(invalid["status"], "400 Bad Request")
        self.assertNotIn(PHRASE, invalid["body"].decode())
        self.assertNotIn("invalid_pairing_phrase", invalid["body"].decode())

        self.peer.errors["join"] = PairingError("pairing_unreachable")
        unavailable = self.client.form(
            "/peer/join", {"phrase": PHRASE}, headers={"Origin": ORIGIN}
        )
        self.assertEqual(unavailable["status"], "503 Service Unavailable")
        self.assertNotIn("pairing_unreachable", unavailable["body"].decode())
        self.assertLess(len(unavailable["body"]), 300)

        self.peer.errors["status"] = OSError("private socket and node details")
        state = self.client.request("GET", "/api/state")
        self.assertEqual(state["status"], "200 OK")
        self.assertEqual(document(state)["peer"]["status"], "failed")
        self.assertNotIn("private socket", state["body"].decode())


if __name__ == "__main__":
    unittest.main()
