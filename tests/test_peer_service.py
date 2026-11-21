import http.client
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from messagebox.peer_config import PeerStore
from messagebox.peer_protocol import (
    MAX_MESSAGE_BYTES,
    MESSAGE_CONTENT_TYPE,
    acceptance,
    encode_message,
    encode_receipt,
    message_metadata,
)
from messagebox.peer_receipts import PeerReceiptStore
from messagebox.peer_service import PeerApplication, PeerHTTPServer
from test_peer_inbox import FakeMedia, LOCAL_DEVICE, MESSAGE_ID, PAIR_ID, PEER_DEVICE, SECRET
from messagebox.peer_inbox import PeerInbox


def configuration():
    # This service is box B. Box A is its sole peer.
    return {
        "version": 1,
        "revision": 1,
        "pair_id": PAIR_ID,
        "local_device": PEER_DEVICE,
        "peer_device": LOCAL_DEVICE,
        "local_node": {"id": "node-b", "address": "100.64.0.2"},
        "peer_node": {"id": "node-a", "address": "100.64.0.1"},
        "peer_label": "Box A",
        "secret": SECRET,
        "paired_at": 1,
    }


def voice(audio=b"OggS-test-audio", **changes):
    document = message_metadata(
        pair_id=PAIR_ID,
        origin_device=LOCAL_DEVICE,
        recipient_device=PEER_DEVICE,
        message_id=MESSAGE_ID,
        reply_to=None,
        created_at=100,
        duration=1,
        audio=audio,
    )
    document.update(changes)
    return document


def receipt(**changes):
    document = {
        "version": 1,
        "pair_id": PAIR_ID,
        "origin_device": LOCAL_DEVICE,
        "recipient_device": PEER_DEVICE,
        "message_id": MESSAGE_ID,
        "played_at": 200,
    }
    document.update(changes)
    return document


class PeerServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.config = configuration()
        self.store = PeerStore(root / "peer.json")
        self.store.create(self.config)
        self.inbox = PeerInbox(root / "queue", root / "inbox", run=FakeMedia())
        self.receipts = PeerReceiptStore(root / "receipts")
        application = PeerApplication(
            store=self.store,
            inbox=self.inbox,
            receipts=self.receipts,
            fallback_clip="fallback.wav",
        )
        self.remote = "100.64.0.1"
        self.server = PeerHTTPServer(
            ("127.0.0.1", 0),
            application,
            source_resolver=lambda client: self.remote,
            max_workers=6,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temporary.cleanup()

    def request(self, method, path, body=None, content_type=None, authorization=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Connection": "close"}
        if authorization:
            headers["Authorization"] = f"Bearer {SECRET}"
        if content_type:
            headers["Content-Type"] = content_type
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            return response.status, payload
        finally:
            connection.close()

    def test_message_concurrent_duplicates_create_one_playable_item(self):
        document = voice()
        body = encode_message(document, b"OggS-test-audio")

        def send(_):
            return self.request("POST", "/v1/messages", body, MESSAGE_CONTENT_TYPE)

        with ThreadPoolExecutor(max_workers=6) as executor:
            results = list(executor.map(send, range(6)))
        self.assertEqual(results, [(200, acceptance(document))] * 6)
        self.assertEqual(len(list((Path(self.temporary.name) / "queue").glob("*.wav"))), 1)

    def test_authentication_source_and_envelope_fail_closed(self):
        self.remote = "100.64.0.3"
        status, payload = self.request("GET", "/v1/health")
        self.assertEqual((status, payload), (403, {"error": "unauthorized"}))
        self.remote = "100.64.0.1"
        status, payload = self.request("GET", "/v1/health", authorization=False)
        self.assertEqual((status, payload), (403, {"error": "unauthorized"}))
        document = voice(origin_device="66" * 16)
        body = encode_message(document, b"OggS-test-audio")
        status, payload = self.request("POST", "/v1/messages", body, MESSAGE_CONTENT_TYPE)
        self.assertEqual((status, payload), (403, {"error": "invalid_request"}))
        self.assertEqual(list((Path(self.temporary.name) / "queue").glob("*.wav")), [])

    def test_health_is_authenticated_and_contains_no_network_or_secret_material(self):
        status, payload = self.request("GET", "/v1/health")
        self.assertEqual(status, 200)
        serialized = json.dumps(payload)
        self.assertNotIn(SECRET, serialized)
        self.assertNotIn("100.64", serialized)
        self.assertNotIn("node-a", serialized)
        self.assertEqual(payload["pair_id"], PAIR_ID)

    def test_played_receipt_is_durable_and_idempotent(self):
        self.assertTrue(self.receipts.track_sent(self.config, MESSAGE_ID, sent_at=100))
        body = encode_receipt(receipt())
        first = self.request("POST", "/v1/receipts/played", body, "application/json")
        second = self.request("POST", "/v1/receipts/played", body, "application/json")
        self.assertEqual(first[0], 200)
        self.assertEqual(second, first)
        self.assertEqual(self.receipts.pending_count(), 1)
        unknown = encode_receipt(receipt(message_id="66" * 16))
        status, payload = self.request("POST", "/v1/receipts/played", unknown, "application/json")
        self.assertEqual((status, payload), (404, {"error": "unknown_receipt"}))

    def test_oversized_body_is_rejected_before_reading(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.putrequest("POST", "/v1/messages")
            connection.putheader("Authorization", f"Bearer {SECRET}")
            connection.putheader("Content-Type", MESSAGE_CONTENT_TYPE)
            connection.putheader("Content-Length", str(MAX_MESSAGE_BYTES + 1))
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 413)
            self.assertEqual(json.loads(response.read()), {"error": "request_too_large"})
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
