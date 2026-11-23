import unittest

from scripts.dev.validate_acceptance_run import validate


MATRIX = """# Acceptance fixture
## Matrix
| ID | Required evidence | Expected result |
|---|---|---|
| BB-HOME-01 | UI+API | Ready. |
| BB-P2P-01 | TEST+PHYSICAL | Fixed peer delivery is durable. |
## Retired historical cases (non-active)
| ID | Required evidence | Historical result |
|---|---|---|
| BB-NFC-03 | PHYSICAL | Tag worked in the retired build. |
"""


def valid_run():
    return {
        "run_id": "RUN-1", "unit_id": "UNIT-1", "matrix_revision": "abc1234",
        "deployed_code_revision": "def5678", "tested_code_revision": "def5678",
        "unit_configuration_revision": "cfg-2", "tested_configuration_revision": "cfg-2",
        "started_at": "2026-09-14T12:00:00Z", "tester": "fixture-1",
        "features": {},
        "cases": [
            {"id": "BB-HOME-01", "status": "Passed", "evidence": ["UI", "API"], "evidence_ref": "evidence/home"},
            {"id": "BB-P2P-01", "status": "Passed", "evidence": ["TEST", "PHYSICAL"], "evidence_ref": "evidence/p2p"},
        ],
    }


class AcceptanceRunTests(unittest.TestCase):
    def test_complete_current_run_ignores_retired_matrix_section(self):
        self.assertEqual(validate(valid_run(), MATRIX, "abc1234"), [])

    def test_invalid_matrix_cannot_accept_a_run(self):
        self.assertIn("matrix has no acceptance cases",
                      validate(valid_run(), "# Unavailable matrix", "abc1234"))
        self.assertIn("matrix contains duplicate cases",
                      validate(valid_run(), MATRIX + MATRIX, "abc1234"))

    def test_rejects_failed_missing_and_stale_evidence(self):
        run = valid_run()
        run["matrix_revision"] = "old"
        run["tested_code_revision"] = "different"
        run["tested_configuration_revision"] = "cfg-1"
        run["cases"][0]["evidence"] = ["API"]
        run["cases"][0]["evidence_ref"] = ""
        run["cases"][1]["status"] = "Blocked"
        errors = validate(run, MATRIX, "abc1234")
        self.assertIn("stale matrix revision", errors)
        self.assertIn("stale code revision", errors)
        self.assertIn("stale configuration revision", errors)
        self.assertIn("BB-HOME-01: missing evidence UI", errors)
        self.assertIn("BB-HOME-01: missing evidence_ref", errors)
        self.assertIn("BB-P2P-01: Blocked", errors)

    def test_not_fitted_is_never_valid_for_active_p2p(self):
        run = valid_run()
        run["features"]["nfc"] = False  # A legacy flag creates no exception.
        run["cases"][1] = {"id": "BB-P2P-01", "status": "Not fitted"}
        self.assertIn("BB-P2P-01: Not fitted is not applicable",
                      validate(run, MATRIX, "abc1234"))
        run = valid_run()
        run["cases"][0] = {"id": "BB-HOME-01", "status": "Not fitted"}
        self.assertIn("BB-HOME-01: Not fitted is not applicable",
                      validate(run, MATRIX, "abc1234"))

    def test_retired_case_in_run_is_unknown(self):
        run = valid_run()
        run["cases"].append({
            "id": "BB-NFC-03", "status": "Passed",
            "evidence": ["PHYSICAL"], "evidence_ref": "evidence/retired",
        })
        self.assertIn("unknown cases BB-NFC-03", validate(run, MATRIX, "abc1234"))
