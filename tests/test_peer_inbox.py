import json
import subprocess
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from messagebox.peer_inbox import InboxRejected, InboxUnavailable, PeerInbox
from messagebox.peer_protocol import message_metadata
from messagebox.played_history import archive_played_file


LOCAL_DEVICE = "11" * 16
PEER_DEVICE = "22" * 16
PAIR_ID = "33" * 16
MESSAGE_ID = "55" * 16
SECRET = "44" * 32


def configuration():
    return {
        "version": 1,
        "revision": 1,
        "pair_id": PAIR_ID,
        "local_device": LOCAL_DEVICE,
        "peer_device": PEER_DEVICE,
        "local_node": {"id": "node-local", "address": "100.64.0.1"},
        "peer_node": {"id": "node-peer", "address": "100.64.0.2"},
        "peer_label": "Peer",
        "secret": "44" * 32,
        "paired_at": 1,
    }


def metadata(audio=b"OggS-test-audio", **changes):
    document = message_metadata(
        pair_id=PAIR_ID,
        origin_device=PEER_DEVICE,
        recipient_device=LOCAL_DEVICE,
        message_id=MESSAGE_ID,
        reply_to=None,
        created_at=100,
        duration=1,
        audio=audio,
    )
    document.update(changes)
    return document


def write_wav(path, duration=1):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(48000)
        output.writeframes(b"\x01\x00" * int(48000 * duration))


class FakeMedia:
    def __init__(self, *, codec="opus", duration=1, fail_transcode=False):
        self.codec = codec
        self.duration = duration
        self.fail_transcode = fail_transcode
        self.calls = []

    def __call__(self, arguments, **kwargs):
        self.calls.append(list(arguments))
        if arguments[0] == "ffprobe":
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "streams": [
                            {
                                "codec_name": self.codec,
                                "codec_type": "audio",
                                "sample_rate": "48000",
                                "channels": 1,
                                "duration": str(self.duration),
                            }
                        ],
                        "format": {"duration": str(self.duration), "format_name": "ogg"},
                    }
                ),
            )
        if self.fail_transcode:
            return SimpleNamespace(returncode=1, stdout="")
        write_wav(arguments[-1], self.duration)
        return SimpleNamespace(returncode=0, stdout="")


