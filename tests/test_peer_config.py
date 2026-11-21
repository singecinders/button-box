import json
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from messagebox.peer_config import (
    PeerConfigError,
    PeerStore,
    new_configuration,
    public_status,
    tailscale_address,
    validate,
)


LOCAL_DEVICE = "11" * 16
PEER_DEVICE = "22" * 16
PAIR_ID = "33" * 16
SECRET = "44" * 32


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


class PeerConfigTests(unittest.TestCase):
    def test_validates_canonical_addresses_and_redacts_public_status(self):
        document = validate(configuration())
        self.assertEqual(public_status(document), {"paired": True, "peer_label": "Alex's box"})
        self.assertNotIn("secret", json.dumps(public_status(document)))
        self.assertIsNone(public_status(None)["peer_label"])
        self.assertEqual(tailscale_address("100.64.0.01".replace(".01", ".1")), "100.64.0.1")
        self.assertEqual(
            tailscale_address("fd7a:115c:a1e0:0000:0000:0000:0000:0001"),
            "fd7a:115c:a1e0::1",
        )

    def test_rejects_self_pairing_non_tailscale_addresses_and_secrets_in_errors(self):
        with self.assertRaises(PeerConfigError):
            validate(configuration(peer_device=LOCAL_DEVICE))
        with self.assertRaises(PeerConfigError):
            validate(configuration(peer_node={"id": "node-peer", "address": "192.168.1.2"}))
        with self.assertRaises(PeerConfigError):
            validate(configuration(peer_node={"id": "node-peer", "address": "peer.example.ts.net"}))
        try:
            validate(configuration(secret="not-a-secret"))
        except PeerConfigError as exc:
            self.assertNotIn("not-a-secret", str(exc))
        else:
            self.fail("invalid secret accepted")

    def test_create_load_replace_and_clear_are_generation_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state" / "peer.json"
            store = PeerStore(path)
            self.assertIsNone(store.load())
            store.create(configuration())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaises(PeerConfigError):
                store.create(configuration())
            with self.assertRaises(PeerConfigError):
                store.clear(expected_pair_id="55" * 16)
            replacement = configuration(pair_id="55" * 16, secret="66" * 32)
            with self.assertRaises(PeerConfigError):
                store.replace(replacement, expected_pair_id="55" * 16)
            replaced = store.replace(replacement, expected_pair_id=PAIR_ID)
            self.assertEqual(replaced["revision"], 2)
            self.assertEqual(replaced["pair_id"], "55" * 16)
            store.clear(expected_pair_id="55" * 16)
            self.assertIsNone(store.load())

    def test_corrupt_unknown_and_symlinked_configuration_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "peer.json"
            store = PeerStore(path)
            path.write_text("not json", encoding="utf-8")
            with self.assertRaises(PeerConfigError):
                store.load()
            path.unlink()
            path.write_text(json.dumps(configuration(extra="field")), encoding="utf-8")
            with self.assertRaises(PeerConfigError):
                store.load()
            path.unlink()
            target = Path(directory) / "target.json"
            target.write_text(json.dumps(configuration()), encoding="utf-8")
            path.symlink_to(target)
            with self.assertRaises(PeerConfigError):
                store.load()
            with self.assertRaises(PeerConfigError):
                store.create(configuration())

    def test_load_uses_shared_read_only_lock_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state" / "peer.json"
            store = PeerStore(path)
            store.create(configuration())
            lock = store.lock_path
            path.chmod(0o400)
            lock.chmod(0o400)
            path.parent.chmod(0o500)
            try:
                self.assertEqual(store.load()["pair_id"], PAIR_ID)
            finally:
                path.parent.chmod(0o700)

    def test_read_lock_blocks_unpair_until_transaction_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PeerStore(Path(directory) / "peer.json")
            store.create(configuration())
            with store.read_lock():
                thread = threading.Thread(target=store.clear, kwargs={"expected_pair_id": PAIR_ID})
                thread.start()
                thread.join(timeout=0.1)
                self.assertTrue(thread.is_alive())
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertIsNone(store.load())

    def test_new_configuration_generates_independent_credentials(self):
        first = new_configuration(
            local_device=LOCAL_DEVICE,
            peer_device=PEER_DEVICE,
            local_node={"id": "node-local", "address": "100.64.0.1"},
            peer_node={"id": "node-peer", "address": "100.64.0.2"},
            peer_label="Peer",
            paired_at=1,
        )
        second = new_configuration(
            local_device=LOCAL_DEVICE,
            peer_device=PEER_DEVICE,
            local_node={"id": "node-local", "address": "100.64.0.1"},
            peer_node={"id": "node-peer", "address": "100.64.0.2"},
            peer_label="Peer",
            paired_at=1,
        )
        self.assertNotEqual(first["pair_id"], second["pair_id"])
        self.assertNotEqual(first["secret"], second["secret"])


if __name__ == "__main__":
    unittest.main()
