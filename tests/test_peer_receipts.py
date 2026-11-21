import json
import re
import stat
import tempfile
import unittest
from pathlib import Path

from messagebox.peer_config import PeerConfigError
from messagebox.peer_protocol import ProtocolError
from messagebox.peer_receipts import (
    AnnouncementGate,
    PeerReceiptStore,
    ReceiptOutbox,
    UnknownReceipt,
)


LOCAL_DEVICE = "11" * 16
PEER_DEVICE = "22" * 16
PAIR_ID = "33" * 16
SECRET = "44" * 32
MESSAGE_ID = "55" * 16


def configuration(**changes):
    document = {
        "version": 1,
        "revision": 1,
        "pair_id": PAIR_ID,
        "local_device": LOCAL_DEVICE,
        "peer_device": PEER_DEVICE,
        "local_node": {"id": "node-local", "address": "100.64.0.1"},
        "peer_node": {"id": "node-peer", "address": "100.64.0.2"},
        "peer_label": "Alex's box",
        "secret": SECRET,
        "paired_at": 1700000000,
    }
    document.update(changes)
    return document


def receipt(message_id=MESSAGE_ID, **changes):
    document = {
        "version": 1,
        "pair_id": PAIR_ID,
        "origin_device": PEER_DEVICE,
        "recipient_device": LOCAL_DEVICE,
        "message_id": message_id,
        "played_at": 1700000100.5,
    }
    document.update(changes)
    return document


class AnnouncementGateTests(unittest.TestCase):
    def test_poll_and_audio_failure_backoff(self):
        gate = AnnouncementGate(poll_seconds=0.2, retry_seconds=30)
        self.assertFalse(gate.ready(busy=True, now=10))
        self.assertTrue(gate.ready(busy=False, now=10))
        self.assertFalse(gate.ready(busy=False, now=10.1))
        gate.blocked(now=10.2)
        self.assertFalse(gate.ready(busy=False, now=40.1))
        self.assertTrue(gate.ready(busy=False, now=40.2))
        gate.succeeded()
        self.assertEqual(gate.retry_after, 0)


class PeerReceiptStoreTests(unittest.TestCase):
    def test_correlation_notice_fields_and_private_hashed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PeerReceiptStore(directory)
            self.assertTrue(store.track_sent(configuration(), MESSAGE_ID, flow="reply", sent_at=100))
            self.assertFalse(store.track_sent(configuration(), MESSAGE_ID, sent_at=101))
            self.assertEqual(
                store.ingest_played(
                    receipt(),
                    configuration(),
                    fallback_clip="fallback.wav",
                    listener_clip="alex.wav",
                    received_at=120,
                ),
                "created",
            )
            self.assertEqual(store.pending_count(), 1)
            notice = store.claim_next()
            self.assertEqual(notice.message_id, MESSAGE_ID)
            self.assertEqual(notice.listener_name, "Alex's box")
            self.assertEqual(notice.clip, "alex.wav")
            self.assertEqual(notice.received_at, 120)

            sent_path = next(store.sent.glob("*.json"))
            self.assertRegex(sent_path.name, re.compile(r"[0-9a-f]{64}\.json\Z"))
            self.assertRegex(notice.path.name, re.compile(r"[0-9a-f]{64}\.json\Z"))
            for path in (sent_path, notice.path):
                self.assertNotIn(MESSAGE_ID, path.name)
                self.assertNotIn(PAIR_ID, path.name)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertNotIn(SECRET, path.read_text(encoding="utf-8"))
            sent = json.loads(sent_path.read_text(encoding="utf-8"))
            self.assertEqual(sent["origin_device"], LOCAL_DEVICE)
            self.assertEqual(sent["recipient_device"], PEER_DEVICE)

    def test_wrong_pair_origin_recipient_and_untracked_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PeerReceiptStore(directory)
            store.track_sent(configuration(), MESSAGE_ID)
            invalid_envelopes = (
                receipt(pair_id="66" * 16),
                receipt(origin_device="66" * 16),
                receipt(recipient_device="66" * 16),
            )
            for document in invalid_envelopes:
                with self.subTest(document=document), self.assertRaises(ProtocolError):
                    store.ingest_played(document, configuration(), fallback_clip="fallback.wav")
            with self.assertRaises(UnknownReceipt):
                store.ingest_played(
                    receipt("66" * 16), configuration(), fallback_clip="fallback.wav"
                )
            self.assertEqual(store.pending_count(), 0)
            with self.assertRaises(ProtocolError):
                store.track_sent(configuration(), "../unsafe")
            with self.assertRaises(PeerConfigError):
                store.track_sent(configuration(secret="invalid"), MESSAGE_ID)
            for timestamp in (float("nan"), float("inf"), -1, True):
                with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                    store.track_sent(configuration(), MESSAGE_ID, sent_at=timestamp)

    def test_duplicates_span_pending_inflight_and_seen_with_restart_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PeerReceiptStore(directory)
            store.track_sent(configuration(), MESSAGE_ID)
            self.assertEqual(
                store.ingest_played(receipt(), configuration(), fallback_clip="fallback.wav"),
                "created",
            )
            self.assertEqual(
                store.ingest_played(receipt(), configuration(), fallback_clip="changed.wav"),
                "duplicate",
            )
            claimed = store.claim_next()
            self.assertIsNotNone(claimed)
            self.assertEqual(
                store.ingest_played(receipt(), configuration(), fallback_clip="fallback.wav"),
                "duplicate",
            )

            restarted = PeerReceiptStore(directory)
            self.assertEqual(restarted.recover_inflight(), 1)
            self.assertEqual(restarted.pending_count(), 1)
            claimed = restarted.claim_next()
            restarted.release(claimed)
            self.assertEqual(restarted.pending_count(), 1)
            claimed = restarted.claim_next()
            restarted.complete(claimed)
            restarted.complete(claimed)
            self.assertEqual(restarted.pending_count(), 0)
            self.assertEqual(len(list(restarted.seen.glob("*.json"))), 1)
            self.assertEqual(
                restarted.ingest_played(
                    receipt(), configuration(), fallback_clip="fallback.wav"
                ),
                "duplicate",
            )

    def test_pair_generations_have_independent_retained_correlation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PeerReceiptStore(directory)
            old_configuration = configuration()
            new_configuration = configuration(pair_id="66" * 16, secret="77" * 32)
            self.assertTrue(store.track_sent(old_configuration, MESSAGE_ID, sent_at=1))
            self.assertTrue(store.track_sent(new_configuration, MESSAGE_ID, sent_at=2))
            self.assertEqual(
                store.ingest_played(
                    receipt(), old_configuration, fallback_clip="fallback.wav"
                ),
                "created",
            )
            self.assertEqual(
                store.ingest_played(
                    receipt(pair_id="66" * 16),
                    new_configuration,
                    fallback_clip="fallback.wav",
                ),
                "created",
            )
            self.assertEqual(store.pending_count(), 2)
            self.assertEqual(len(list(store.sent.glob("*.json"))), 2)

    def test_symlinked_correlation_record_is_not_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PeerReceiptStore(directory)
            store.track_sent(configuration(), MESSAGE_ID)
            sent_path = next(store.sent.glob("*.json"))
            target = Path(directory) / "outside.json"
            target.write_text(sent_path.read_text(encoding="utf-8"), encoding="utf-8")
            sent_path.unlink()
            sent_path.symlink_to(target)
            with self.assertRaises(OSError):
                store.ingest_played(receipt(), configuration(), fallback_clip="fallback.wav")