class CrashAfterCommit(PeerInbox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.crash = True

    def _after_commit(self, record):
        if self.crash:
            self.crash = False
            raise RuntimeError("simulated power cut")


class CrashAfterPublication(PeerInbox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.crash = True

    def _after_publication(self, record):
        if self.crash:
            self.crash = False
            raise RuntimeError("simulated lost ACK")


class PeerInboxTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.queue = self.root / "queue"
        self.state = self.root / "state" / "peer-inbox"

    def tearDown(self):
        self.temporary.cleanup()

    def inbox(self, cls=PeerInbox, **kwargs):
        return cls(self.queue, self.state, run=kwargs.pop("run", FakeMedia()), **kwargs)

    def test_commit_is_validated_atomic_and_duplicate_returns_same_ack(self):
        inbox = self.inbox()
        audio = b"OggS-test-audio"
        document = metadata(audio)
        first = inbox.accept(document, audio, configuration())
        second = inbox.accept(document, audio, configuration())
        self.assertEqual(first, second)
        wavs = list(self.queue.glob("*.wav"))
        self.assertEqual(len(wavs), 1)
        self.assertNotIn(MESSAGE_ID, wavs[0].name)
        self.assertNotIn(PAIR_ID, wavs[0].name)
        sidecar = json.loads(Path(str(wavs[0]) + ".json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar["protocol"], "p2p-v1")
        self.assertEqual(sidecar["message_id"], MESSAGE_ID)
        self.assertEqual(sidecar["origin_device"], PEER_DEVICE)
        record = json.loads(next((self.state / "records").glob("*.json")).read_text())
        self.assertEqual(record["state"], "published")
        self.assertNotIn("secret", record)
        self.assertEqual(len(list(self.queue.glob("*.wav.json"))), 1)

    def test_conflicting_id_and_permanent_media_rejection_do_not_queue(self):
        inbox = self.inbox(run=FakeMedia(codec="aac"))
        audio = b"OggS-test-audio"
        with self.assertRaises(InboxRejected) as rejected:
            inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(rejected.exception.code, "invalid_media")
        self.assertEqual(list(self.queue.glob("*.wav")), [])
        with self.assertRaises(InboxRejected):
            inbox.accept(metadata(audio), audio, configuration())
        other_audio = b"OggS-different-audio"
        with self.assertRaises(InboxRejected) as conflict:
            inbox.accept(metadata(other_audio), other_audio, configuration())
        self.assertEqual(conflict.exception.code, "message_conflict")

    def test_crash_after_commit_finishes_same_publication_on_retry(self):
        inbox = self.inbox(cls=CrashAfterCommit)
        audio = b"OggS-test-audio"
        with self.assertRaisesRegex(RuntimeError, "power cut"):
            inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(list(self.queue.glob("*.wav")), [])
        self.assertEqual(len(list((self.queue / ".incoming").glob("*.wav"))), 1)
        ack = inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(ack["message_id"], MESSAGE_ID)
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)
        self.assertEqual(inbox.accept(metadata(audio), audio, configuration()), ack)
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)

    def test_legacy_sidecar_without_received_at_recovers_committed_publication(self):
        inbox = self.inbox(cls=CrashAfterCommit)
        audio = b"OggS-test-audio"
        with self.assertRaisesRegex(RuntimeError, "power cut"):
            inbox.accept(metadata(audio), audio, configuration())
        staged = next((self.queue / ".incoming").glob("*.wav.json"))
        document = json.loads(staged.read_text(encoding="utf-8"))
        del document["received_at"]
        staged.write_text(json.dumps(document), encoding="utf-8")
        self.assertEqual(inbox.accept(metadata(audio), audio, configuration())["status"], "accepted")
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)

    def test_crash_after_publication_cannot_duplicate_or_lose_ack(self):
        inbox = self.inbox(cls=CrashAfterPublication)
        audio = b"OggS-test-audio"
        with self.assertRaisesRegex(RuntimeError, "lost ACK"):
            inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)
        ack = inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(ack["message_id"], MESSAGE_ID)
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)

    def test_post_crash_playback_prune_finalizes_tombstone_before_retry(self):
        inbox = self.inbox(cls=CrashAfterPublication)
        audio = b"OggS-test-audio"
        document = metadata(audio)
        with self.assertRaisesRegex(RuntimeError, "lost ACK"):
            inbox.accept(document, audio, configuration())
        queued = next(self.queue.glob("*.wav"))
        played = archive_played_file(self.queue, queued, played_at=100, media_limit=0)
        self.assertFalse(played.exists())
        record = json.loads(next((self.state / "records").glob("*.json")).read_text())
        self.assertEqual(record["state"], "published")
        self.assertEqual(inbox.accept(document, audio, configuration())["message_id"], MESSAGE_ID)
        self.assertEqual(list(self.queue.glob("*.wav")), [])

    def test_committed_record_does_not_ack_if_all_media_is_missing(self):
        inbox = self.inbox(cls=CrashAfterCommit)
        audio = b"OggS-test-audio"
        with self.assertRaises(RuntimeError):
            inbox.accept(metadata(audio), audio, configuration())
        for path in (self.queue / ".incoming").glob("*"):
            path.unlink()
        with self.assertRaises(InboxUnavailable):
            inbox.accept(metadata(audio), audio, configuration())

    def test_transient_processor_failure_can_resume_receiving_record(self):
        flaky = FakeMedia()

        def fail_once(arguments, **kwargs):
            if arguments[0] == "ffmpeg" and not hasattr(flaky, "failed"):
                flaky.failed = True
                raise subprocess.TimeoutExpired(arguments, 120)
            return flaky(arguments, **kwargs)

        inbox = self.inbox(run=fail_once)
        audio = b"OggS-test-audio"
        with self.assertRaises(InboxUnavailable):
            inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(list(self.queue.glob("*.wav")), [])
        self.assertEqual(inbox.accept(metadata(audio), audio, configuration())["status"], "accepted")
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)

    def test_received_proof_failure_is_retried_without_duplicate_media(self):
        events = []
        attempts = []

        def fail_once(event):
            attempts.append(event)
            if len(attempts) == 1:
                raise OSError("temporary proof storage failure")
            events.append(event)

        inbox = self.inbox(event_sink=fail_once)
        audio = b"OggS-test-audio"
        document = metadata(audio)
        with self.assertRaises(OSError):
            inbox.accept(document, audio, configuration())
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)
        self.assertEqual(inbox.accept(document, audio, configuration())["status"], "accepted")
        self.assertEqual(len(events), 1)
        self.assertEqual(inbox.accept(document, audio, configuration())["status"], "accepted")
        self.assertEqual(len(events), 1)
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)

    def test_duplicate_ack_survives_playback_metadata_and_media_pruning(self):
        inbox = self.inbox()
        audio = b"OggS-test-audio"
        document = metadata(audio)
        ack = inbox.accept(document, audio, configuration())
        queued = next(self.queue.glob("*.wav"))
        played = archive_played_file(self.queue, queued, played_at=100)
        self.assertTrue(played.exists())
        self.assertEqual(inbox.accept(document, audio, configuration()), ack)
        played.unlink()
        self.assertEqual(inbox.accept(document, audio, configuration()), ack)
        self.assertEqual(list(self.queue.glob("*.wav")), [])

    def test_ambiguous_transcode_failure_is_retryable_not_durable_rejection(self):
        media = FakeMedia(fail_transcode=True)
        inbox = self.inbox(run=media)
        audio = b"OggS-test-audio"
        with self.assertRaises(InboxUnavailable):
            inbox.accept(metadata(audio), audio, configuration())
        media.fail_transcode = False
        self.assertEqual(inbox.accept(metadata(audio), audio, configuration())["status"], "accepted")
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)
        for call in media.calls:
            if call[0] in {"ffmpeg", "ffprobe"}:
                self.assertEqual(call[call.index("-f") + 1], "ogg")
                self.assertEqual(call[call.index("-protocol_whitelist") + 1], "file")

    def test_capacity_admission_is_atomic_across_different_messages(self):
        inboxes = [self.inbox(max_queue_bytes=102000), self.inbox(max_queue_bytes=102000)]
        audio = b"OggS-test-audio"
        documents = [metadata(audio), metadata(audio, message_id="66" * 16)]

        def accept(index):
            try:
                return inboxes[index].accept(documents[index], audio, configuration())
            except InboxUnavailable as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(accept, (0, 1)))
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertEqual(results.count("queue_limit"), 1)
        self.assertEqual(len(list(self.queue.glob("*.wav"))), 1)

    def test_queue_bound_and_duration_checks_are_enforced_before_ack(self):
        inbox = self.inbox(max_queue_bytes=1)
        audio = b"OggS-test-audio"
        with self.assertRaises(InboxUnavailable):
            inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(list(self.queue.glob("*.wav")), [])
        long_inbox = self.inbox(run=FakeMedia(duration=121))
        with self.assertRaises(InboxRejected) as rejected:
            long_inbox.accept(metadata(audio), audio, configuration())
        self.assertEqual(rejected.exception.code, "invalid_duration")


if __name__ == "__main__":
    unittest.main()
