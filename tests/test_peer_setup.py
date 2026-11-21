import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from messagebox.onboarding import peer_setup
from messagebox.onboarding.peer_setup import PeerSetup, PeerSetupError
from messagebox.peer_config import new_configuration


PAIR_ID = "11" * 16
LOCAL_DEVICE = "22" * 16
PEER_DEVICE = "33" * 16
MESSAGE_ID = "44" * 16
SECRET = "55" * 32


class Clock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        self.value += 1
        return self.value


def configuration(**changes):
    values = {
        "local_device": LOCAL_DEVICE,
        "peer_device": PEER_DEVICE,
        "local_node": {"id": "node-local", "address": "100.64.0.1"},
        "peer_node": {"id": "node-peer", "address": "100.64.0.2"},
        "peer_label": "Alex's box",
        "paired_at": 1000,
        "pair_id": PAIR_ID,
        "secret": SECRET,
    }
    values.update(changes)
    return new_configuration(**values)


class PeerSetupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.state_path = root / "peer-onboarding.json"
        self.events_path = root / "events.jsonl"
        self.request_path = root / "voice-request.json"
        self.clock = Clock()
        self.setup = PeerSetup(
            state_path=self.state_path,
            events_path=self.events_path,
            voice_request_path=self.request_path,
            clock=self.clock,
        )

    def tearDown(self):
        self.temporary.cleanup()

    def write_events(self, events):
        self.events_path.write_text(
            "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
        )

    def begin(self):
        result = self.setup.begin(configuration())
        self.started = self.clock.value
        return result

    def test_unpaired_begin_idempotence_private_files_and_reset(self):
        self.assertEqual(
            self.setup.public_state(),
            {
                "status": "unpaired",
                "peer_label": None,
                "proof": {"received": False, "played": False, "replied": False},
            },
        )
        self.assertFalse(self.setup.ensure_voice_request())

        started = self.begin()
        self.assertEqual(started["status"], "testing")
        self.assertEqual(started["peer_label"], "Alex's box")
        self.assertEqual(
            json.loads(self.request_path.read_text(encoding="utf-8")),
            {"version": 1, "enabled": True},
        )
        self.assertEqual(stat.S_IMODE(self.state_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.request_path.stat().st_mode), 0o600)
        private = self.state_path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, private)
        self.assertNotIn("100.64.0.1", private)
        self.request_path.unlink()
        self.assertTrue(self.setup.ensure_voice_request())
        self.assertEqual(self.begin(), started)

        with self.assertRaises(PeerSetupError):
            self.setup.begin(configuration(pair_id="66" * 16))
        self.setup.reset()
        self.assertFalse(self.state_path.exists())
        self.assertFalse(self.request_path.exists())
        self.assertEqual(self.setup.public_state()["status"], "unpaired")

    def test_voice_request_failure_leaves_begin_retryable(self):
        original = peer_setup._atomic_json

        def fail_request(path, payload):
            if Path(path) == self.request_path:
                raise OSError("private request write failed")
            return original(path, payload)

        with mock.patch.object(peer_setup, "_atomic_json", side_effect=fail_request):
            with self.assertRaises(OSError):
                self.setup.begin(configuration())
        self.assertEqual(self.setup.public_state()["status"], "testing")
        self.assertEqual(self.begin()["status"], "testing")

    def test_voice_proof_requires_one_exact_current_pair_flow(self):
        self.begin()
        other_pair = "66" * 16
        other_peer = "77" * 16
        self.write_events(
            [
                {"type": "received", "ts": self.started - 1, "pair_id": PAIR_ID, "origin": PEER_DEVICE, "file": "old.wav"},
                {"type": "received", "ts": self.started + 1, "pair_id": other_pair, "origin": PEER_DEVICE, "file": "wrong-pair.wav"},
                {"type": "received", "ts": self.started + 2, "pair_id": PAIR_ID, "origin": other_peer, "file": "wrong-origin.wav"},
                {"type": "received", "ts": self.started + 3, "pair_id": PAIR_ID, "origin": PEER_DEVICE, "file": "voice.wav"},
                {"type": "guided_session_started", "ts": self.started + 4, "flow": "reply", "source_file": "wrong-origin.wav", "session_id": "wrong-session"},
                {"type": "guided_session_started", "ts": self.started + 5, "flow": "reply", "source_file": "voice.wav", "session_id": "session-1"},
                {"type": "guided_inbound_played", "ts": self.started + 6, "session_id": "wrong-session"},
                {"type": "guided_inbound_played", "ts": self.started + 7, "session_id": "session-1"},
                {"type": "guided_approved", "ts": self.started + 8, "flow": "reply", "session_id": "session-1", "message_id": MESSAGE_ID},
                {"type": "sent", "ts": self.started + 9, "flow": "reply", "message_id": MESSAGE_ID, "pair_id": other_pair, "target": PEER_DEVICE},
                {"type": "sent", "ts": self.started + 10, "flow": "reply", "message_id": MESSAGE_ID, "pair_id": PAIR_ID, "target": other_peer},
            ]
        )

        incomplete = self.setup.public_state()
        self.assertEqual(incomplete["status"], "testing")
        self.assertEqual(incomplete["proof"], {"received": True, "played": True, "replied": False})

        self.write_events(
            [
                {"type": "received", "ts": self.started + 3, "pair_id": PAIR_ID, "origin_device": PEER_DEVICE, "file": "voice.wav"},
                {"type": "guided_session_started", "ts": self.started + 5, "flow": "reply", "source_file": "voice.wav", "session_id": "session-1"},
                {"type": "guided_inbound_played", "ts": self.started + 7, "session_id": "session-1"},
                {"type": "guided_approved", "ts": self.started + 8, "flow": "reply", "session_id": "session-1", "message_id": MESSAGE_ID},
                {"type": "sent", "ts": self.started + 11, "flow": "reply", "message_id": MESSAGE_ID, "pair_id": PAIR_ID, "target": PEER_DEVICE},
            ]
        )
        complete = self.setup.public_state()
        self.assertEqual(complete["status"], "complete")
        self.assertEqual(complete["proof"], {"received": True, "played": True, "replied": True})
        self.assertEqual(self.setup.public_state_for(configuration())["status"], "complete")
        self.assertEqual(
            self.setup.public_state_for(configuration(pair_id="66" * 16))["status"],
            "unpaired",
        )
        rendered = json.dumps(complete)
        for private in (PAIR_ID, LOCAL_DEVICE, PEER_DEVICE, MESSAGE_ID, "voice.wav", "session-1", SECRET):
            self.assertNotIn(private, rendered)

    def test_late_received_event_does_not_break_session_correlation(self):
        self.begin()
        self.write_events(
            [
                {"type": "guided_session_started", "ts": self.started + 1, "flow": "reply", "source_file": "voice.wav", "session_id": "session"},
                {"type": "guided_inbound_played", "ts": self.started + 2, "session_id": "session"},
                {"type": "guided_approved", "ts": self.started + 3, "flow": "reply", "session_id": "session", "message_id": MESSAGE_ID},
                {"type": "sent", "ts": self.started + 4, "flow": "reply", "message_id": MESSAGE_ID, "pair_id": PAIR_ID, "target": PEER_DEVICE},
                {"type": "received", "ts": self.started + 5, "pair_id": PAIR_ID, "origin_device": PEER_DEVICE, "file": "voice.wav"},
            ]
        )
        self.assertEqual(self.setup.public_state()["status"], "complete")
        self.assertEqual(
            self.setup.public_state()["proof"],
            {"received": True, "played": True, "replied": True},
        )

    def test_new_incomplete_reply_replaces_anchor_but_cannot_replace_completed_proof(self):
        self.begin()
        second_message = "88" * 16
        self.write_events(
            [
                {"type": "received", "ts": self.started + 1, "pair_id": PAIR_ID, "origin": PEER_DEVICE, "file": "first.wav"},
                {"type": "guided_session_started", "ts": self.started + 2, "flow": "reply", "source_file": "first.wav", "session_id": "first-session"},
                {"type": "guided_inbound_played", "ts": self.started + 3, "session_id": "first-session"},
                {"type": "received", "ts": self.started + 4, "pair_id": PAIR_ID, "origin": PEER_DEVICE, "file": "second.wav"},
                {"type": "guided_session_started", "ts": self.started + 5, "flow": "reply", "source_file": "second.wav", "session_id": "second-session"},
                {"type": "guided_inbound_played", "ts": self.started + 6, "session_id": "second-session"},
                {"type": "guided_approved", "ts": self.started + 7, "flow": "reply", "session_id": "second-session", "message_id": second_message},
                {"type": "sent", "ts": self.started + 8, "flow": "reply", "message_id": second_message, "pair_id": PAIR_ID, "target": PEER_DEVICE},
            ]
        )
        self.assertEqual(self.setup.public_state()["status"], "complete")
        private = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(private["proof"]["received_file"], "second.wav")
        self.assertEqual(private["proof"]["session_id"], "second-session")
        self.assertEqual(private["proof"]["message_id"], second_message)

    def test_malformed_and_cross_generation_private_state_fails_closed(self):
        self.begin()
        document = json.loads(self.state_path.read_text(encoding="utf-8"))
        document["proof"]["received"] = True
        self.state_path.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(PeerSetupError):
            self.setup.public_state()


if __name__ == "__main__":
    unittest.main()