class ReceiptOutboxTests(unittest.TestCase):
    def test_duplicate_suppression_covers_sending_recovery_and_completed_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            outbox = ReceiptOutbox(directory)
            self.assertTrue(outbox.enqueue(receipt()))
            self.assertFalse(outbox.enqueue(receipt()))
            job = outbox.jobs()[0]
            self.assertEqual(job.attempts, 0)
            sending = outbox.set_sending(job)
            self.assertEqual(sending.state, "sending")
            self.assertEqual(sending.attempts, 1)
            self.assertEqual(sending.path.parent, outbox.sending)
            self.assertFalse(outbox.enqueue(receipt()))
            self.assertEqual(outbox.jobs(), [])

            restarted = ReceiptOutbox(directory)
            self.assertEqual(restarted.recover_startup(), 1)
            recovered = restarted.jobs()[0]
            self.assertEqual(recovered.state, "pending")
            self.assertEqual(recovered.attempts, 1)
            restarted.set_sending(recovered)
            restarted.complete(recovered)
            restarted.complete(job)
            sent_path = next(restarted.sent.glob("*.json"))
            sent = restarted.load(sent_path)
            self.assertEqual(sent.state, "sent")
            self.assertEqual(sent.attempts, 2)
            self.assertFalse(outbox.enqueue(receipt()))
            self.assertEqual(outbox.pending_count(), 0)
            self.assertRegex(sent_path.name, re.compile(r"[0-9a-f]{64}\.json\Z"))
            self.assertNotIn(MESSAGE_ID, sent_path.name)
            self.assertNotIn(SECRET, sent_path.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(sent_path.stat().st_mode), 0o600)

    def test_pending_retry_failed_retention_and_fifo_order(self):
        with tempfile.TemporaryDirectory() as directory:
            outbox = ReceiptOutbox(directory)
            first = receipt()
            second = receipt("66" * 16)
            outbox.enqueue(first)
            outbox.enqueue(second)
            self.assertEqual([job.receipt for job in outbox.jobs()], [first, second])

            first_job = outbox.jobs()[0]
            outbox.set_sending(first_job)
            pending = outbox.set_pending(first_job)
            self.assertEqual(pending.state, "pending")
            self.assertEqual(pending.attempts, 1)
            second_job = next(job for job in outbox.jobs() if job.receipt == second)
            outbox.set_sending(second_job)
            failed = outbox.set_failed(second_job)
            self.assertEqual(failed.state, "failed")
            self.assertEqual(failed.attempts, 1)
            self.assertEqual(failed.path.parent, outbox.failed)
            self.assertFalse(outbox.enqueue(second))
            self.assertEqual([job.receipt for job in outbox.jobs()], [first])
            self.assertEqual(outbox.pending_count(), 1)
            self.assertEqual(ReceiptOutbox(directory).recover_startup(), 0)
            self.assertTrue(failed.path.exists())

    def test_receipt_schema_and_safe_job_filenames_are_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            outbox = ReceiptOutbox(directory)
            for invalid in (
                {},
                receipt(played_at=float("nan")),
                receipt(message_id="../unsafe"),
                receipt(extra="field"),
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ProtocolError):
                    outbox.enqueue(invalid)
            self.assertEqual(outbox.pending_count(), 0)
            outbox.enqueue(receipt())
            path = outbox.jobs()[0].path
            self.assertNotIn(PAIR_ID, path.name)
            self.assertNotIn(LOCAL_DEVICE, path.name)
            self.assertNotIn(MESSAGE_ID, path.name)


if __name__ == "__main__":
    unittest.main()
