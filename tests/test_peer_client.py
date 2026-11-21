import json
import tempfile
import unittest
from pathlib import Path

from messagebox.peer_client import PeerClient, PeerRejected, PeerUnavailable
from messagebox.peer_protocol import (
    acceptance,
    decode_message,
    receipt_acceptance,
)
from test_peer_inbox import LOCAL_DEVICE, MESSAGE_ID, PAIR_ID, PEER_DEVICE, SECRET, configuration


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self.body = json.dumps(payload).encode("utf-8")

    def read(self, limit):
        return self.body[:limit]

    def getheader(self, name, default=None):
        if name.lower() == "content-type":
            return "application/json; charset=utf-8"
        return default


class FakeConnection:
    factory = None

    def __init__(self, host, port, **kwargs):
        self.host = host
        self.port = port
        self.kwargs = kwargs
        self.requests = []
        self.closed = False
        self.factory.instances.append(self)

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return self.factory.handler(self.requests[-1], self)

    def close(self):
        self.closed = True


class StaticStore:
    def __init__(self, document):
        self.document = document

    def load(self):
        return self.document


class PeerClientTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.audio = Path(self.temporary.name) / "audio.ogg"
        self.audio.write_bytes(b"OggS-test-audio")
        self.config = configuration()
        FakeConnection.factory = self
        self.instances = []
        self.handler = lambda request, connection: FakeResponse(500, {"error": "unset"})

    def tearDown(self):
        self.temporary.cleanup()

    def client(self):
        return PeerClient(StaticStore(self.config), connection_factory=FakeConnection)

    def send_voice(self, client=None):
        return (client or self.client()).send_voice(
            pair_id=PAIR_ID,
            message_id=MESSAGE_ID,
            recipient_device=PEER_DEVICE,
            reply_to=None,
            created_at=100,
            duration=1,
            audio_path=self.audio,
        )

    def test_voice_uses_literal_tailnet_route_source_and_exact_ack(self):
        def respond(request, connection):
            method, path, body, headers = request
            self.assertEqual((method, path), ("POST", "/v1/messages"))
            metadata, audio = decode_message(body)
            self.assertEqual(audio, b"OggS-test-audio")
            self.assertEqual(metadata["origin_device"], LOCAL_DEVICE)
            self.assertEqual(metadata["recipient_device"], PEER_DEVICE)
            self.assertEqual(headers["Authorization"], f"Bearer {SECRET}")
            return FakeResponse(200, acceptance(metadata))

        self.handler = respond
        ack = self.send_voice()
        self.assertEqual(ack["message_id"], MESSAGE_ID)
        connection = self.instances[0]
        self.assertEqual(connection.host, "100.64.0.2")
        self.assertEqual(connection.kwargs["source_address"], ("100.64.0.1", 0))
        self.assertEqual(connection.kwargs["timeout"], 150)
        self.assertTrue(connection.closed)

    def test_stale_generation_wrong_recipient_and_invalid_ack_do_not_send(self):
        with self.assertRaises(PeerRejected):
            self.client().send_voice(
                pair_id="66" * 16,
                message_id=MESSAGE_ID,
                recipient_device=PEER_DEVICE,
                reply_to=None,
                created_at=100,
                duration=1,
                audio_path=self.audio,
            )
        with self.assertRaises(PeerRejected):
            self.client().send_voice(
                pair_id=PAIR_ID,
                message_id=MESSAGE_ID,
                recipient_device=LOCAL_DEVICE,
                reply_to=None,
                created_at=100,
                duration=1,
                audio_path=self.audio,
            )
        self.assertEqual(self.instances, [])
        self.handler = lambda request, connection: FakeResponse(200, {"status": "accepted"})
        with self.assertRaises(PeerRejected):
            self.send_voice()

    def test_network_http_and_ack_failures_have_safe_retry_classification(self):
        for status in (500, 503, 408, 429, 302):
            with self.subTest(status=status):
                self.handler = lambda request, connection, status=status: FakeResponse(
                    status, {"error": "temporarily_unavailable"}
                )
                with self.assertRaises(PeerUnavailable):
                    self.send_voice()
        self.handler = lambda request, connection: FakeResponse(
            422, {"error": "invalid_media", "private": "not returned"}
        )
        with self.assertRaises(PeerRejected) as rejected:
            self.send_voice()
        self.assertEqual(str(rejected.exception), "invalid_media")
        self.assertNotIn("not returned", str(rejected.exception))

        def unavailable(*args, **kwargs):
            raise OSError("private network details")

        self.handler = unavailable
        with self.assertRaises(PeerUnavailable) as error:
            self.send_voice()
        self.assertNotIn("private network details", str(error.exception))

    def test_receipt_and_health_validate_exact_response_contract(self):
        document = {
            "version": 1,
            "pair_id": PAIR_ID,
            "origin_device": LOCAL_DEVICE,
            "recipient_device": PEER_DEVICE,
            "message_id": MESSAGE_ID,
            "played_at": 200,
        }

        def respond(request, connection):
            if request[1] == "/v1/receipts/played":
                self.assertEqual(request[3]["Content-Type"], "application/json")
                return FakeResponse(200, receipt_acceptance(document))
            return FakeResponse(
                200, {"version": 1, "status": "ok", "pair_id": PAIR_ID}
            )

        self.handler = respond
        client = self.client()
        self.assertEqual(client.send_played(document)["message_id"], MESSAGE_ID)
        self.assertEqual(client.health(pair_id=PAIR_ID)["status"], "ok")
        self.assertEqual(len(self.instances), 2)
        self.assertEqual(self.instances[1].kwargs["timeout"], 10)


if __name__ == "__main__":
    unittest.main()
