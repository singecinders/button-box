import base64
import http.client
import json
import tempfile
import unittest
from pathlib import Path

from messagebox.onboarding.peer import (
    PairingEngine,
    PairingError,
    TailscaleInspector,
    _OfferServer,
    parse_pairing_phrase,
)
from messagebox.onboarding.peer_setup import PeerSetup
from messagebox.peer_config import PeerStore


NODE_A = {"id": "node-a", "address": "100.64.0.1"}
NODE_B = {"id": "node-b", "address": "100.64.0.2"}
NODE_C = {"id": "node-c", "address": "100.64.0.3"}


class Clock:
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FakeInspector:
    def __init__(self, local):
        self.local = local
        self.nodes = {node["address"]: node for node in (NODE_A, NODE_B, NODE_C)}
        self.remote_calls = []

    def local_node(self):
        return dict(self.local)

    def remote_node(self, address):
        self.remote_calls.append(address)
        try:
            return dict(self.nodes[address])
        except KeyError as exc:
            raise PairingError("tailscale_identity_mismatch") from exc


def loopback_server(address, engine):
    return _OfferServer(("127.0.0.1", address[1]), engine)


def loopback_connection(host, port, *, timeout, source_address):
    return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)


def changed_phrase(phrase, **changes):
    body = phrase[5:]
    document = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    document.update(changes)
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "BBP1." + base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")


class FixedPeerPairingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.engines = []

    def tearDown(self):
        for engine in self.engines:
            try:
                engine.cancel()
            except PairingError:
                engine._stop_offer_server()
        self.temporary.cleanup()

    def engine(self, name, local, *, clock=None, source=None):
        root = self.root / name
        setup = PeerSetup(
            state_path=root / "peer-onboarding.json",
            events_path=root / "events.jsonl",
            voice_request_path=root / "voice-request.json",
            clock=clock or Clock(),
        )
        selected_source = source or local["address"]
        engine = PairingEngine(
            pairing_root=root / "pairing",
            store=PeerStore(root / "peer.json"),
            peer_setup=setup,
            inspector=FakeInspector(local),
            clock=clock or Clock(),
            label=f"{name}'s box",
            port=0,
            offer_ttl=30,
            request_timeout=2,
            connection_factory=loopback_connection,
            server_factory=loopback_server,
            source_resolver=lambda client: selected_source,
        )
        self.engines.append(engine)
        return engine

    def pair(self):
        a = self.engine("a", NODE_A, source=NODE_B["address"])
        b = self.engine("b", NODE_B)
        phrase = a.start_offer()["pairing_phrase"]
        return a, b, phrase

    def test_offer_join_confirm_durable_configs_and_public_sanitization(self):
        a, b, phrase = self.pair()
        parsed = parse_pairing_phrase(phrase)
        self.assertEqual(parsed["address"], NODE_A["address"])
        self.assertEqual(parsed["node_id"], NODE_A["id"])
        self.assertEqual(len(parsed["code"]), 64)

        result = b.join(phrase)

        self.assertEqual(result, {"status": "paired", "pairing_phrase": None, "peer_label": "a's box"})
        self.assertEqual(a.status(), {"status": "paired", "pairing_phrase": None, "peer_label": "b's box"})
        configuration_a = a.store.load()
        configuration_b = b.store.load()
        self.assertEqual(configuration_a["pair_id"], configuration_b["pair_id"])
        self.assertEqual(configuration_a["secret"], configuration_b["secret"])
        self.assertEqual(len(configuration_a["secret"]), 64)
        self.assertEqual(configuration_a["local_device"], configuration_b["peer_device"])
        self.assertEqual(configuration_a["peer_device"], configuration_b["local_device"])
        self.assertEqual(a.voice_state()["status"], "testing")
        self.assertEqual(b.voice_state()["status"], "testing")
        for public in (a.status(), b.status(), a.voice_state(), b.voice_state(), a.activity_state()):
            rendered = json.dumps(public)
            self.assertNotIn(configuration_a["secret"], rendered)
            self.assertNotIn(configuration_a["pair_id"], rendered)
            self.assertNotIn(configuration_a["local_device"], rendered)
            self.assertNotIn(NODE_A["address"], rendered)
            self.assertNotIn(NODE_A["id"], rendered)

        self.assertEqual(b.join(phrase), result)
        with self.assertRaisesRegex(PairingError, "wrong_pairing_generation"):
            a.unpair("99" * 16)
        self.assertEqual(a.unpair(configuration_a["pair_id"])["status"], "unpaired")
        self.assertIsNone(a.store.load())
        self.assertEqual(a.voice_state()["status"], "unpaired")
        self.assertEqual(b.unpair(configuration_b["pair_id"])["status"], "unpaired")
        self.assertEqual(b.voice_state()["status"], "unpaired")

    def test_lost_join_response_retries_same_pending_exchange(self):
        a, b, phrase = self.pair()
        original = b._request
        calls = []

        def lose_first_join(parsed, path, document, local):
            response = original(parsed, path, document, local)
            calls.append(path)
            if path == "/v1/pair/join" and calls.count(path) == 1:
                raise PairingError("pairing_unreachable")
            return response

        b._request = lose_first_join
        with self.assertRaisesRegex(PairingError, "pairing_unreachable"):
            b.join(phrase)
        pending = a._load_state()["offer"]["pending"]
        self.assertIsNotNone(pending)
        self.assertIsNone(b.store.load())

        self.assertEqual(b.join(phrase)["status"], "paired")
        self.assertEqual(a.status()["status"], "paired")
        self.assertEqual(a._load_state()["offer"]["pending"], pending)
        self.assertEqual(calls.count("/v1/pair/join"), 2)
        self.assertEqual(calls.count("/v1/pair/confirm"), 1)

    def test_lost_confirm_response_retries_after_both_durable_saves(self):
        a, b, phrase = self.pair()
        original = b._request
        lost = [True]

        def lose_first_confirm(parsed, path, document, local):
            response = original(parsed, path, document, local)
            if path == "/v1/pair/confirm" and lost[0]:
                lost[0] = False
                raise PairingError("pairing_unreachable")
            return response

        b._request = lose_first_confirm
        with self.assertRaisesRegex(PairingError, "pairing_unreachable"):
            b.join(phrase)
        self.assertEqual(a.status()["status"], "paired")
        self.assertEqual(b.status()["status"], "unpaired")
        self.assertIsNotNone(b.store.load())
        self.assertEqual(b.voice_state()["status"], "unpaired")

        self.assertEqual(b.join(phrase)["status"], "paired")
        self.assertEqual(b.voice_state()["status"], "testing")
        self.assertEqual(a.voice_state()["status"], "testing")

    def test_wrong_code_source_self_and_third_box_are_rejected(self):
        a, b, phrase = self.pair()
        parsed = parse_pairing_phrase(phrase)
        wrong_code = changed_phrase(phrase, code="00" * 32)
        with self.assertRaisesRegex(PairingError, "pairing_rejected"):
            b.join(wrong_code)
        self.assertIsNone(a._load_state()["offer"]["pending"])
        self.assertIsNone(b.store.load())
        b.cancel()

        a.source_resolver = lambda client: NODE_C["address"]
        with self.assertRaisesRegex(PairingError, "wrong_source|tailscale_identity_mismatch"):
            b.join(phrase)
        self.assertIsNone(a.store.load())
        b.cancel()
        a.source_resolver = lambda client: NODE_B["address"]

        own = self.engine("own", NODE_A)
        with self.assertRaisesRegex(PairingError, "self_pairing_rejected"):
            own.join(phrase)

        self.assertEqual(b.join(phrase)["status"], "paired")
        c = self.engine("c", NODE_C)
        request = {
            "version": 1,
            "pair_id": parsed["pair_id"],
            "code": parsed["code"],
            "device": "77" * 16,
            "node": NODE_C,
            "label": "c's box",
        }
        with self.assertRaisesRegex(PairingError, "third_party_rejected"):
            a._accept_join(request, NODE_C["address"])
        self.assertEqual(c.status()["status"], "unpaired")

    def test_cancel_expiry_and_invalid_phrase_never_become_ready(self):
        clock = Clock()
        a = self.engine("a", NODE_A, clock=clock, source=NODE_B["address"])
        b = self.engine("b", NODE_B, clock=clock)
        phrase = a.start_offer()["pairing_phrase"]
        self.assertEqual(a.cancel()["status"], "unpaired")
        self.assertIsNone(a.store.load())
        with self.assertRaises(PairingError):
            b.join(phrase)
        b.cancel()

        phrase = a.start_offer()["pairing_phrase"]
        clock.advance(31)
        self.assertEqual(a.status()["status"], "unpaired")
        self.assertIsNone(a.store.load())
        with self.assertRaisesRegex(PairingError, "offer_expired"):
            b.join(phrase)
        for invalid in ("", "BBP1.not-json", phrase + "=", changed_phrase(phrase, address="192.0.2.1")):
            with self.subTest(invalid=invalid[:20]), self.assertRaises(PairingError):
                parse_pairing_phrase(invalid, now=1)

    def test_new_engine_recovers_saved_pair_and_provisional_join_without_false_ready(self):
        a, b, phrase = self.pair()
        original = b._request

        def lose_confirm(parsed, path, document, local):
            response = original(parsed, path, document, local)
            if path == "/v1/pair/confirm":
                raise PairingError("pairing_unreachable")
            return response

        b._request = lose_confirm
        with self.assertRaises(PairingError):
            b.join(phrase)
        b._request = original
        a._stop_offer_server()
        recovered_a = self.engine("a", NODE_A, source=NODE_B["address"])
        self.assertEqual(recovered_a.status()["status"], "paired")
        self.assertEqual(recovered_a.voice_state()["status"], "testing")

        recovered_b = self.engine("b", NODE_B)
        self.assertEqual(recovered_b.status()["status"], "unpaired")
        self.assertEqual(recovered_b.join(phrase)["status"], "paired")


