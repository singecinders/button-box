import copy
import hashlib
import json
import struct
import unittest

from messagebox.peer_protocol import (
    MAX_AUDIO_BYTES,
    MESSAGE_CONTENT_TYPE,
    acceptance,
    decode_message,
    decode_receipt,
    encode_message,
    encode_receipt,
    message_metadata,
    valid_authorization,
    validate_acceptance,
    validate_envelope,
    validate_remote_address,
    ProtocolError,
)


LOCAL_DEVICE = "11" * 16
PEER_DEVICE = "22" * 16
PAIR_ID = "33" * 16
SECRET = "44" * 32
CONFIG = {
    "pair_id": PAIR_ID,
    "local_device": LOCAL_DEVICE,
    "peer_device": PEER_DEVICE,
    "local_node": {"id": "node-local", "address": "100.64.0.1"},
    "peer_node": {"id": "node-peer", "address": "100.64.0.2"},
    "secret": SECRET,
}


def metadata(audio=b"OggS-test-audio", **changes):
    document = message_metadata(
        pair_id=PAIR_ID,
        origin_device=PEER_DEVICE,
        recipient_device=LOCAL_DEVICE,
        message_id="55" * 16,
        reply_to=None,
        created_at=1700000000,
        duration=1.25,
        audio=audio,
    )
    document.update(changes)
    return document


class MessageContractTests(unittest.TestCase):
    def test_round_trip_has_stable_canonical_acknowledgement(self):
        audio = b"OggS-test-audio"
        document = metadata(audio)
        encoded = encode_message(document, audio)
        decoded, decoded_audio = decode_message(encoded)
        self.assertEqual(decoded, document)
        self.assertEqual(decoded_audio, audio)
        ack = acceptance(document)
        self.assertEqual(ack["status"], "accepted")
        self.assertEqual(ack["sha256"], hashlib.sha256(audio).hexdigest())
        self.assertEqual(validate_acceptance(copy.deepcopy(ack), document), ack)
        with self.assertRaises(ProtocolError):
            validate_acceptance({**ack, "message_id": "66" * 16}, document)
        self.assertEqual(
            MESSAGE_CONTENT_TYPE,
            "application/vnd.messagebox.message+octet-stream",
        )

    def test_digest_size_trailing_and_metadata_length_are_exact(self):
        audio = b"OggS-test-audio"
        document = metadata(audio)
        encoded = encode_message(document, audio)
        with self.assertRaises(ProtocolError):
            encode_message(document, audio + b"changed")
        with self.assertRaises(ProtocolError):
            decode_message(encoded + b"trailing")
        with self.assertRaises(ProtocolError):
            decode_message(encoded[:-1])
        with self.assertRaises(ProtocolError):
            decode_message(struct.pack(">I", 20000) + encoded[4:])
        with self.assertRaises(ProtocolError):
            decode_message(b"not a framed message")

    def test_schema_media_duration_and_identifier_limits_fail_closed(self):
        invalid = [
            metadata(extra=True),
            metadata(version=2),
            metadata(media_type="video"),
            metadata(duration=0),
            metadata(duration=float("nan")),
            metadata(duration=120.01),
            metadata(size=0),
            metadata(size=MAX_AUDIO_BYTES + 1),
            metadata(message_id="../message"),
            metadata(reply_to="55" * 16),
            metadata(origin_device=LOCAL_DEVICE),
        ]
        for document in invalid:
            with self.subTest(document=document), self.assertRaises(ProtocolError):
                encode_message(document, b"OggS-test-audio")

    def test_peer_direction_and_source_are_part_of_authorization(self):
        document = metadata()
        validate_envelope(document, CONFIG)
        for field, value in (
            ("pair_id", "66" * 16),
            ("origin_device", "66" * 16),
            ("recipient_device", PEER_DEVICE),
        ):
            with self.subTest(field=field), self.assertRaises(ProtocolError):
                validate_envelope(metadata(**{field: value}), CONFIG)
        self.assertEqual(validate_remote_address("100.64.0.2", CONFIG), "100.64.0.2")
        for address in ("100.64.0.3", "192.168.1.2", "peer.example.ts.net"):
            with self.subTest(address=address), self.assertRaises(ProtocolError):
                validate_remote_address(address, CONFIG)

    def test_pair_secret_uses_exact_bearer_authorization(self):
        self.assertTrue(valid_authorization(CONFIG, f"Bearer {SECRET}"))
        for supplied in (
            None,
            SECRET,
            f"bearer {SECRET}",
            f"Bearer  {SECRET}",
            f"Bearer {SECRET} ",
            f"Bearer {'0' * 64}",
        ):
            with self.subTest(supplied=supplied):
                self.assertFalse(valid_authorization(CONFIG, supplied))


class ReceiptContractTests(unittest.TestCase):
    def test_receipt_round_trip_is_bounded_and_direction_checked(self):
        document = {
            "version": 1,
            "pair_id": PAIR_ID,
            "origin_device": PEER_DEVICE,
            "recipient_device": LOCAL_DEVICE,
            "message_id": "55" * 16,
            "played_at": 1700000100.5,
        }
        self.assertEqual(decode_receipt(encode_receipt(document)), document)
        validate_envelope(document, CONFIG)
        with self.assertRaises(ProtocolError):
            decode_receipt(json.dumps({**document, "played_at": -1}).encode())
        with self.assertRaises(ProtocolError):
            decode_receipt(json.dumps({**document, "extra": True}).encode())
        with self.assertRaises(ProtocolError):
            decode_receipt(b"{}")
        with self.assertRaises(ProtocolError):
            decode_receipt(b"not-json")


if __name__ == "__main__":
    unittest.main()
