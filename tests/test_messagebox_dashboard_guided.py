import json
import tempfile
import unittest
from pathlib import Path

import messagebox.dashboard.app as dashboard


PAIR_ID = "33" * 16
ORIGIN_DEVICE = "22" * 16
LOCAL_DEVICE = "11" * 16
MESSAGE_ID = "44" * 16
INBOUND_MESSAGE_ID = "55" * 16
CONFIGURATION = {
    "pair_id": PAIR_ID,
    "peer_label": "Family",
}


class GuidedOutboxDashboardTests(unittest.TestCase):
    def test_partial_event_line_does_not_break_dashboard(self):
        with tempfile.TemporaryDirectory() as directory:
            original = dashboard.EVENTS_FILE
            dashboard.EVENTS_FILE = str(Path(directory) / "events.jsonl")
            try:
                Path(dashboard.EVENTS_FILE).write_text(
                    '{"type":"guided_session_started","ts":1}\n'
                    '{"type":"guided_review_played"',
                    encoding="utf-8",
                )
                self.assertEqual(
                    dashboard.load_events(),
                    [{"type": "guided_session_started", "ts": 1}],
                )
            finally:
                dashboard.EVENTS_FILE = original

    def test_counts_only_delivery_state_and_never_exposes_routing_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            original = dashboard.OUTBOX_DIR
            dashboard.OUTBOX_DIR = directory
            self.addCleanup(setattr, dashboard, "OUTBOX_DIR", original)
            for name, state in (
                ("one", "pending"),
                ("two", "failed"),
                ("three", "uncertain"),
                ("four", "approving"),
            ):
                path = Path(directory) / f"{name}.job"
                path.mkdir()
                (path / "job.json").write_text(
                    json.dumps(
                        {
                            "state": state,
                            "pair_id": PAIR_ID,
                            "recipient": LOCAL_DEVICE,
                        }
                    ),
                    encoding="utf-8",
                )
            counts = dashboard.guided_outbox_counts()
            self.assertEqual(counts, {"pending": 1, "attention": 3})
            rendered = json.dumps(counts)
            self.assertNotIn(PAIR_ID, rendered)
            self.assertNotIn(LOCAL_DEVICE, rendered)

    def test_behavior_funnel_and_timeline_correlate_without_raw_identifiers(self):
        events = [
            {
                "type": "received",
                "protocol": "p2p-v1",
                "ts": 100,
                "file": "100-private-message-id.wav",
                "pair_id": PAIR_ID,
                "origin_device": ORIGIN_DEVICE,
                "recipient_device": LOCAL_DEVICE,
                "message_id": INBOUND_MESSAGE_ID,
            },
            {
                "type": "guided_session_started",
                "ts": 110,
                "session_id": "private-session-one",
                "flow": "reply",
                "source_file": "100-private-message-id.wav",
            },
            {
                "type": "guided_inbound_played",
                "ts": 130,
                "session_id": "private-session-one",
            },
            {
                "type": "guided_press",
                "ts": 136,
                "session_id": "private-session-one",
                "action": "stop_recording",
            },
            {
                "type": "guided_review_played",
                "ts": 140,
                "session_id": "private-session-one",
                "duration": 4.2,
            },
            {
                "type": "guided_approved",
                "ts": 145,
                "session_id": "private-session-one",
                "message_id": MESSAGE_ID,
                "duration": 4.2,
            },
            {
                "type": "sent",
                "ts": 146,
                "pair_id": PAIR_ID,
                "target": ORIGIN_DEVICE,
                "message_id": MESSAGE_ID,
                "flow": "reply",
            },
            {
                "type": "listen_receipt",
                "ts": 170,
                "pair_id": PAIR_ID,
                "message_id": MESSAGE_ID,
                "listener": "Family",
            },
            {
                "type": "guided_session_started",
                "ts": 200,
                "session_id": "private-session-two",
                "flow": "standalone",
            },
            {
                "type": "guided_review_played",
                "ts": 220,
                "session_id": "private-session-two",
                "duration": 3.1,
            },
            {
                "type": "guided_deleted",
                "ts": 240,
                "session_id": "private-session-two",
                "flow": "standalone",
            },
        ]
        result = dashboard.build_guided_observability(
            events,
            CONFIGURATION,
            now=300,
        )
        behavior = result["behavior"]
        self.assertEqual(behavior["reply_sessions"], 1)
        self.assertEqual(behavior["reply_approved"], 1)
        self.assertEqual(behavior["reply_rate"], 100)
        self.assertEqual(behavior["review_send_rate"], 50)
        self.assertEqual(behavior["not_sent"], 1)
        self.assertEqual(behavior["standalone_sessions"], 1)
        self.assertEqual(behavior["avg_wait_to_play_s"], 30)

        reply = result["interactions"][1]
        self.assertEqual(reply["sender"], "Family")
        self.assertEqual(reply["chat"], "Family")
        self.assertEqual(reply["outcome"], "delivered")
        self.assertEqual(
            reply["stages"],
            [
                {"label": "Received", "state": "done"},
                {"label": "Played", "state": "done"},
                {"label": "Recorded", "state": "done"},
                {"label": "Reviewed", "state": "done"},
                {"label": "Approved", "state": "done"},
                {"label": "Sent", "state": "done"},
            ],
        )
        self.assertIn("Stop pressed", reply["journey"])
        self.assertIn("Delivered", reply["journey"])
        self.assertIn("Family listened", reply["journey"])
        self.assertEqual(reply["listeners"], ["Family"])
        rendered = json.dumps(result)
        for private_value in (
            PAIR_ID,
            ORIGIN_DEVICE,
            MESSAGE_ID,
            "private-session-one",
            "100-private-message-id.wav",
        ):
            self.assertNotIn(private_value, rendered)

    def test_fifo_history_and_pending_outbox_remain_explainable(self):
        events = [
            {
                "type": "received",
                "protocol": "p2p-v1",
                "ts": 300,
                "file": "old.wav",
                "pair_id": PAIR_ID,
                "origin_device": ORIGIN_DEVICE,
                "recipient_device": LOCAL_DEVICE,
                "message_id": INBOUND_MESSAGE_ID,
            },
            {
                "type": "guided_session_started",
                "ts": 310,
                "session_id": "old-session",
                "flow": "reply",
            },
            {
                "type": "guided_inbound_played",
                "ts": 330,
                "session_id": "old-session",
            },
            {
                "type": "guided_approved",
                "ts": 350,
                "session_id": "old-session",
                "message_id": "waiting-message",
                "duration": 2.5,
            },
        ]
        result = dashboard.build_guided_observability(
            events,
            CONFIGURATION,
            {"waiting-message": "pending"},
            now=360,
        )
        interaction = result["interactions"][0]
        self.assertEqual(interaction["sender"], "Family")
        self.assertEqual(interaction["source_confidence"], "oldest_first")
        self.assertEqual(interaction["outcome"], "queued")
        self.assertEqual(interaction["outcome_label"], "Approved · waiting")
        self.assertEqual(interaction["stages"][-1], {"label": "Waiting", "state": "current"})

    def test_approving_outbox_is_attention_not_pending(self):
        events = [
            {
                "type": "guided_session_started",
                "ts": 100,
                "session_id": "approval-session",
                "flow": "standalone",
            },
            {
                "type": "guided_approved",
                "ts": 110,
                "session_id": "approval-session",
                "message_id": MESSAGE_ID,
            },
        ]
        result = dashboard.build_guided_observability(
            events,
            CONFIGURATION,
            {MESSAGE_ID: "approving"},
            now=120,
        )
        interaction = result["interactions"][0]
        self.assertEqual(interaction["outcome"], "needs_attention")
        self.assertEqual(interaction["stages"][-1]["label"], "Send failed")

    def test_playback_only_is_complete_and_excluded_from_reply_rate(self):
        events = [
            {
                "type": "received",
                "protocol": "p2p-v1",
                "ts": 100,
                "file": "incoming.wav",
                "pair_id": PAIR_ID,
                "origin_device": ORIGIN_DEVICE,
                "recipient_device": LOCAL_DEVICE,
                "message_id": INBOUND_MESSAGE_ID,
            },
            {
                "type": "guided_session_started",
                "ts": 110,
                "session_id": "playback-session",
                "flow": "reply",
                "source_file": "incoming.wav",
            },
            {
                "type": "guided_inbound_played",
                "ts": 120,
                "session_id": "playback-session",
            },
            {
                "type": "guided_playback_only",
                "ts": 121,
                "session_id": "playback-session",
            },
        ]
        result = dashboard.build_guided_observability(
            events, CONFIGURATION, now=400
        )
        self.assertEqual(result["behavior"]["reply_sessions"], 0)
        self.assertIsNone(result["behavior"]["reply_rate"])
        interaction = result["interactions"][0]
        self.assertEqual(interaction["outcome"], "played_only")
        self.assertEqual(interaction["outcome_label"], "Played")
        self.assertIn("Playback complete", interaction["journey"])


if __name__ == "__main__":
    unittest.main()