class TailscaleInspectorTests(unittest.TestCase):
    def test_status_and_whois_json_return_literal_nodes(self):
        calls = []

        def run(arguments, **kwargs):
            calls.append(arguments)
            if arguments[1] == "status":
                output = {"Self": {"ID": 123, "TailscaleIPs": [NODE_A["address"]]}}
            else:
                output = {"Node": {"StableID": "node-b", "TailscaleIPs": [NODE_B["address"]]}}
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(output)})()

        inspector = TailscaleInspector(run=run)
        self.assertEqual(inspector.local_node(), {"id": "123", "address": NODE_A["address"]})
        self.assertEqual(inspector.verify_remote(NODE_B["address"], expected_id="node-b"), NODE_B)
        self.assertEqual(calls[0][:2], ["tailscale", "status"])
        self.assertEqual(calls[1][:3], ["tailscale", "whois", "--json"])

    def test_real_whois_addresses_and_stable_id_match_status_identity(self):
        def run(arguments, **kwargs):
            if arguments[1] == "status":
                output = {
                    "Self": {
                        "ID": "nStableA",
                        "NodeID": 123456,
                        "TailscaleIPs": [NODE_A["address"]],
                    }
                }
            else:
                output = {
                    "Node": {
                        "ID": 123456,
                        "StableID": "nStableA",
                        "Addresses": [NODE_A["address"] + "/32"],
                    }
                }
            return type("Result", (), {"returncode": 0, "stdout": json.dumps(output)})()

        inspector = TailscaleInspector(run=run)
        local = inspector.local_node()
        remote = inspector.remote_node(NODE_A["address"])
        self.assertEqual(local, remote)

    def test_subprocess_output_and_failures_are_sanitized(self):
        secret = "private-command-output"

        def failed(arguments, **kwargs):
            return type("Result", (), {"returncode": 1, "stdout": secret})()

        inspector = TailscaleInspector(run=failed)
        with self.assertRaises(PairingError) as caught:
            inspector.local_node()
        self.assertEqual(str(caught.exception), "tailscale_unavailable")
        self.assertNotIn(secret, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
