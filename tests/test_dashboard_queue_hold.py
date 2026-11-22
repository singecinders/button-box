import hashlib
import json
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock


import messagebox.dashboard.app as dashboard
from messagebox.peer_config import PeerStore, new_configuration
from messagebox.played_history import archive_played_file, played_history_lock


class DashboardQueueHoldTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.queue = self.root / "queue"
        self.hold = self.queue / ".hold"
        self.trash = self.queue / ".trash"
        self.played = self.queue / ".played"
        for path in (self.queue, self.hold, self.trash, self.played):
            path.mkdir(parents=True, exist_ok=True)

        self.originals = {
            name: getattr(dashboard, name)
            for name in (
                "QUEUE_DIR",
                "HOLD_DIR",
                "TRASH_DIR",
                "PLAYED_DIR",
                "EVENTS_FILE",
                "PEER_FILE",
                "PEER_RECEIPTS_DIR",
                "OUTBOX_DIR",
                "RING_REQUEST_FILE",
            )
        }
        self.pair_id = "33" * 16
        self.origin = "22" * 16
        self.recipient = "11" * 16
        self.message_id = "44" * 16
        self.configuration = new_configuration(
            local_device=self.recipient,
            peer_device=self.origin,
            local_node={"id": "local-node", "address": "100.64.0.2"},
            peer_node={"id": "peer-node", "address": "100.64.0.1"},
            peer_label="Family",
            paired_at=1,
            pair_id=self.pair_id,
            secret="55" * 32,
        )
        dashboard.QUEUE_DIR = str(self.queue)
        dashboard.HOLD_DIR = str(self.hold)
        dashboard.TRASH_DIR = str(self.trash)
        dashboard.PLAYED_DIR = str(self.played)
        dashboard.EVENTS_FILE = str(self.root / "events.jsonl")
        dashboard.PEER_FILE = self.root / "peer.json"
        dashboard.PEER_RECEIPTS_DIR = self.root / "listened"
        dashboard.OUTBOX_DIR = str(self.root / "outbox")
        dashboard.RING_REQUEST_FILE = str(self.root / "ring-request")
        dashboard.PUBLIC_MESSAGES.clear()
        dashboard.PUBLIC_MESSAGE_REVERSE.clear()
        PeerStore(dashboard.PEER_FILE).create(self.configuration)

    def tearDown(self):
        for name, value in self.originals.items():
            setattr(dashboard, name, value)
        self.temporary.cleanup()

    def post(self, path):
        handler = dashboard.Handler.__new__(dashboard.Handler)
        handler.path = path
        handler.headers = {"Host": "button-box.local"}
        handler.client_address = ("192.168.1.20", 12345)
        handler.local_host = "button-box.local"
        response = {}

        def send(code, body, ctype="application/json"):
            response.update(code=code, body=json.loads(body), ctype=ctype)

        handler._send = send
        handler.do_POST()
        return response

    def make_message(self, name="1000-message.wav"):
        wav = self.queue / name
        with wave.open(str(wav), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"\x00\x00" * 8000)
        Path(str(wav) + ".json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "protocol": "p2p-v1",
                    "pair_id": self.pair_id,
                    "origin_device": self.origin,
                    "recipient_device": self.recipient,
                    "message_id": self.message_id,
                    "reply_to": None,
                    "created_at": 1,
                    "received_at": 1,
                    "media_type": "ogg-opus",
                }
            )
        )
        key = hashlib.sha256(
            "\0".join((self.pair_id, self.origin, self.message_id)).encode("ascii")
        ).hexdigest()
        record_dir = self.root / "state" / "peer-inbox" / "records"
        record_dir.mkdir(parents=True, exist_ok=True)
        (record_dir / f"{key}.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "state": "committed",
                    "pair_id": self.pair_id,
                    "origin_device": self.origin,
                    "recipient_device": self.recipient,
                    "message_id": self.message_id,
                    "queue_file": name,
                }
            ),
            encoding="utf-8",
        )
        Path(dashboard.EVENTS_FILE).write_text(
            json.dumps(
                {
                    "type": "received",
                    "protocol": "p2p-v1",
                    "ts": 1.0,
                    "file": name,
                    "pair_id": self.pair_id,
                    "origin_device": self.origin,
                    "recipient_device": self.recipient,
                    "message_id": self.message_id,
                    "dur": 1.0,
                }
            )
            + "\n"
        )
        return wav

    def archive_message(self, name="1000-message.wav", played_at=2_000_000_000):
        wav = self.make_message(name)
        return archive_played_file(self.queue, wav, played_at=played_at)

    def token(self, kind="queue", name="1000-message.wav"):
        return dashboard.public_message_token(kind, name)

    def test_ring_request_is_idempotent_until_button_service_consumes_it(self):
        request = Path(dashboard.RING_REQUEST_FILE)

        first = self.post("/api/ring")
        first_inode = request.stat().st_ino
        second = self.post("/api/ring")

        self.assertEqual(
            first,
            {
                "code": 202,
                "body": {"ok": True, "status": "queued"},
                "ctype": "application/json",
            },
        )
        self.assertEqual(second, first)
        self.assertEqual(request.stat().st_ino, first_inode)

    def test_hold_removes_message_from_player_queue_and_resume_restores_it(self):
        wav = self.make_message()
        sidecar = Path(str(wav) + ".json")

        self.assertEqual(self.post(f"/api/hold?f={self.token()}")["code"], 200)
        self.assertFalse(wav.exists())
        self.assertFalse(sidecar.exists())
        self.assertTrue((self.hold / wav.name).exists())
        self.assertTrue((self.hold / (wav.name + ".json")).exists())

        data = dashboard.build_data()
        self.assertEqual(data["queue"], [])
        self.assertEqual(len(data["hold"]), 1)
        self.assertEqual(data["hold"][0]["sender"], "Family")
        self.assertEqual(data["hold"][0]["chat"], "Family")

        hold_token = data["hold"][0]["token"]
        self.assertEqual(self.post(f"/api/resume?f={hold_token}")["code"], 200)
        self.assertTrue(wav.exists())
        self.assertTrue(sidecar.exists())
        self.assertFalse((self.hold / wav.name).exists())
        self.assertEqual(dashboard.list_wavs(str(self.queue))[0]["file"], wav.name)

    def test_build_data_uses_pair_scoped_events_and_pending_receipts(self):
        self.make_message()
        with Path(dashboard.EVENTS_FILE).open("a", encoding="utf-8") as output:
            output.write(
                json.dumps(
                    {
                        "type": "sent",
                        "ts": 2.0,
                        "pair_id": self.pair_id,
                        "target": self.origin,
                        "message_id": self.message_id,
                        "dur": 1.0,
                    }
                )
                + "\n"
            )
            output.write(
                json.dumps(
                    {
                        "type": "listen_receipt",
                        "ts": 3.0,
                        "listener": "Family",
                        "pair_id": self.pair_id,
                        "message_id": self.message_id,
                    }
                )
                + "\n"
            )
            output.write(
                json.dumps(
                    {
                        "type": "received",
                        "ts": 4.0,
                        "file": "legacy.wav",
                        "chat": "private-legacy-chat",
                    }
                )
                + "\n"
            )
        receipts = dashboard.peer_receipt_store()
        self.assertTrue(
            receipts.track_sent(self.configuration, self.message_id, sent_at=1)
        )
        self.assertEqual(
            receipts.ingest_played(
                {
                    "version": 1,
                    "pair_id": self.pair_id,
                    "origin_device": self.origin,
                    "recipient_device": self.recipient,
                    "message_id": self.message_id,
                    "played_at": 3.0,
                },
                self.configuration,
                fallback_clip="fallback.wav",
            ),
            "created",
        )

        data = dashboard.build_data()

        self.assertEqual(data["cards"]["sent_total"], 1)
        self.assertEqual(data["cards"]["recv_total"], 1)
        self.assertEqual(data["cards"]["listened"], 1)
        self.assertEqual(data["cards"]["listened_pending"], 1)
        self.assertEqual(data["by_chat_in"], [("Family", 1)])
        self.assertEqual(data["by_chat_out"], [("Family", 1)])
        rendered = json.dumps(data)
        for private in (
            self.pair_id,
            self.origin,
            self.recipient,
            self.message_id,
            "private-legacy-chat",
        ):
            self.assertNotIn(private, rendered)

    def test_dashboard_move_waits_for_replay_history_transition(self):
        wav = self.make_message()
        started = threading.Event()
        finished = threading.Event()
        response = {}

        def hold_message():
            started.set()
            response.update(self.post(f"/api/hold?f={self.token()}"))
            finished.set()

        with played_history_lock(self.queue):
            thread = threading.Thread(target=hold_message)
            thread.start()
            self.assertTrue(started.wait(1))
            self.assertFalse(finished.wait(0.1))
            self.assertTrue(wav.exists())

        self.assertTrue(finished.wait(1))
        thread.join()
        self.assertEqual(response["code"], 200)
        self.assertFalse(wav.exists())
        self.assertTrue((self.hold / wav.name).exists())

    def test_destination_conflict_does_not_overwrite_or_lose_message(self):
        wav = self.make_message()
        destination = self.hold / wav.name
        destination.write_bytes(b"existing")

        response = self.post(f"/api/hold?f={self.token()}")

        self.assertEqual(response["code"], 409)
        self.assertTrue(wav.exists())
        self.assertEqual(destination.read_bytes(), b"existing")

    def test_resume_rolls_sidecar_back_if_wav_move_fails(self):
        wav = self.make_message()
        self.assertEqual(self.post(f"/api/hold?f={self.token()}")["code"], 200)
        held_wav = self.hold / wav.name
        held_meta = self.hold / (wav.name + ".json")
        real_replace = dashboard.os.replace

        def replace(source, destination):
            if Path(source) == held_wav and Path(destination) == wav:
                raise OSError("simulated move failure")
            return real_replace(source, destination)

        with mock.patch.object(dashboard.os, "replace", side_effect=replace):
            response = self.post(f"/api/resume?f={self.token('hold')}")

        self.assertEqual(response["code"], 500)
        self.assertTrue(held_wav.exists())
        self.assertTrue(held_meta.exists())
        self.assertFalse(wav.exists())
        self.assertFalse(Path(str(wav) + ".json").exists())

    def test_held_audio_remains_streamable_from_dashboard(self):
        wav = self.make_message()
        expected = wav.read_bytes()
        self.assertEqual(self.post(f"/api/hold?f={self.token()}")["code"], 200)
        handler = dashboard.Handler.__new__(dashboard.Handler)
        handler.path = f"/audio/{self.token('hold')}?hold=1"
        handler.headers = {"Host": "button-box.local"}
        handler.client_address = ("192.168.1.20", 12345)
        handler.local_host = "button-box.local"
        response = {}

        def send(code, body, ctype="application/json"):
            response.update(code=code, body=body, ctype=ctype)

        handler._send = send
        handler.do_GET()
        self.assertEqual(response, {"code": 200, "body": expected, "ctype": "audio/wav"})

    def test_recently_played_is_newest_first_safe_and_requeues_once(self):
        self.archive_message("1000-audio.wav", played_at=2_000_000_000)
        newer = self.archive_message("1001-video.wav", played_at=2_000_000_001)
        newer_metadata = json.loads(Path(f"{newer}.json").read_text(encoding="utf-8"))
        newer_metadata["media_type"] = "video"
        Path(f"{newer}.json").write_text(json.dumps(newer_metadata), encoding="utf-8")

        data = dashboard.build_data()
        self.assertEqual(
            [item["media_kind"] for item in data["recently_played"]],
            ["voice_message", "voice_message"],
        )
        self.assertEqual(data["recently_played"][0]["sender"], "Family")
        self.assertEqual(data["recently_played"][0]["chat"], "Family")
        self.assertEqual(data["recently_played"][0]["ts"], 2_000_000_001)
        self.assertNotIn("file", data["recently_played"][0])
        token = data["recently_played"][0]["token"]

        responses = []
        threads = [
            threading.Thread(
                target=lambda: responses.append(self.post(f"/api/requeue?f={token}"))
            )
            for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual([response["code"] for response in responses], [200] * 4)
        queued_files = list(self.queue.glob("*.wav"))
        self.assertEqual(len(queued_files), 1)
        queued = queued_files[0]
        self.assertNotEqual(queued.name, newer.name)
        self.assertEqual(queued.read_bytes(), newer.read_bytes())
        queued_metadata = json.loads(
            Path(f"{queued}.json").read_text(encoding="utf-8")
        )
        self.assertEqual(queued_metadata["pair_id"], self.pair_id)
        self.assertEqual(queued_metadata["origin_device"], self.origin)
        self.assertEqual(queued_metadata["message_id"], self.message_id)
        self.assertEqual(queued_metadata["replay_history_file"], newer.name)

        dashboard.PUBLIC_MESSAGES.clear()
        dashboard.PUBLIC_MESSAGE_REVERSE.clear()
        refreshed = dashboard.build_data()
        self.assertEqual(
            [item["media_kind"] for item in refreshed["recently_played"]],
            ["voice_message"],
        )
        self.assertEqual(len(refreshed["queue"]), 1)
        self.assertEqual(refreshed["queue"][0]["sender"], "Family")
        self.assertEqual(refreshed["queue"][0]["chat"], "Family")
        self.assertFalse(refreshed["queue"][0]["sender"].startswith("?"))

    def test_replay_identity_survives_archival_and_pair_generation_change(self):
        archived = self.archive_message("1000-original.wav", played_at=2_000_000_000)
        self.assertEqual(self.post(f"/api/requeue?f={self.token('played', archived.name)}")["code"], 200)
        replay = next(self.queue.glob("*.wav"))
        reply_id = "77" * 16
        for event in (
            {"type": "guided_session_started", "ts": 2_000_000_010, "session_id": "replay-session", "flow": "reply", "source_file": replay.name, "source_pair_id": self.pair_id, "source_origin_device": self.origin, "source_message_id": self.message_id, "source_received_at": 1},
            {"type": "guided_inbound_played", "ts": 2_000_000_011, "session_id": "replay-session"},
            {"type": "guided_approved", "ts": 2_000_000_012, "session_id": "replay-session", "flow": "reply", "message_id": reply_id},
            {"type": "sent", "ts": 2_000_000_013, "pair_id": self.pair_id, "target": self.origin, "message_id": reply_id},
            {"type": "listen_receipt", "ts": 2_000_000_014, "pair_id": self.pair_id, "message_id": reply_id, "listener": "Family"},
        ):
            dashboard.log_event(**event)
        archive_played_file(self.queue, replay, played_at=2_000_000_015)
        replacement = new_configuration(
            local_device=self.recipient,
            peer_device=self.origin,
            local_node={"id": "local-node", "address": "100.64.0.2"},
            peer_node={"id": "peer-node", "address": "100.64.0.1"},
            peer_label="New peer",
            paired_at=2,
            pair_id="66" * 16,
            secret="66" * 32,
        )
        PeerStore(dashboard.PEER_FILE).replace(replacement, expected_pair_id=self.pair_id)

        interaction = dashboard.build_data()["interactions"][0]
        self.assertEqual(interaction["source_confidence"], "exact")
        self.assertEqual(interaction["chat"], "Removed peer")
        self.assertEqual(interaction["sender"], "Removed peer")
        self.assertEqual(interaction["outcome"], "delivered")
        self.assertEqual(interaction["listeners"], ["Removed peer"])
        self.assertIsNotNone(interaction["wait_to_play_s"])

    def test_missing_played_media_is_visible_but_unavailable(self):
        archived = self.archive_message(played_at=2_000_000_000)
        archived.unlink()
        item = dashboard.build_data()["recently_played"][0]
        self.assertFalse(item["available"])
        response = self.post(f"/api/requeue?f={item['token']}")
        self.assertEqual(response["code"], 409)
        self.assertEqual(response["body"]["error"], "Audio is no longer available")

    def test_played_audio_stream_uses_opaque_token(self):
        archived = self.archive_message(played_at=2_000_000_000)
        item = dashboard.build_data()["recently_played"][0]
        handler = dashboard.Handler.__new__(dashboard.Handler)
        handler.path = f"/audio/{item['token']}?played=1"
        handler.headers = {"Host": "button-box.local"}
        handler.client_address = ("192.168.1.20", 12345)
        handler.local_host = "button-box.local"
        response = {}
        handler._send = lambda code, body, ctype="application/json": response.update(
            code=code, body=body, ctype=ctype
        )

        handler.do_GET()

        self.assertEqual(response["code"], 200)
        self.assertEqual(response["body"], archived.read_bytes())
        self.assertEqual(response["ctype"], "audio/wav")

    def test_expired_played_token_cannot_stream_or_requeue(self):
        archived = self.archive_message(played_at=100)
        token = dashboard.public_message_token("played", archived.name)
        handler = dashboard.Handler.__new__(dashboard.Handler)
        handler.path = f"/audio/{token}?played=1"
        handler.headers = {"Host": "button-box.local"}
        handler.client_address = ("192.168.1.20", 12345)
        handler.local_host = "button-box.local"
        response = {}
        handler._send = lambda code, body, ctype="application/json": response.update(
            code=code, body=body, ctype=ctype
        )

        with mock.patch(
            "messagebox.played_history.time.time",
            return_value=100 + 14 * 86400 + 1,
        ):
            handler.do_GET()
            requeue = self.post(f"/api/requeue?f={token}")

        self.assertEqual(response["code"], 404)
        self.assertEqual(requeue["code"], 409)
        self.assertFalse(archived.exists())

    def test_dashboard_serves_static_assets(self):
        expected_types = {
            "/": "text/html; charset=utf-8",
            "/static/app.js": "text/javascript; charset=utf-8",
            "/static/styles.css": "text/css; charset=utf-8",
        }

        for path, expected_type in expected_types.items():
            with self.subTest(path=path):
                handler = dashboard.Handler.__new__(dashboard.Handler)
                handler.path = path
                handler.headers = {"Host": "button-box.local"}
                handler.client_address = ("192.168.1.20", 12345)
                handler.local_host = "button-box.local"
                response = {}
                handler._send = lambda code, body, ctype: response.update(
                    code=code, body=body, ctype=ctype
                )

                handler.do_GET()

                self.assertEqual(response["code"], 200)
                self.assertTrue(response["body"])
                self.assertEqual(response["ctype"], expected_type)

if __name__ == "__main__":
    unittest.main()
