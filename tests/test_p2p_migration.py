import importlib.util
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/install/p2p_migrate.py"
SPEC = importlib.util.spec_from_file_location("p2p_migrate", SCRIPT)
p2p_migrate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p2p_migrate)

PAIR_ID = "11" * 16
LOCAL_DEVICE = "22" * 16
PEER_DEVICE = "33" * 16
SECRET = "55" * 32
WIFI_PROOFS = [
    "wlan0_nm_active",
    "wlan0_non_ap",
    "wlan0_ipv4",
    "wlan0_default_route",
    "approved_dns",
    "wlan0_https_204",
]


def identifier(value):
    return f"{value:02x}" * 16


def encoded(document):
    return (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode()


def peer_configuration(**changes):
    document = {
        "version": 1,
        "revision": 1,
        "pair_id": PAIR_ID,
        "local_device": LOCAL_DEVICE,
        "peer_device": PEER_DEVICE,
        "local_node": {"id": "node-local", "address": "100.64.0.1"},
        "peer_node": {"id": "node-peer", "address": "100.64.0.2"},
        "peer_label": "Peer",
        "secret": SECRET,
        "paired_at": 1,
    }
    document.update(changes)
    return document


def job_document(message_id, **changes):
    document = {
        "version": 2,
        "message_id": message_id,
        "pair_id": PAIR_ID,
        "origin_device": LOCAL_DEVICE,
        "recipient": PEER_DEVICE,
        "reply_to": None,
        "flow_kind": "standalone",
        "duration": 1.25,
        "state": "pending",
        "created_at": 100,
        "attempts": 0,
        "audio_sha256": "66" * 32,
        "session_id": None,
    }
    document.update(changes)
    return document


def sidecar(message_id, **changes):
    document = {
        "version": 2,
        "protocol": "p2p-v1",
        "pair_id": PAIR_ID,
        "origin_device": PEER_DEVICE,
        "recipient_device": LOCAL_DEVICE,
        "message_id": message_id,
        "reply_to": None,
        "created_at": 100,
        "received_at": 101,
        "media_type": "ogg-opus",
    }
    document.update(changes)
    return document


def onboarding_state(phase="PEER_READY"):
    proofs = WIFI_PROOFS + (["peer_paired"] if phase == "PEER_READY" else [])
    if phase not in {"PEER_PENDING", "PEER_READY"}:
        proofs = []
    return {
        "version": 1,
        "phase": phase,
        "safe_error": None,
        "generation": 1,
        "dispatched_generation": 1,
        "transitions": [
            {"phase": "WIFI_SELECT", "at": 1},
            {"phase": phase, "at": 2},
        ],
        "proofs": proofs,
        "updated_at": 2,
    }


def peer_setup_state(**changes):
    document = {
        "version": 1,
        "status": "testing",
        "pair_id": PAIR_ID,
        "origin_device": PEER_DEVICE,
        "target_device": PEER_DEVICE,
        "peer_label": "Peer",
        "started_at": 100,
        "proof": {
            "received": False,
            "played": False,
            "replied": False,
            "received_file": None,
            "session_id": None,
            "message_id": None,
        },
    }
    document.update(changes)
    return document


class Systemctl:
    def __init__(self, *, missing=()):
        self.states = {unit: "disabled" for unit in p2p_migrate.LEGACY_UNITS}
        self.missing = set(missing)
        self.commands = []
        self.failure = None

    def fail(self, operation, unit=None):
        self.failure = (operation, unit)

    def __call__(self, command, **unused):
        self.commands.append(command[:])
        operation = command[1]
        unit = command[2] if len(command) > 2 else None
        if self.failure == (operation, unit):
            raise subprocess.CalledProcessError(1, command)
        if operation == "is-enabled":
            if unit in self.missing:
                return subprocess.CompletedProcess(command, 1, "not-found\n", "")
            status = self.states[unit]
            return subprocess.CompletedProcess(
                command, 0 if status.startswith("enabled") else 1, status + "\n", ""
            )
        if operation == "stop":
            return subprocess.CompletedProcess(command, 0, "", "")
        if operation == "disable":
            self.states[unit] = "disabled"
            return subprocess.CompletedProcess(command, 0, "", "")
        if operation == "daemon-reload":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(f"unexpected command: {command}")


class MigrationFixture:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.preserved = {
            "var/lib/messagebox/state/peer.json": encoded(peer_configuration()),
            "var/lib/messagebox/state/peer-onboarding.json": encoded(peer_setup_state()),
            "var/lib/messagebox/state/peer-listened-receipts/played.json": b'{"played":true}\n',
            "var/lib/messagebox/state/peer-receipt-outbox/receipt.json": b'{"receipt":true}\n',
            "var/lib/messagebox/state/peer-inbox/records/current.json": b'{"published":true}\n',
            "var/lib/messagebox/peer-pairing/session.json": b'{"pairing":true}\n',
            "var/lib/messagebox-settings/settings.json": b'{"volume":4}\n',
            "etc/comitup.conf": b"[wifi]\nssid=private\n",
            "etc/messagebox/audio.json": b'{"microphone":"mic"}\n',
            "var/lib/messagebox/inventory-id": b"box-123\n",
        }
        for relative, content in self.preserved.items():
            self.write(relative, content)
        self.clean_environment = (
            b"MSGBOX_MIC_DEV=plughw:CARD=mic,DEV=0\n"
            b"# MSGBOX_WACLI_DOCUMENTATION=is-not-an-assignment\n"
            b"MSGBOX_WACLI_NOT_AN_ASSIGNMENT\n"
            b"MSGBOX_SPK_DEV=plughw:CARD=Device,DEV=0\n"
            b"OTHER=MSGBOX_WACLI_WEBHOOK_SECRET\n"
        )
        self.environment = self.clean_environment
        self.write("etc/messagebox/env", self.environment, mode=0o640)

    def path(self, absolute):
        return self.root / absolute.removeprefix("/")

    def write(self, relative, content=b"legacy\n", *, mode=0o600):
        path = self.root / relative.removeprefix("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(mode)
        return path

    def enable_wacli_environment(self):
        self.environment = (
            b"MSGBOX_MIC_DEV=plughw:CARD=mic,DEV=0\n"
            b"MSGBOX_WACLI_WEBHOOK_SECRET=do-not-log-this\n"
            b"export MSGBOX_WACLI_WEBHOOK_URL=https://private.example/hook\n"
            b"export\tMSGBOX_WACLI_TOKEN=also-private\n"
            b"# MSGBOX_WACLI_DOCUMENTATION=is-not-an-assignment\n"
            b"MSGBOX_WACLI_NOT_AN_ASSIGNMENT\n"
            b"MSGBOX_SPK_DEV=plughw:CARD=Device,DEV=0\n"
            b"OTHER=MSGBOX_WACLI_WEBHOOK_SECRET\n"
        )
        self.write("etc/messagebox/env", self.environment, mode=0o640)

    def write_job(self, message_id, *, audio=None, **changes):
        document = job_document(message_id, **changes)
        relative = f"var/lib/messagebox/outbox/{message_id}.job"
        job_json = self.write(f"{relative}/job.json", encoded(document))
        audio_content = audio if audio is not None else f"audio-{message_id}\n".encode()
        audio_path = self.write(f"{relative}/audio.wav", audio_content)
        return job_json.parent, job_json.read_bytes(), audio_path.read_bytes()

    def queue_file(self, directory, name, content, *, sidecar_document=None):
        prefix = "var/lib/messagebox/queue"
        if directory:
            prefix += f"/{directory}"
        media = self.write(f"{prefix}/{name}", content)
        metadata = None
        if sidecar_document is not None:
            metadata = self.write(f"{prefix}/{name}.json", encoded(sidecar_document))
        return media, metadata

    def legacy_units(self, *, runtime=True):
        targets = p2p_migrate.UNIT_FILES + (p2p_migrate.RUNTIME_FILES if runtime else ())
        for absolute in targets:
            self.write(absolute, b"legacy installed file\n")
        for index, absolute in enumerate(p2p_migrate.WANTS_FILES):
            path = self.path(absolute)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(f"/etc/systemd/system/{p2p_migrate.LEGACY_UNITS[index % 5]}")
        unrelated = self.path(
            "/etc/systemd/system/messagebox.target.wants/messagebox-peer.service"
        )
        unrelated.symlink_to("/etc/systemd/system/messagebox-peer.service")

    def populate_legacy(self):
        directories = (
            "/var/lib/messagebox/wacli",
            "/var/lib/messagebox/whatsapp-pairing",
            "/var/lib/messagebox/state/listened-receipts",
        )
        for index, absolute in enumerate(directories):
            path = self.path(absolute)
            path.mkdir(parents=True, exist_ok=True)
            (path / f"private-{index}").write_bytes(f"private directory {index}\n".encode())
        files = {
            "/var/lib/messagebox/state/contacts.json": b'[{"phone":"private"}]\n',
            "/var/lib/messagebox/state/recipient-onboarding.json": b'{"recipient":"private"}\n',
            "/var/lib/messagebox/state/seen.json": b'{"message":"private"}\n',
            "/var/lib/messagebox/state/onboarding-voice-request.json": b'{"voice":"private"}\n',
            "/var/lib/messagebox-onboarding/state.json": b'{"phase":"RECIPIENT_PENDING"}\n',
            "/usr/local/bin/wacli": b"legacy wacli binary\n",
        }
        for absolute, content in files.items():
            self.write(absolute, content)
        self.write(
            "var/lib/messagebox/state/events.jsonl",
            b'{"type":"received","ts":1,"chat":"private@g.us"}\nnot-json\n',
        )
        self.write("var/lib/messagebox/outbox/legacy.job/job.json", b'{"version":1}\n')
        self.write("var/lib/messagebox/outbox/legacy.job/audio.wav", b"legacy audio\n")
        self.write("var/lib/messagebox/outbox/loose", b"legacy loose\n")
        self.queue_file("", "legacy.wav", b"legacy media\n", sidecar_document={"chat": "1@g.us"})
        self.legacy_units()
        self.enable_wacli_environment()
        return directories, files

    def assert_preserved(self, test_case):
        for relative, content in self.preserved.items():
            test_case.assertEqual((self.root / relative).read_bytes(), content)


class P2PMigrationTests(unittest.TestCase):
    def test_current_generation_without_legacy_evidence_is_a_strict_no_op(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = MigrationFixture(directory)
            job = fixture.write_job(identifier(4))
            media, metadata = fixture.queue_file(
                "", "current.wav", b"current media\n", sidecar_document=sidecar(identifier(5))
            )
            tombstone = fixture.write(
                "var/lib/messagebox/queue/.played/tombstone.wav.json",
                encoded(sidecar(identifier(6))),
            )
            events = (
                encoded({"type": "received", "ts": 1, "protocol": "p2p-v1", "pair_id": PAIR_ID, "origin_device": PEER_DEVICE, "recipient_device": LOCAL_DEVICE, "message_id": identifier(5), "file": "current.wav"})
                + encoded({"type": "guided_session_started", "ts": 2, "flow": "reply", "session_id": "session"})
                + encoded({"type": "played", "ts": 3, "wait_s": 0.5})
            )
            events_path = fixture.write("var/lib/messagebox/state/events.jsonl", events)
            state = fixture.write(
                "var/lib/messagebox-onboarding/state.json", encoded(onboarding_state("PEER_PENDING"))
            )
            request = fixture.write(
                "var/lib/messagebox/state/onboarding-voice-request.json",
                encoded({"version": 1, "enabled": True}),
            )
            systemctl = Systemctl()

            self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))
            self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))

            self.assertEqual(systemctl.commands, [])
            self.assertEqual((job[0] / "job.json").read_bytes(), job[1])
            self.assertEqual((job[0] / "audio.wav").read_bytes(), job[2])
            self.assertEqual(media.read_bytes(), b"current media\n")
            self.assertEqual(json.loads(metadata.read_text()), sidecar(identifier(5)))
            self.assertEqual(json.loads(tombstone.read_text()), sidecar(identifier(6)))
            self.assertEqual(events_path.read_bytes(), events)
            self.assertEqual(state.read_bytes(), encoded(onboarding_state("PEER_PENDING")))
            self.assertEqual(request.read_bytes(), encoded({"version": 1, "enabled": True}))
            self.assertEqual(fixture.path(p2p_migrate.ENV_FILE).read_bytes(), fixture.clean_environment)
            self.assertFalse(fixture.path(p2p_migrate.QUARANTINE_ROOT).exists())
            fixture.assert_preserved(self)

    def test_outbox_auxiliary_temp_is_quarantined_without_valid_job(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = MigrationFixture(directory)
            job, job_content, audio_content = fixture.write_job(identifier(4))
            temporary = fixture.write(f"{job.relative_to(fixture.root)}/job.json.tmp", b"interrupted\n")
            p2p_migrate.migrate(fixture.root, Systemctl())
            self.assertEqual((job / "job.json").read_bytes(), job_content)
            self.assertEqual((job / "audio.wav").read_bytes(), audio_content)
            self.assertFalse(temporary.exists())
            quarantines = list(fixture.path(p2p_migrate.QUARANTINE_ROOT).iterdir())
            self.assertEqual(len(quarantines), 1)
            self.assertTrue((quarantines[0] / temporary.relative_to(fixture.root)).exists())

    def test_phase4_units_preserve_live_p2p_and_selectively_quarantine_legacy(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = MigrationFixture(directory)
            fixture.legacy_units(runtime=False)
            valid_jobs = {}
            for index, state in enumerate(("approving", "pending", "sending", "failed"), 10):
                session_id = "approval-session" if state == "approving" else None
                valid_jobs[state] = fixture.write_job(
                    identifier(index), state=state, session_id=session_id
                )
            old_job = fixture.write_job(identifier(20), pair_id=identifier(90))
            wrong_recipient = fixture.write_job(identifier(21), recipient=identifier(91))
            bad_state = fixture.write_job(identifier(22), state="sent")
            legacy_job = fixture.write_job(identifier(23), version=1)
            loose = fixture.write("var/lib/messagebox/outbox/loose-whatsapp", b"private\n")

            queue_preserved = {}
            queue_legacy = []
            for index, queue_directory in enumerate(
                ("", ".inflight", ".hold", ".trash", ".played", ".incoming"), 30
            ):
                name = f"current-{queue_directory or 'root'}.wav"
                media, metadata = fixture.queue_file(
                    queue_directory,
                    name,
                    f"media-{name}\n".encode(),
                    sidecar_document=sidecar(identifier(index)),
                )
                tombstone = fixture.write(
                    f"var/lib/messagebox/queue/{queue_directory + '/' if queue_directory else ''}tombstone-{index}.wav.json",
                    encoded(sidecar(identifier(index + 20))),
                )
                queue_preserved[str(media.relative_to(fixture.root))] = media.read_bytes()
                queue_preserved[str(metadata.relative_to(fixture.root))] = metadata.read_bytes()
                queue_preserved[str(tombstone.relative_to(fixture.root))] = tombstone.read_bytes()

                old_name = f"old-{index}.wav"
                old_media, old_metadata = fixture.queue_file(
                    queue_directory,
                    old_name,
                    b"old generation media\n",
                    sidecar_document=sidecar(identifier(index + 40), pair_id=identifier(90)),
                )
                queue_legacy.extend((old_media, old_metadata))
            legacy_media, legacy_metadata = fixture.queue_file(
                ".inflight",
                "whatsapp.wav",
                b"whatsapp media\n",
                sidecar_document={"version": 1, "chat": "private@g.us"},
            )
            queue_legacy.extend((legacy_media, legacy_metadata))
            played_lock = fixture.write("var/lib/messagebox/queue/.played.lock", b"")

            current_events = [
                {"type": "received", "ts": 1, "protocol": "p2p-v1", "pair_id": PAIR_ID, "origin_device": PEER_DEVICE, "recipient_device": LOCAL_DEVICE, "message_id": identifier(30), "file": "current-root.wav"},
                {"type": "guided_session_started", "ts": 2, "flow": "reply", "session_id": "session", "source_pair_id": PAIR_ID, "source_origin_device": PEER_DEVICE, "source_message_id": identifier(30)},
                {"type": "guided_inbound_played", "ts": 3, "session_id": "session"},
                {"type": "guided_approved", "ts": 4, "session_id": "session", "message_id": identifier(60)},
                {"type": "sent", "ts": 5, "pair_id": PAIR_ID, "target": PEER_DEVICE, "message_id": identifier(60)},
                {"type": "listen_receipt", "ts": 6, "pair_id": PAIR_ID, "message_id": identifier(60), "listener": "Peer"},
                {"type": "played", "ts": 7, "wait_s": 0.25},
                {"type": "ring", "ts": 8, "source": "new_message"},
            ]
            legacy_events = [
                {"type": "received", "ts": 9, "chat": "private@g.us"},
                {"type": "received", "ts": 10, "sender_jid": "private@s.whatsapp.net"},
                {"type": "sent", "ts": 11, "whatsapp_id": "private"},
                {"type": "received", "ts": 12, "pair_id": identifier(90), "origin_device": PEER_DEVICE},
                {"type": "sent", "ts": 13, "pair_id": PAIR_ID, "target": identifier(90)},
                {"type": "received", "ts": 14, "phone": "private-number"},
            ]
            all_event_lines = [encoded(event) for event in current_events]
            all_event_lines.extend(encoded(event) for event in legacy_events)
            all_event_lines.append(b"malformed legacy row\n")
            events_path = fixture.write(
                "var/lib/messagebox/state/events.jsonl", b"".join(all_event_lines), mode=0o640
            )
            original_events = events_path.read_bytes()
            original_event_mode = stat.S_IMODE(events_path.stat().st_mode)
            original_event_owner = (events_path.stat().st_uid, events_path.stat().st_gid)
            state_content = encoded(onboarding_state("PEER_READY"))
            state = fixture.write("var/lib/messagebox-onboarding/state.json", state_content)
            request_content = encoded({"version": 1, "enabled": True})
            request = fixture.write(
                "var/lib/messagebox/state/onboarding-voice-request.json", request_content
            )
            systemctl = Systemctl(missing={"messagebox-onboarding-nfc.service"})

            quarantine = p2p_migrate.migrate(fixture.root, systemctl)

            self.assertIsNotNone(quarantine)
            self.assertEqual(quarantine.parent, fixture.path(p2p_migrate.QUARANTINE_ROOT))
            self.assertEqual(stat.S_IMODE(quarantine.stat().st_mode), 0o700)
            for state_name, (job_directory, job_content, audio_content) in valid_jobs.items():
                with self.subTest(preserved_job=state_name):
                    self.assertEqual((job_directory / "job.json").read_bytes(), job_content)
                    self.assertEqual((job_directory / "audio.wav").read_bytes(), audio_content)
            for job_directory, _job_content, _audio_content in (
                old_job,
                wrong_recipient,
                bad_state,
                legacy_job,
            ):
                self.assertFalse(job_directory.exists())
                self.assertTrue((quarantine / job_directory.relative_to(fixture.root)).is_dir())
            self.assertFalse(loose.exists())
            self.assertEqual(
                (quarantine / loose.relative_to(fixture.root)).read_bytes(), b"private\n"
            )

            for relative, content in queue_preserved.items():
                with self.subTest(preserved_queue=relative):
                    self.assertEqual((fixture.root / relative).read_bytes(), content)
            for path in queue_legacy:
                self.assertFalse(path.exists())
                self.assertTrue((quarantine / path.relative_to(fixture.root)).is_file())
            self.assertEqual(played_lock.read_bytes(), b"")
            self.assertEqual(
                (fixture.root / "var/lib/messagebox/state/peer-inbox/records/current.json").read_bytes(),
                b'{"published":true}\n',
            )
            self.assertEqual(
                (fixture.root / "var/lib/messagebox/state/peer-listened-receipts/played.json").read_bytes(),
                b'{"played":true}\n',
            )

            self.assertEqual(events_path.read_bytes(), b"".join(encoded(event) for event in current_events))
            self.assertEqual(
                (quarantine / events_path.relative_to(fixture.root)).read_bytes(), original_events
            )
            self.assertEqual(stat.S_IMODE(events_path.stat().st_mode), original_event_mode)
            self.assertEqual(
                (events_path.stat().st_uid, events_path.stat().st_gid), original_event_owner
            )
            self.assertEqual(state.read_bytes(), state_content)
            self.assertEqual(request.read_bytes(), request_content)
            fixture.assert_preserved(self)
            for absolute in p2p_migrate.UNIT_FILES:
                self.assertFalse(fixture.path(absolute).exists())
            for absolute in p2p_migrate.WANTS_FILES:
                self.assertFalse(fixture.path(absolute).is_symlink())
            self.assertTrue(
                fixture.path(
                    "/etc/systemd/system/messagebox.target.wants/messagebox-peer.service"
                ).is_symlink()
            )
            self.assertEqual(systemctl.commands[-1], ["systemctl", "daemon-reload"])
            self.assertFalse(any(command[1] in {"start", "enable"} for command in systemctl.commands))

            commands = systemctl.commands[:]
            quarantines = list(quarantine.parent.iterdir())
            self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))
            self.assertEqual(systemctl.commands, commands)
            self.assertEqual(list(quarantine.parent.iterdir()), quarantines)
            for relative, content in queue_preserved.items():
                self.assertEqual((fixture.root / relative).read_bytes(), content)
            fixture.assert_preserved(self)

    def test_full_legacy_migration_quarantines_private_state_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = MigrationFixture(directory)
            directories, files = fixture.populate_legacy()
            original_events = fixture.path(p2p_migrate.EVENTS_PATH).read_bytes()
            systemctl = Systemctl(missing={"messagebox-onboarding-nfc.service"})

            quarantine = p2p_migrate.migrate(fixture.root, systemctl)

            self.assertIsNotNone(quarantine)
            self.assertRegex(quarantine.name, rf"^\d{{8}}T\d{{6}}\.\d{{6}}Z-{os.getpid()}$")
            self.assertEqual(quarantine.stat().st_uid, os.geteuid())
            for absolute in directories:
                source = fixture.path(absolute)
                moved = quarantine / absolute.removeprefix("/")
                self.assertFalse(source.exists())
                self.assertTrue(moved.is_dir())
                self.assertEqual(
                    list(moved.iterdir())[0].read_bytes(),
                    f"private directory {directories.index(absolute)}\n".encode(),
                )
            for absolute, content in files.items():
                self.assertFalse(fixture.path(absolute).exists())
                self.assertEqual((quarantine / absolute.removeprefix("/")).read_bytes(), content)
            self.assertEqual(fixture.path(p2p_migrate.EVENTS_PATH).read_bytes(), b"")
            self.assertEqual(
                (quarantine / p2p_migrate.EVENTS_PATH.removeprefix("/")).read_bytes(),
                original_events,
            )
            self.assertEqual(list(fixture.path(p2p_migrate.OUTBOX_PATH).iterdir()), [])
            self.assertEqual(list(fixture.path(p2p_migrate.QUEUE_PATH).iterdir()), [])
            for absolute in p2p_migrate.UNIT_FILES + p2p_migrate.RUNTIME_FILES:
                self.assertFalse(fixture.path(absolute).exists())
            for absolute in p2p_migrate.WANTS_FILES:
                self.assertFalse(fixture.path(absolute).is_symlink())
            self.assertEqual(
                fixture.path(p2p_migrate.ENV_FILE).read_bytes(), fixture.clean_environment
            )
            env_stat = fixture.path(p2p_migrate.ENV_FILE).stat()
            self.assertEqual(stat.S_IMODE(env_stat.st_mode), 0o640)
            self.assertEqual(env_stat.st_uid, os.geteuid())
            self.assertEqual(env_stat.st_gid, os.getegid())
            fixture.assert_preserved(self)
            for unit in p2p_migrate.LEGACY_UNITS:
                if unit == "messagebox-onboarding-nfc.service":
                    self.assertNotIn(["systemctl", "stop", unit], systemctl.commands)
                else:
                    stop = systemctl.commands.index(["systemctl", "stop", unit])
                    disable = systemctl.commands.index(["systemctl", "disable", unit])
                    self.assertLess(stop, disable)

            commands = systemctl.commands[:]
            quarantines = list(quarantine.parent.iterdir())
            self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))
            self.assertEqual(systemctl.commands, commands)
            self.assertEqual(list(quarantine.parent.iterdir()), quarantines)
            fixture.assert_preserved(self)

    def test_onboarding_preserves_every_valid_phase_and_rejects_legacy(self):
        cases = (
            ("PEER_PENDING", True),
            ("PEER_READY", True),
            ("WIFI_SELECT", True),
            ("WIFI_CONNECTING", True),
            ("WIFI_ASSOCIATED", True),
            ("WIFI_FAILED", True),
            ("RECIPIENT_READY", False),
        )
        for phase, preserve in cases:
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                fixture = MigrationFixture(directory)
                document = onboarding_state(phase)
                if phase == "WIFI_FAILED":
                    document["safe_error"] = "ASSOCIATION_FAILED"
                state = fixture.write(
                    "var/lib/messagebox-onboarding/state.json", encoded(document)
                )
                systemctl = Systemctl()

                quarantine = p2p_migrate.migrate(fixture.root, systemctl)

                if preserve:
                    self.assertIsNone(quarantine)
                    self.assertEqual(state.read_bytes(), encoded(document))
                    self.assertEqual(systemctl.commands, [])
                else:
                    self.assertIsNotNone(quarantine)
                    self.assertFalse(state.exists())
                    self.assertEqual(
                        (quarantine / state.relative_to(fixture.root)).read_bytes(),
                        encoded(document),
                    )

    def test_voice_request_requires_exact_request_and_current_proof_context(self):
        cases = (
            ("valid", peer_setup_state(), True),
            ("old-pair", peer_setup_state(pair_id=identifier(90)), False),
            ("wrong-origin", peer_setup_state(origin_device=identifier(90)), False),
            ("invalid-proof", peer_setup_state(proof={}), False),
        )
        for name, setup, preserve in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                fixture = MigrationFixture(directory)
                fixture.write("var/lib/messagebox/state/peer-onboarding.json", encoded(setup))
                request = fixture.write(
                    "var/lib/messagebox/state/onboarding-voice-request.json",
                    encoded({"version": 1, "enabled": True}),
                )

                quarantine = p2p_migrate.migrate(fixture.root, Systemctl())

                if preserve:
                    self.assertIsNone(quarantine)
                    self.assertTrue(request.exists())
                else:
                    self.assertIsNotNone(quarantine)
                    self.assertFalse(request.exists())
                    self.assertTrue((quarantine / request.relative_to(fixture.root)).is_file())
                self.assertEqual(
                    fixture.path(p2p_migrate.PEER_SETUP_PATH).read_bytes(), encoded(setup)
                )

        with tempfile.TemporaryDirectory() as directory:
            fixture = MigrationFixture(directory)
            request = fixture.write(
                "var/lib/messagebox/state/onboarding-voice-request.json",
                encoded({"version": 1, "enabled": False}),
            )
            quarantine = p2p_migrate.migrate(fixture.root, Systemctl())
            self.assertIsNotNone(quarantine)
            self.assertFalse(request.exists())

    def test_environment_is_independent_evidence_and_scrub_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = MigrationFixture(directory)
            fixture.enable_wacli_environment()
            env = fixture.path(p2p_migrate.ENV_FILE)
            before = env.stat()
            systemctl = Systemctl(missing=set(p2p_migrate.LEGACY_UNITS))

            self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))

            self.assertEqual(env.read_bytes(), fixture.clean_environment)
            self.assertEqual(stat.S_IMODE(env.stat().st_mode), stat.S_IMODE(before.st_mode))
            self.assertEqual((env.stat().st_uid, env.stat().st_gid), (before.st_uid, before.st_gid))
            self.assertFalse(fixture.path(p2p_migrate.QUARANTINE_ROOT).exists())
            commands = systemctl.commands[:]
            self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))
            self.assertEqual(systemctl.commands, commands)
            self.assertEqual(env.read_bytes(), fixture.clean_environment)

    def test_environment_scrub_resumes_immediately_before_and_after_replace(self):
        for after_replace in (False, True):
            with self.subTest(after_replace=after_replace), tempfile.TemporaryDirectory() as directory:
                fixture = MigrationFixture(directory)
                fixture.enable_wacli_environment()
                fixture.write("var/lib/messagebox/state/contacts.json", b"private\n")
                fixture.write(p2p_migrate.UNIT_FILES[0], b"legacy unit\n")
                env = fixture.path(p2p_migrate.ENV_FILE)
                original_replace = os.replace

                def interrupted_replace(source, destination):
                    if (
                        Path(destination) == env
                        and Path(source).name.startswith(".messagebox-p2p-env.")
                    ):
                        if after_replace:
                            original_replace(source, destination)
                        raise OSError("interrupted environment replacement")
                    return original_replace(source, destination)

                with mock.patch.object(p2p_migrate.os, "replace", side_effect=interrupted_replace):
                    with self.assertRaisesRegex(OSError, "interrupted environment replacement"):
                        p2p_migrate.migrate(fixture.root, Systemctl())

                expected = fixture.clean_environment if after_replace else fixture.environment
                self.assertEqual(env.read_bytes(), expected)
                self.assertFalse(fixture.path(p2p_migrate.UNIT_FILES[0]).exists())
                quarantine_root = fixture.path(p2p_migrate.QUARANTINE_ROOT)
                quarantines = list(quarantine_root.iterdir())
                self.assertEqual(len(quarantines), 1)
                systemctl = Systemctl(missing=set(p2p_migrate.LEGACY_UNITS))

                self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))
                self.assertEqual(env.read_bytes(), fixture.clean_environment)
                self.assertEqual(list(quarantine_root.iterdir()), quarantines)
                if after_replace:
                    self.assertEqual(systemctl.commands, [])
                commands = systemctl.commands[:]
                self.assertIsNone(p2p_migrate.migrate(fixture.root, systemctl))
                self.assertEqual(systemctl.commands, commands)

    def test_filtered_event_publication_resumes_after_original_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = MigrationFixture(directory)
            current = {"type": "received", "ts": 1, "protocol": "p2p-v1", "pair_id": PAIR_ID, "origin_device": PEER_DEVICE, "recipient_device": LOCAL_DEVICE, "message_id": identifier(4), "file": "current.wav"}
            legacy = {"type": "received", "ts": 2, "chat": "private@g.us"}
            events_path = fixture.write(
                "var/lib/messagebox/state/events.jsonl", encoded(current) + encoded(legacy)
            )
            fixture.write(p2p_migrate.UNIT_FILES[0])
            original_replace = p2p_migrate.os.replace

            def interrupted(source, destination):
                if Path(source) == fixture.path(p2p_migrate.STAGED_EVENTS_PATH):
                    raise OSError("interrupted filtered publication")
                return original_replace(source, destination)

            with mock.patch.object(p2p_migrate.os, "replace", side_effect=interrupted):
                with self.assertRaisesRegex(OSError, "interrupted filtered publication"):
                    p2p_migrate.migrate(fixture.root, Systemctl())
            self.assertFalse(events_path.exists())

            p2p_migrate.migrate(fixture.root, Systemctl())
            self.assertEqual(events_path.read_bytes(), encoded(current))
            self.assertFalse(fixture.path(p2p_migrate.STAGED_EVENTS_PATH).exists())

    def test_symlink_is_refused_before_systemctl_or_filesystem_writes(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
            fixture = MigrationFixture(directory)
            contacts = fixture.write(
                "var/lib/messagebox/state/contacts.json", b'{"private":true}\n'
            )
            unit = fixture.write(p2p_migrate.UNIT_FILES[0])
            outside = Path(outside_directory)
            (outside / "credential").write_bytes(b"outside\n")
            wacli = fixture.path("/var/lib/messagebox/wacli")
            wacli.parent.mkdir(parents=True, exist_ok=True)
            wacli.symlink_to(outside)
            systemctl = Systemctl()

            with self.assertRaisesRegex(p2p_migrate.MigrationError, "legacy state"):
                p2p_migrate.migrate(fixture.root, systemctl)

            self.assertEqual(systemctl.commands, [])
            self.assertEqual(contacts.read_bytes(), b'{"private":true}\n')
            self.assertTrue(unit.exists())
            self.assertTrue(wacli.is_symlink())
            self.assertEqual((outside / "credential").read_bytes(), b"outside\n")
            self.assertFalse(fixture.path(p2p_migrate.QUARANTINE_ROOT).exists())
            self.assertEqual(fixture.path(p2p_migrate.ENV_FILE).read_bytes(), fixture.environment)

    def test_nested_symlink_is_refused_before_retirement_or_writes(self):
        for tree in ("outbox", "queue"):
            with self.subTest(tree=tree), tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside_directory:
                fixture = MigrationFixture(directory)
                unit = fixture.write(p2p_migrate.UNIT_FILES[0])
                outside = Path(outside_directory) / "private"
                outside.write_bytes(b"outside\n")
                if tree == "outbox":
                    job, _content, _audio = fixture.write_job(identifier(4))
                    (job / "audio.wav").unlink()
                    (job / "audio.wav").symlink_to(outside)
                else:
                    media, _metadata = fixture.queue_file(
                        "", "current.wav", b"current\n", sidecar_document=sidecar(identifier(5))
                    )
                    media.unlink()
                    media.symlink_to(outside)
                systemctl = Systemctl()

                with self.assertRaisesRegex(p2p_migrate.MigrationError, "symbolic link"):
                    p2p_migrate.migrate(fixture.root, systemctl)

                self.assertEqual(systemctl.commands, [])
                self.assertTrue(unit.exists())
                self.assertEqual(outside.read_bytes(), b"outside\n")
                self.assertFalse(fixture.path(p2p_migrate.QUARANTINE_ROOT).exists())

    def test_symlinked_parent_is_refused_without_following_it(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            outside = base / "outside"
            outside.mkdir()
            (root / "var/lib").mkdir(parents=True)
            (root / "var/lib/messagebox").symlink_to(outside)
            systemctl = Systemctl()

            with self.assertRaisesRegex(p2p_migrate.MigrationError, "unsafe parent"):
                p2p_migrate.migrate(root, systemctl)

            self.assertEqual(systemctl.commands, [])
            self.assertEqual(list(outside.iterdir()), [])

    def test_systemctl_errors_fail_closed_before_filesystem_changes(self):
        for failure in (
            ("is-enabled", "messagebox-sync.service"),
            ("stop", "messagebox-sync.service"),
            ("disable", "messagebox-sync.service"),
        ):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                fixture = MigrationFixture(directory)
                contacts = fixture.write("var/lib/messagebox/state/contacts.json", b"private\n")
                unit = fixture.write(p2p_migrate.UNIT_FILES[0])
                systemctl = Systemctl()
                systemctl.fail(*failure)

                with self.assertRaisesRegex(p2p_migrate.MigrationError, "systemctl|state"):
                    p2p_migrate.migrate(fixture.root, systemctl)

                self.assertEqual(contacts.read_bytes(), b"private\n")
                self.assertTrue(unit.exists())
                self.assertFalse(fixture.path(p2p_migrate.QUARANTINE_ROOT).exists())
                self.assertEqual(fixture.path(p2p_migrate.ENV_FILE).read_bytes(), fixture.environment)

    def test_unexpected_unit_query_result_fails_closed(self):
        errors = (
            (2, "disabled\n", "bus failure\n"),
            (1, "", "Failed to connect to bus: No such file or directory\n"),
        )
        for returncode, stdout, stderr in errors:
            with self.subTest(stderr=stderr), tempfile.TemporaryDirectory() as directory:
                fixture = MigrationFixture(directory)
                contacts = fixture.write("var/lib/messagebox/state/contacts.json", b"private\n")

                def error_run(command, **unused):
                    return subprocess.CompletedProcess(command, returncode, stdout, stderr)

                with self.assertRaisesRegex(p2p_migrate.MigrationError, "state is unavailable"):
                    p2p_migrate.migrate(fixture.root, error_run)
                self.assertEqual(contacts.read_bytes(), b"private\n")
                self.assertFalse(fixture.path(p2p_migrate.QUARANTINE_ROOT).exists())

    def test_cli_accepts_a_temp_root(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(p2p_migrate.main(["--root", directory]), 0)
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
