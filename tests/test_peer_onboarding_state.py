import json
import tempfile
import unittest
from pathlib import Path

from messagebox.onboarding.state import PEER_PROOFS, PROOFS, StateError, StateStore


class Clock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        self.value += 1
        return self.value


class PeerOnboardingStateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = StateStore(Path(self.directory.name) / "state.json", clock=Clock())

    def tearDown(self):
        self.directory.cleanup()

    def pending(self):
        self.store.initialize()
        self.store.begin_connect("Home")
        self.store.mark_associated(1)
        return self.store.record_connectivity_result(PROOFS)

    def test_fixed_peer_ready_and_unpaired_transitions_use_content_free_proofs(self):
        pending = self.pending()
        self.assertEqual(pending["phase"], "PEER_PENDING")
        self.assertEqual(set(pending["proofs"]), PROOFS)

        ready = self.store.mark_peer_ready(PEER_PROOFS)
        self.assertEqual(ready["phase"], "PEER_READY")
        self.assertEqual(set(ready["proofs"]), PROOFS | PEER_PROOFS)
        self.assertEqual(self.store.mark_peer_ready(PEER_PROOFS), ready)

        unpaired = self.store.mark_peer_unpaired()
        self.assertEqual(unpaired["phase"], "PEER_PENDING")
        self.assertEqual(set(unpaired["proofs"]), PROOFS)
        self.assertEqual(self.store.mark_peer_unpaired(), unpaired)

    def test_peer_readiness_requires_the_exact_proof_set_and_pending_phase(self):
        self.pending()
        for proofs in (set(), {"peer_connected"}, {"peer_paired", "private_detail"}):
            with self.subTest(proofs=proofs), self.assertRaises(StateError):
                self.store.mark_peer_ready(proofs)
        self.store.mark_peer_ready(PEER_PROOFS)
        with self.assertRaises(StateError):
            self.store.record_connectivity_result(PROOFS)

    def test_unsupported_old_phase_and_proofs_fail_closed(self):
        pending = self.pending()
        pending["phase"] = "LEGACY_PENDING"
        pending["transitions"][-1]["phase"] = "LEGACY_PENDING"
        self.store.path.write_text(json.dumps(pending), encoding="utf-8")
        with self.assertRaises(StateError):
            self.store.load()

        self.store.reset(recreate=True)
        pending = self.pending()
        pending["proofs"].append("legacy_authenticated")
        self.store.path.write_text(json.dumps(pending), encoding="utf-8")
        with self.assertRaises(StateError):
            self.store.load()

    def test_wifi_generation_reset_and_reconcile_behavior_is_preserved(self):
        self.store.initialize()
        self.store.begin_connect("Home")
        self.assertTrue(self.store.mark_dispatched(1))
        self.assertFalse(self.store.mark_dispatched(1))
        with self.assertRaises(StateError):
            self.store.mark_associated(0)
        failed = self.store.reconcile_hotspot()
        self.assertEqual(failed["phase"], "WIFI_FAILED")
        reset = self.store.reset()
        self.assertEqual(reset["phase"], "WIFI_SELECT")
        self.assertEqual(reset["generation"], 2)
        self.assertEqual(reset["proofs"], [])


if __name__ == "__main__":
    unittest.main()
