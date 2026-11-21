import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from messagebox.peer_client import PeerRejected, PeerUnavailable
from messagebox.peer_receipts import PeerReceiptStore, ReceiptOutbox
from messagebox.peer_sender import PeerJobSender, opus_command, send_receipt_job
from test_peer_inbox import LOCAL_DEVICE, MESSAGE_ID, PAIR_ID, PEER_DEVICE, configuration


class StaticStore:
    def __init__(self, document):
        self.document = document

    def load(self):
        return self.document


class FakeClient:
    def __init__(self, config):
        self.store = StaticStore(config)
        self.calls = []
        self.failures = []
        self.receipt_failures = []
        self.on_send = None
        self.played_calls = []

    def send_voice(self, **job):
        self.calls.append(job)
        if self.failures:
            raise self.failures.pop(0)
        if self.on_send is not None:
            self.on_send(job)
        return {"status": "accepted", "message_id": job["message_id"]}

    def send_played(self, receipt):
        self.played_calls.append(receipt)
        if self.receipt_failures:
            raise self.receipt_failures.pop(0)
        return {"status": "accepted", "message_id": receipt["message_id"]}


class FakeOutbox:
    def __init__(self):
        self.states = []
        self.completed = False

    def set_state(self, job, state, *, increment_attempts=False):
        self.states.append(state)
        job.state = state
        return job

    def complete(self, job):
        self.completed = True
        job.path.unlink(missing_ok=True)


class PeerJobSenderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.source = root / "source.wav"
        self.source.write_bytes(b"wav")
        self.job_path = root / "job"
        self.job_path.write_text("job")
        self.job = SimpleNamespace(
            pair_id=PAIR_ID,
            origin_device=LOCAL_DEVICE,
            recipient=PEER_DEVICE,
            message_id=MESSAGE_ID,
            reply_to=None,
            created_at=100,
            duration=1,
            flow_kind="standalone",
            audio_path=self.source,
            path=self.job_path,
            state="pending",
        )
        self.outbox = FakeOutbox()
        self.client = FakeClient(configuration())
        self.receipts = PeerReceiptStore(root / "receipts")
        self.cues = []

        def converter(source, destination):
            Path(destination).write_bytes(b"OggS-test-audio")
            return True

        self.converter = converter

    def tearDown(self):
        self.temporary.cleanup()

    def sender(self):
        return PeerJobSender(
            self.outbox,
            self.client,
            self.receipts,
            temporary_dir=Path(self.temporary.name) / "tmp",
            converter=self.converter,
            success_cue=lambda: self.cues.append("cue"),
        )

    def test_success_tracks_receipt_before_completion_and_cue(self):
        result = self.sender().send(self.job)
        self.assertEqual(result, "sent")
        self.assertTrue(self.outbox.completed)
        self.assertEqual(self.cues, ["cue"])
        self.assertTrue(self.receipts.is_tracked(configuration(), MESSAGE_ID))
        self.assertEqual(self.client.calls[0]["pair_id"], PAIR_ID)
        self.assertEqual(self.outbox.states, ["sending"])
        self.assertIn("-nostdin", opus_command(self.source, "output.ogg"))

    def test_offline_retry_reuses_identity_and_only_completes_after_ack(self):
        self.client.failures = [PeerUnavailable("offline")]
        sender = self.sender()
        self.assertEqual(sender.send(self.job), "retry")
        self.assertFalse(self.outbox.completed)
        self.assertEqual(self.cues, [])
        self.job_path.write_text("job")
        self.assertEqual(sender.send(self.job), "sent")
        self.assertEqual(len(self.client.calls), 2)
        self.assertEqual(
            self.client.calls[0]["message_id"], self.client.calls[1]["message_id"]
        )
        self.assertEqual(self.outbox.states, ["sending", "pending", "sending"])

    def test_permanent_rejection_and_conversion_failure_retain_failed_job(self):
        self.client.failures = [PeerRejected("invalid_media")]
        self.assertEqual(self.sender().send(self.job), "failed")
        self.assertFalse(self.outbox.completed)
        self.assertIn("failed", self.outbox.states)
        self.assertEqual(self.cues, [])

        other = FakeOutbox()
        sender = PeerJobSender(
            other,
            self.client,
            self.receipts,
            temporary_dir=Path(self.temporary.name) / "tmp",
            converter=lambda source, destination: False,
        )
        self.job_path.write_text("job")
        self.assertEqual(sender.send(self.job), "failed")
        self.assertEqual(other.states, ["failed"])

    def test_receipt_correlation_failure_precedes_any_network_side_effect(self):
        original = self.receipts.track_sent
        calls = []

        def fail_once(*args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise OSError("private disk details")
            return original(*args, **kwargs)

        self.receipts.track_sent = fail_once
        sender = self.sender()
        self.assertEqual(sender.send(self.job), "retry")
        self.assertFalse(self.outbox.completed)
        self.assertEqual(self.cues, [])
        self.assertEqual(self.client.calls, [])
        self.assertEqual(sender.send(self.job), "sent")
        self.assertEqual(len(self.client.calls), 1)
        self.assertTrue(self.receipts.is_tracked(configuration(), MESSAGE_ID))

    def test_acceptance_proof_failure_precedes_completion_and_retries(self):
        calls = []

        def fail_once(job):
            calls.append(job.message_id)
            if len(calls) == 1:
                raise OSError("proof storage unavailable")

        sender = PeerJobSender(
            self.outbox,
            self.client,
            self.receipts,
            temporary_dir=Path(self.temporary.name) / "tmp",
            converter=self.converter,
            acceptance_event=fail_once,
        )
        self.assertEqual(sender.send(self.job), "retry")
        self.assertFalse(self.outbox.completed)
        self.assertEqual(len(self.client.calls), 1)
        self.job_path.write_text("job")
        self.assertEqual(sender.send(self.job), "sent")
        self.assertEqual(len(self.client.calls), 2)
        self.assertEqual(calls, [MESSAGE_ID, MESSAGE_ID])
        self.assertTrue(self.outbox.completed)

    def test_origin_mismatch_is_rejected_before_conversion_or_network(self):
        self.job.origin_device = PEER_DEVICE
        converted = []
        sender = PeerJobSender(
            self.outbox,
            self.client,
            self.receipts,
            temporary_dir=Path(self.temporary.name) / "tmp",
            converter=lambda *args: converted.append(args) or True,
        )
        self.assertEqual(sender.send(self.job), "failed")
        self.assertEqual(converted, [])
        self.assertEqual(self.client.calls, [])

    def test_played_receipt_can_arrive_before_voice_ack(self):
        def played_before_ack(job):
            self.receipts.ingest_played(
                {
                    "version": 1,
                    "pair_id": PAIR_ID,
                    "origin_device": PEER_DEVICE,
                    "recipient_device": LOCAL_DEVICE,
                    "message_id": job["message_id"],
                    "played_at": 200,
                },
                configuration(),
                fallback_clip="fallback.wav",
            )

        self.client.on_send = played_before_ack
        self.assertEqual(self.sender().send(self.job), "sent")
        self.assertEqual(self.receipts.pending_count(), 1)
        self.assertTrue(self.outbox.completed)


class ReceiptSenderTests(unittest.TestCase):
    def test_local_sending_transition_failure_is_retry_not_permanent(self):
        with tempfile.TemporaryDirectory() as directory:
            outbox = ReceiptOutbox(Path(directory) / "outbox")
            document = {
                "version": 1,
                "pair_id": PAIR_ID,
                "origin_device": LOCAL_DEVICE,
                "recipient_device": PEER_DEVICE,
                "message_id": MESSAGE_ID,
                "played_at": 200,
            }
            outbox.enqueue(document)
            client = FakeClient(configuration())
            original = outbox.set_sending
            calls = []

            def fail_once(job):
                calls.append(job)
                if len(calls) == 1:
                    raise OSError("temporary storage failure")
                return original(job)

            outbox.set_sending = fail_once
            job = outbox.jobs()[0]
            self.assertEqual(send_receipt_job(outbox, job, client), "retry")
            self.assertEqual(client.played_calls, [])
            self.assertEqual(outbox.pending_count(), 1)
            self.assertEqual(len(list(outbox.failed.glob("*.json"))), 0)
            self.assertEqual(send_receipt_job(outbox, outbox.jobs()[0], client), "sent")

    def test_receipt_retry_completion_and_permanent_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            outbox = ReceiptOutbox(Path(directory) / "outbox")
            document = {
                "version": 1,
                "pair_id": PAIR_ID,
                "origin_device": LOCAL_DEVICE,
                "recipient_device": PEER_DEVICE,
                "message_id": MESSAGE_ID,
                "played_at": 200,
            }
            outbox.enqueue(document)
            client = FakeClient(configuration())
            client.receipt_failures = [PeerUnavailable("offline")]
            job = outbox.jobs()[0]
            self.assertEqual(send_receipt_job(outbox, job, client), "retry")
            self.assertEqual(outbox.pending_count(), 1)
            job = outbox.jobs()[0]
            self.assertEqual(send_receipt_job(outbox, job, client), "sent")
            self.assertEqual(outbox.pending_count(), 0)
            self.assertEqual(len(list(outbox.sent.glob("*.json"))), 1)

            failed_document = {**document, "message_id": "66" * 16}
            outbox.enqueue(failed_document)
            client.receipt_failures = [PeerRejected("unknown_receipt")]
            job = outbox.jobs()[0]
            self.assertEqual(send_receipt_job(outbox, job, client), "failed")
            self.assertEqual(len(list(outbox.failed.glob("*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
