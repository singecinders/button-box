import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

from scripts.dev.validate_acceptance_run import active_matrix_cases


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "messagebox" / "onboarding" / "static" / "index.html"
APP = ROOT / "messagebox" / "onboarding" / "static" / "app.js"
MATRIX = ROOT / "docs" / "box-acceptance.md"


def active_case_ids():
    rows = active_matrix_cases(MATRIX.read_text(encoding="utf-8"))
    return {case_id for case_id, _required in rows}


CONTROL_CASES = {
    "skip-link": ["BB-LAYOUT-01"],
    "copy-box-id": ["BB-LAYOUT-01"],
    "owner-community": ["BB-LAYOUT-01"],
    "nav-home": ["BB-NAV-01"],
    "nav-setup": ["BB-NAV-01"],
    "nav-settings": ["BB-NAV-01"],
    "nav-activity": ["BB-NAV-01"],
    "nav-advanced": ["BB-NAV-01"],
    "home-continue-setup": ["BB-SETUP-01"],
    "home-button-settings": ["BB-NAV-01"],
    "home-sound-settings": ["BB-NAV-01"],
    "home-connections-setup": ["BB-SETUP-01"],
    "ring-now": ["BB-HOME-02"],
    "recording-mode-tap-review": ["BB-SET-02"],
    "recording-mode-hold-release": ["BB-SET-02"],
    "after-listening-play-only": ["BB-SET-02"],
    "after-listening-invite-reply": ["BB-SET-02"],
    "max-recording": ["BB-SET-02"],
    "ringtone": ["BB-SET-02"],
    "preview-ringtone": ["BB-AUDIO-02"],
    "master-volume": ["BB-SET-02"],
    "arrival-signal": ["BB-SET-02", "BB-VOICE-02"],
    "quiet-enabled": ["BB-SET-02", "BB-VOICE-02"],
    "quiet-start": ["BB-SET-02", "BB-VOICE-02"],
    "quiet-end": ["BB-SET-02", "BB-VOICE-02"],
    "timezone": ["BB-SET-02", "BB-VOICE-02"],
    "save-settings": ["BB-SET-01", "BB-SET-02"],
    "advanced-connections-setup": ["BB-SETUP-01"],
    "manage-peer": ["BB-PEER-01"],
    "new-wifi-name": ["BB-WIFI-04"],
    "new-wifi-security-protected": ["BB-WIFI-04"],
    "new-wifi-security-open": ["BB-WIFI-04"],
    "new-wifi-password": ["BB-WIFI-04"],
    "change-wifi-submit": ["BB-WIFI-04"],
    "scan-again": ["BB-WIFI-01"],
    "ssid": ["BB-WIFI-01", "BB-WIFI-02"],
    "wifi-security-protected": ["BB-WIFI-01", "BB-WIFI-02"],
    "wifi-security-open": ["BB-WIFI-01", "BB-WIFI-02"],
    "wifi-password": ["BB-WIFI-02"],
    "copy-setup-url": ["BB-WIFI-03"],
    "connect-wifi": ["BB-WIFI-02"],
    "checking-recheck": ["BB-WIFI-02"],
    "failure-recheck": ["BB-WIFI-02"],
    "try-again": ["BB-WIFI-02"],
    "reset-failed-network": ["BB-WIFI-02"],
    "create-offer": ["BB-PEER-01"],
    "show-join": ["BB-PEER-01"],
    "unpair-peer": ["BB-PEER-03"],
    "copy-pairing-phrase": ["BB-PEER-02"],
    "cancel-offer": ["BB-PEER-02"],
    "pairing-phrase-input": ["BB-PEER-01"],
    "join-peer": ["BB-PEER-01"],
    "cancel-join": ["BB-PEER-01"],
    "start-voice-test": ["BB-VOICE-01"],
    "complete-setup": ["BB-VOICE-01"],
    "finish-setup": ["BB-VOICE-01"],
}


class InteractiveParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag not in {"a", "button", "input", "select", "textarea"}:
            return
        if tag == "input" and attributes.get("type") == "hidden":
            return
        self.controls.append(attributes.get("id"))


class DashboardControlCoverageTests(unittest.TestCase):
    def test_every_static_control_maps_to_a_canonical_case(self):
        parser = InteractiveParser()
        parser.feed(INDEX.read_text(encoding="utf-8"))
        self.assertNotIn(None, parser.controls, "every control needs a stable id")
        self.assertEqual(len(parser.controls), len(set(parser.controls)), "control ids must be unique")
        self.assertEqual(set(parser.controls), set(CONTROL_CASES))

        case_ids = active_case_ids()
        mapped_ids = {case_id for values in CONTROL_CASES.values() for case_id in values}
        self.assertFalse(mapped_ids - case_ids, "control mapping references unknown or retired cases")

    def test_every_dynamic_control_uses_acceptance_wrapper(self):
        source = APP.read_text(encoding="utf-8")
        self.assertFalse('document.createElement("button")' in source,
                         "dynamic buttons need an acceptance case")
        self.assertFalse('document.createElement("a")' in source,
                         "dynamic links need an acceptance case")
        dynamic_ids = set(re.findall(r'acceptanceControl\("(?:button|a)", "(BB-[A-Z0-9]+-[0-9]+)"', source))
        case_ids = active_case_ids()
        self.assertTrue(dynamic_ids)
        self.assertFalse(dynamic_ids - case_ids)

    def test_retired_cases_are_not_active_control_targets(self):
        retired = {"BB-WA-01", "BB-RECIP-01", "BB-NFC-01", "BB-VIDEO-01", "BB-REPLY-01"}
        self.assertTrue(retired.isdisjoint(active_case_ids()))

    def test_active_frontend_has_no_legacy_transport_or_recipient_controls(self):
        source = INDEX.read_text(encoding="utf-8") + APP.read_text(encoding="utf-8")
        for legacy in ("whatsapp", "wacli", "recipients/", "/nfc", "listener-jid"):
            self.assertNotIn(legacy, source.casefold())


if __name__ == "__main__":
    unittest.main()
