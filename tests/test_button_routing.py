import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

gpiozero = types.ModuleType("gpiozero")
gpiozero.Button = object
gpiozero.LED = object
with mock.patch.dict(sys.modules, {"gpiozero": gpiozero}):
    import messagebox.button_send as button_send  # noqa: E402
from messagebox.peer_config import PeerConfigError, PeerStore  # noqa: E402
from messagebox.peer_receipts import ReceiptOutbox  # noqa: E402


LOCAL_DEVICE = "11" * 16
PEER_DEVICE = "22" * 16
PAIR_ID = "33" * 16
MESSAGE_ID = "44" * 16
SECRET = "55" * 32


def configuration(**changes):
    document = {
        "version": 1,
        "revision": 1,
        "pair_id": PAIR_ID,
        "local_device": LOCAL_DEVICE,
        "peer_device": PEER_DEVICE,
        "local_node": {"id": "node-local", "address": "100.64.0.1"},
        "peer_node": {"id": "node-peer", "address": "100.64.0.2"},
        "peer_label": "Peer box",
        "secret": SECRET,
        "paired_at": 1,
    }
    document.update(changes)
    return document


def sidecar(**changes):
    document = {
        "version": 2,
        "protocol": "p2p-v1",
        "pair_id": PAIR_ID,
        "origin_device": PEER_DEVICE,
        "recipient_device": LOCAL_DEVICE,
        "message_id": MESSAGE_ID,
        "reply_to": None,
        "created_at": 1,
        "media_type": "ogg-opus",
    }
    document.update(changes)
    return document


class FakeLed:
    def on(self):
        pass

    def off(self):
        pass


class FixedPeerRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.root = root
        self.peer_path = root / "peer.json"
        PeerStore(self.peer_path).create(configuration())
        self.queue = root / "queue"
        self.queue.mkdir()
        self.receipt_outbox = ReceiptOutbox(root / "receipt-outbox")
        self.patches = (
            mock.patch.object(button_send, "PEER_FILE", self.peer_path),
            mock.patch.object(button_send, "QUEUE_DIR", str(self.queue)),
            mock.patch.object(button_send, "TEMP_DIR", str(root / "tmp")),
            mock.patch.object(button_send, "receipt_outbox", self.receipt_outbox),
            mock.patch.object(button_send, "log"),
            mock.patch.object(button_send, "log_event"),
        )
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.temporary.cleanup()

    def claim(self, metadata=None):
        incoming = self.root / "incoming.wav"
        incoming.write_bytes(b"audio")
        return {"path": incoming, "meta": sidecar() if metadata is None else metadata}

    def run_guided(self, claim, session, *, settings=None):
        captured = {}
        button_send.led = FakeLed()
        with mock.patch.object(button_send, "claim_oldest", return_value=claim), mock.patch.object(
            button_send, "GuidedSession", return_value=session
        ) as constructor, mock.patch.object(
            button_send, "play_pending_listened"
        ), mock.patch.object(button_send, "finish_claim"), mock.patch.object(
            button_send, "mark_queue_known"
        ), mock.patch.object(button_send, "refresh_led"), mock.patch.object(
            button_send, "quiet_hours", return_value=False
        ):
            button_send.run_guided_once(
                settings or {"max_recording_seconds": 60, "after_listening": "play_only"}
            )
        if constructor.call_args:
            captured["peer_configuration"] = constructor.call_args.kwargs["peer_configuration"]
        return captured

    def test_unpaired_and_corrupt_configuration_fail_closed(self):
        self.peer_path.unlink()
        self.assertIsNone(button_send.current_recipient_context())
        self.assertEqual(button_send.routing_mode(), "unavailable")
        self.peer_path.write_text("not-json", encoding="utf-8")
        self.assertIsNone(button_send.current_recipient_context())

    def test_standalone_uses_only_the_fixed_peer_snapshot(self):
        context = button_send.recording_recipient_context()
        self.assertEqual(context["contact"], {"jid": PEER_DEVICE, "label": "Peer box"})
        self.assertEqual(context["configuration"]["pair_id"], PAIR_ID)
        captured = {}

        class Session:
            def run(self, **kwargs):
                captured.update(kwargs)
                return "played"

        session_capture = self.run_guided(None, Session())
        self.assertEqual(captured["recipient"], PEER_DEVICE)
        self.assertEqual(captured["flow_kind"], "standalone")
        self.assertIsNone(captured["reply_to"])
        self.assertEqual(session_capture["peer_configuration"]["pair_id"], PAIR_ID)

    def test_exact_current_pair_reply_carries_original_message_id(self):
        captured = {}

        class Session:
            def run(self, **kwargs):
                captured.update(kwargs)
                return "played"

        self.run_guided(self.claim(), Session())
        self.assertEqual(captured["recipient"], PEER_DEVICE)
        self.assertEqual(captured["flow_kind"], "reply")
        self.assertEqual(captured["reply_to"], MESSAGE_ID)
        self.assertEqual(captured["incoming_path"], str(self.root / "incoming.wav"))

    def test_wrong_pair_or_origin_is_play_only_and_never_rerouted(self):
        for change in (
            {"pair_id": "66" * 16},
            {"origin_device": "66" * 16},
            {"recipient_device": "66" * 16},
            {"protocol": "legacy"},
        ):
            with self.subTest(change=change):
                claim = self.claim(sidecar(**change))
                with mock.patch.object(
                    button_send, "claim_oldest", return_value=claim
                ), mock.patch.object(
                    button_send, "GuidedSession", side_effect=AssertionError("reply session created")
                ), mock.patch.object(button_send, "play_audio_ordinary") as play, mock.patch.object(
                    button_send, "finish_claim"
                ) as finish, mock.patch.object(button_send, "release_claim"):
                    button_send.run_guided_once(
                        {"max_recording_seconds": 60, "after_listening": "invite_reply"}
                    )
                play.assert_called_once_with(claim["path"])
                finish.assert_called_once_with(claim)

    def test_short_hold_mode_press_plays_without_resolving_peer(self):
        button_send.button = types.SimpleNamespace(is_pressed=False)
        with mock.patch.object(button_send, "wait_for_stable_open"), mock.patch.object(
            button_send, "beep"
        ), mock.patch.object(button_send, "play_next_legacy"
        ) as play, mock.patch.object(
            button_send,
            "recording_recipient_context",
            side_effect=AssertionError("peer resolved during playback"),
        ):
            button_send.record_and_send_legacy()
        play.assert_called_once_with()

    def test_hold_release_approves_same_pair_bound_outbox_model(self):
        recorder = mock.Mock()
        recorder.wait.return_value = 0
        store = mock.Mock()
        button_send.button = types.SimpleNamespace(is_pressed=False)
        button_send.led = FakeLed()
        def spawn(arguments, **_kwargs):
            destination = Path(arguments[-1])
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"wav")
            return recorder

        with mock.patch.object(
            button_send, "acknowledge_and_classify_legacy_press", return_value="record"
        ), mock.patch.object(button_send.subprocess, "Popen", side_effect=spawn), mock.patch.object(
            button_send, "outbox_store", store
        ), mock.patch.object(button_send, "CONFIRM_RELEASE_S", 0), mock.patch.object(
            button_send.time, "monotonic", side_effect=[0, 0.1, 0.3]
        ):
            button_send.record_and_send_legacy({"max_recording_seconds": 60})
        arguments = store.approve.call_args.args
        self.assertEqual(arguments[1:4], (PEER_DEVICE, "standalone", 0.3))
        self.assertEqual(
            store.approve.call_args.kwargs["configuration"]["pair_id"], PAIR_ID
        )
        recorder.send_signal.assert_called_once()
        recorder.wait.assert_called_once_with()

    def test_receipt_enqueue_failure_prevents_hold_mode_archive(self):
        wav = self.queue / "1000-message.wav"
        wav.write_bytes(b"audio")
        Path(str(wav) + ".json").write_text(json.dumps(sidecar()), encoding="utf-8")
        with mock.patch.object(
            self.receipt_outbox, "enqueue", side_effect=OSError("temporary storage failure")
        ), mock.patch.object(button_send, "archive_played_file") as archive, mock.patch.object(
            button_send.subprocess, "run", return_value=types.SimpleNamespace(returncode=0)
        ), mock.patch.object(button_send, "play_pending_listened"), mock.patch.object(
            button_send, "wait_for_stable_open"
        ), mock.patch.object(button_send, "refresh_led"), mock.patch.object(
            button_send, "beep"
        ):
            with self.assertRaises(OSError):
                button_send.react_played(sidecar())
            button_send.play_next_legacy()
        archive.assert_not_called()
        self.assertTrue(wav.exists())

    def test_configuration_read_failure_cannot_drop_played_receipt(self):
        with mock.patch.object(button_send.PeerStore, "load", side_effect=PeerConfigError("unavailable")):
            with self.assertRaises(PeerConfigError):
                button_send.react_played(sidecar())
        self.assertEqual(self.receipt_outbox.jobs(), [])

    def test_played_receipt_is_durable_exact_and_replay_idempotent(self):
        self.assertTrue(self.receipt_outbox.jobs() == [])
        button_send.react_played(sidecar())
        button_send.react_played(sidecar())
        jobs = self.receipt_outbox.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(
            jobs[0].receipt,
            {
                "version": 1,
                "pair_id": PAIR_ID,
                "origin_device": LOCAL_DEVICE,
                "recipient_device": PEER_DEVICE,
                "message_id": MESSAGE_ID,
                "played_at": jobs[0].receipt["played_at"],
            },
        )
        button_send.react_played(sidecar(pair_id="66" * 16))
        self.assertEqual(len(self.receipt_outbox.jobs()), 1)
        serialized = json.dumps(jobs[0].receipt)
        self.assertNotIn(SECRET, serialized)


if __name__ == "__main__":
    unittest.main()
