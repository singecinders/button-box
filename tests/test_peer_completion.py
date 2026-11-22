import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from messagebox.onboarding import voice_gate
from messagebox.onboarding.completion import RUNTIME_UNITS, complete, request_completion
from messagebox.onboarding.peer_setup import PeerSetup, VOICE_REQUEST_FILE
from messagebox.peer_config import PeerStore, new_configuration


PAIR_ID = "11" * 16


def configuration(**changes):
    values = {
        "local_device": "22" * 16,
        "peer_device": "33" * 16,
        "local_node": {"id": "local-node", "address": "100.64.0.1"},
        "peer_node": {"id": "peer-node", "address": "100.64.0.2"},
        "peer_label": "Alex's box",
        "paired_at": 1000,
        "pair_id": PAIR_ID,
        "secret": "44" * 32,
    }
    values.update(changes)
    return new_configuration(**values)


class FakePeerSetup:
    def __init__(self, status="complete"):
        self.status = status
        self.calls = 0

    def public_state_for(self, configuration):
        self.calls += 1
        return {
            "status": self.status,
            "peer_label": "Alex's box" if self.status != "unpaired" else None,
            "proof": {
                "received": self.status == "complete",
                "played": self.status == "complete",
                "replied": self.status == "complete",
            },
        }


class PeerCompletionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.enabled = self.root / "enabled"
        self.enabled.write_text("enabled\n", encoding="ascii")
        self.enabled.chmod(0o600)
        self.request = self.root / "completion.json"
        request_completion(self.request)
        self.peer_store = PeerStore(self.root / "peer.json")
        self.peer_store.create(configuration())
        self.peer_setup = FakePeerSetup()
        self.lock = self.root / "mode.lock"
        self.pending = self.root / "reconcile.pending"
        self.uid = os.getuid()

    def tearDown(self):
        self.temporary.cleanup()

    def run_completion(self, run, *, peer_store=None, peer_setup=None):
        with mock.patch("messagebox.onboarding.completion.os.geteuid", return_value=0):
            return complete(
                request_path=self.request,
                enabled_path=self.enabled,
                peer_store=self.peer_store if peer_store is None else peer_store,
                peer_setup=self.peer_setup if peer_setup is None else peer_setup,
                run=run,
                sleep=lambda _seconds: None,
                lock_path=self.lock,
                pending_path=self.pending,
                marker_uid=self.uid,
                lock_uid=self.uid,
            )

    def test_complete_requires_current_peer_and_finished_voice_proof(self):
        missing_store = PeerStore(self.root / "missing-peer.json")
        for peer_store, setup in (
            (missing_store, FakePeerSetup()),
            (self.peer_store, FakePeerSetup("testing")),
            (self.peer_store, FakePeerSetup("unpaired")),
        ):
            with self.subTest(setup=setup.status, configured=peer_store is self.peer_store):
                calls = []

                def run(command, check=False, **kwargs):
                    calls.append(command)
                    return subprocess.CompletedProcess(command, 0)

                with self.assertRaisesRegex(RuntimeError, "incomplete"):
                    self.run_completion(run, peer_store=peer_store, peer_setup=setup)
                self.assertEqual(calls, [])
                self.assertTrue(self.enabled.exists())
                self.assertTrue(self.request.exists())

    def test_complete_rejects_proof_from_another_pair_generation(self):
        proof = PeerSetup(
            state_path=self.root / "proof.json",
            events_path=self.root / "events.jsonl",
            voice_request_path=self.root / "voice.json",
            clock=lambda: 1000,
        )
        proof.begin(configuration())
        document = json.loads((self.root / "proof.json").read_text(encoding="utf-8"))
        document["status"] = "complete"
        document["proof"] = {
            "received": True,
            "played": True,
            "replied": True,
            "received_file": "voice.wav",
            "session_id": "session",
            "message_id": "55" * 16,
        }
        (self.root / "proof.json").write_text(json.dumps(document), encoding="utf-8")
        other_store = PeerStore(self.root / "other-peer.json")
        other_store.create(configuration(pair_id="66" * 16))
        calls = []

        def run(command, check=False, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.run_completion(run, peer_store=other_store, peer_setup=proof)
        self.assertEqual(calls, [])
        self.assertTrue(self.enabled.exists())

    def test_not_found_legacy_units_are_already_retired(self):
        def run(command, check=False, **kwargs):
            if command[:2] == ["systemctl", "is-enabled"]:
                return subprocess.CompletedProcess(command, 1, stdout="not-found\n", stderr="")
            return subprocess.CompletedProcess(command, 0)

        self.assertIsNone(self.run_completion(run))
        self.assertFalse(self.enabled.exists())
        self.assertFalse(self.request.exists())

    def test_legacy_stop_failure_fails_closed(self):
        from messagebox.onboarding.completion import _retire_legacy_units

        def run(command, check=False, **kwargs):
            if command[:2] == ["systemctl", "is-enabled"]:
                return subprocess.CompletedProcess(command, 1, stdout="disabled\n", stderr="")
            if command[:2] == ["systemctl", "stop"]:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0)

        with self.assertRaises(subprocess.CalledProcessError):
            _retire_legacy_units(run)

    def test_complete_enables_only_fixed_peer_runtime_and_preserves_avahi_order(self):
        calls = []

        def run(command, check=False, **kwargs):
            calls.append((command, check))
            if command == ["systemctl", "stop", "comitup.service"]:
                self.assertFalse(self.enabled.exists())
            if command == ["systemctl", "restart", "avahi-daemon.service"]:
                self.assertIn(["systemctl", "stop", "comitup.service"], [item[0] for item in calls])
            if command == ["systemctl", "start", "messagebox.target"]:
                commands = [item[0] for item in calls]
                self.assertLess(
                    commands.index(["systemctl", "restart", "avahi-daemon.service"]),
                    commands.index(command),
                )
            return subprocess.CompletedProcess(command, 0)

        result = self.run_completion(run)

        self.assertIsNone(result)
        commands = [command for command, _check in calls]
        self.assertEqual(RUNTIME_UNITS, (
            "messagebox-button.service",
            "messagebox-peer.service",
            "messagebox-dash.service",
        ))
        self.assertIn(["systemctl", "enable", *RUNTIME_UNITS], commands)
        self.assertIn(
            ["systemctl", "stop", "messagebox-onboarding-voice.target"], commands
        )
        enable = next(command for command in commands if command[:2] == ["systemctl", "enable"])
        for legacy in ("sync", "poller", "nfc", "whatsapp", "recipient", "contact"):
            self.assertNotIn(legacy, " ".join(enable))
        for unit in (
            "messagebox-sync.service",
            "messagebox-poller.service",
            "messagebox-nfc.service",
            "messagebox-whatsapp-pairing.service",
        ):
            self.assertIn(["systemctl", "disable", "--now", unit], commands)
        self.assertFalse(self.enabled.exists())
        self.assertFalse(self.request.exists())
        self.assertEqual(self.peer_setup.calls, 2)

    def test_failed_runtime_start_rolls_back_and_request_can_be_retried(self):
        calls = []

        def failing_run(command, check=False, **kwargs):
            calls.append(command)
            if command == ["systemctl", "start", "messagebox.target"]:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0)

        with self.assertRaises(subprocess.CalledProcessError):
            self.run_completion(failing_run)
        self.assertTrue(self.enabled.exists())
        self.assertTrue(self.request.exists())
        self.assertEqual(calls[-2:], [
            ["systemctl", "stop", "messagebox.target"],
            ["systemctl", "start", "comitup.service"],
        ])

        successful_calls = []

        def successful_run(command, check=False, **kwargs):
            successful_calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        self.assertIsNone(self.run_completion(successful_run))
        self.assertFalse(self.enabled.exists())
        self.assertFalse(self.request.exists())


class PeerVoiceGateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.enabled = self.root / "enabled"
        self.request = self.root / "voice-request.json"
        self.peer_store = PeerStore(self.root / "peer.json")
        self.peer_setup = FakePeerSetup()

    def tearDown(self):
        self.temporary.cleanup()

    def run_gate(self, *, peer_store=None):
        calls = []

        def run(command, check=False, **kwargs):
            calls.append((command, check))
            return subprocess.CompletedProcess(command, 0)

        with (
            mock.patch.object(voice_gate, "ONBOARDING_ENABLED_PATH", self.enabled),
            mock.patch.object(voice_gate, "VOICE_REQUEST_FILE", self.request),
            mock.patch.object(voice_gate.os, "geteuid", return_value=0),
        ):
            self.last_calls = calls
            result = voice_gate.main(
                run=run,
                peer_store=self.peer_store if peer_store is None else peer_store,
                peer_setup=self.peer_setup,
            )
        return result, calls

    def write_request(self, document=None):
        self.request.write_text(
            json.dumps(document or {"version": 1, "enabled": True}), encoding="utf-8"
        )
        self.request.chmod(0o600)

    def test_valid_request_and_current_configuration_start_voice_target(self):
        self.enabled.write_text("enabled\n", encoding="ascii")
        self.write_request()
        self.peer_store.create(configuration())
        result, calls = self.run_gate()
        self.assertEqual(result, 0)
        self.assertEqual(calls, [
            (["systemctl", "start", "messagebox-onboarding-voice.target"], True)
        ])

    def test_missing_peer_or_invalid_request_fails_closed(self):
        self.enabled.write_text("enabled\n", encoding="ascii")
        self.write_request()
        with self.assertRaisesRegex(RuntimeError, "configured peer"):
            self.run_gate()
        self.assertEqual(self.last_calls, [(["systemctl", "stop", "messagebox-onboarding-voice.target"], False)])

        self.peer_store.create(configuration())
        self.write_request({"version": 1, "enabled": False})
        with self.assertRaisesRegex(RuntimeError, "invalid"):
            self.run_gate()
        self.assertEqual(self.last_calls, [(["systemctl", "stop", "messagebox-onboarding-voice.target"], False)])

    def test_missing_marker_or_request_stops_target_without_reading_peer(self):
        class UnexpectedPeerRead:
            def load(self):
                raise AssertionError("peer configuration must not be read")

        for marker in (False, True):
            with self.subTest(marker=marker):
                if self.request.exists():
                    self.request.unlink()
                if marker:
                    self.enabled.write_text("enabled\n", encoding="ascii")
                elif self.enabled.exists():
                    self.enabled.unlink()
                result, calls = self.run_gate(peer_store=UnexpectedPeerRead())
                self.assertEqual(result, 0)
                self.assertEqual(calls, [
                    (["systemctl", "stop", "messagebox-onboarding-voice.target"], True)
                ])


class PeerServiceDefinitionTests(unittest.TestCase):
    def test_fixed_peer_services_have_required_dependencies_and_sandbox(self):
        runtime = Path("systemd/messagebox-peer.service").read_text(encoding="utf-8")
        pairing = Path("systemd/onboarding/messagebox-peer-pairing.service").read_text(
            encoding="utf-8"
        )
        self.assertIn("ExecStart=/usr/bin/python3 -m messagebox.peer_service", runtime)
        self.assertIn(
            "PartOf=messagebox.target messagebox-onboarding-voice.target", runtime
        )
        self.assertIn("ReadWritePaths=/var/lib/messagebox /run/messagebox", runtime)
        self.assertNotIn("--bind", runtime)
        self.assertIn(
            "ExecStart=/usr/bin/python3 -m messagebox.onboarding.peer --serve", pairing
        )
        self.assertIn("RuntimeDirectory=messagebox-peer-pairing", pairing)
        self.assertIn("/var/lib/messagebox", pairing)

        for unit in (runtime, pairing):
            self.assertIn("User=messagebox", unit)
            self.assertIn("After=tailscaled.service network-online.target", unit)
            for directive in (
                "NoNewPrivileges=yes",
                "PrivateTmp=yes",
                "PrivateDevices=yes",
                "ProtectSystem=strict",
                "ProtectHome=yes",
                "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
                "UMask=0077",
                "MemoryMax=512M",
            ):
                self.assertIn(directive, unit)
            self.assertRegex(unit, r"(?m)^Restart=")

    def test_touched_active_units_drop_legacy_workers_and_environment(self):
        paths = (
            "systemd/messagebox-button.service",
            "systemd/messagebox-dash.service",
            "systemd/onboarding/messagebox-onboarding-button.service",
            "systemd/onboarding/messagebox-onboarding-home.service",
            "systemd/onboarding/comitup-web.service.d/messagebox.conf",
            "systemd/onboarding/messagebox-onboarding-voice-gate.service",
            "systemd/onboarding/messagebox-onboarding-voice.target",
        )
        combined = "\n".join(Path(path).read_text(encoding="utf-8") for path in paths)
        for legacy in (
            "WACLI_STORE_DIR",
            "messagebox-whatsapp-pairing.service",
            "messagebox-onboarding-nfc.service",
            "messagebox-sync.service",
            "messagebox-poller.service",
        ):
            self.assertNotIn(legacy, combined)

        voice_target = Path("systemd/onboarding/messagebox-onboarding-voice.target").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "Wants=messagebox-peer.service messagebox-onboarding-button.service",
            voice_target,
        )
        self.assertIn(f"ConditionPathExists={VOICE_REQUEST_FILE}", voice_target)


if __name__ == "__main__":
    unittest.main()
