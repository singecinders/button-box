"""Fixed-peer two-way voice proof with a content-free public projection."""

from __future__ import annotations

import copy
import json
import math
import os
import re
import tempfile
import threading
import time
from functools import wraps
from pathlib import Path

from messagebox.peer_config import PeerConfigError, validate as validate_configuration
from messagebox.runtime_paths import STATE_DIR


STATE_VERSION = 1
PEER_STATE_FILE = STATE_DIR / "peer-onboarding.json"
EVENTS_FILE = STATE_DIR / "events.jsonl"
VOICE_REQUEST_FILE = STATE_DIR / "onboarding-voice-request.json"
MAX_STATE_BYTES = 64 * 1024
_ID = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)


class PeerSetupError(RuntimeError):
    """A safe fixed-peer setup error for the private worker boundary."""


def synchronized(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return locked


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temporary = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            json.dump(
                payload,
                handle,
                ensure_ascii=True,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        _fsync_directory(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _timestamp(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _private_text(value, maximum):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= maximum
        and "\x00" not in value
        and not any(ord(character) < 32 for character in value)
    )


def _default_proof():
    return {
        "received": False,
        "played": False,
        "replied": False,
        "received_file": None,
        "session_id": None,
        "message_id": None,
    }


class PeerSetup:
    """Correlate one receive/play/reply flow for exactly one pair generation."""

    def __init__(
        self,
        *,
        state_path=PEER_STATE_FILE,
        events_path=EVENTS_FILE,
        voice_request_path=VOICE_REQUEST_FILE,
        clock=time.time,
    ):
        self.state_path = Path(state_path)
        self.events_path = Path(events_path)
        self.voice_request_path = Path(voice_request_path)
        self.clock = clock
        self._lock = threading.RLock()

    @staticmethod
    def _default_state():
        return {
            "version": STATE_VERSION,
            "status": "unpaired",
            "pair_id": None,
            "origin_device": None,
            "target_device": None,
            "peer_label": None,
            "started_at": None,
            "proof": _default_proof(),
        }

    def _validate(self, document):
        expected = set(self._default_state())
        if not isinstance(document, dict) or set(document) != expected:
            raise PeerSetupError("peer setup state is unavailable")
        if document["version"] != STATE_VERSION or type(document["version"]) is not int:
            raise PeerSetupError("peer setup state is unavailable")
        if document["status"] not in {"testing", "complete"}:
            raise PeerSetupError("peer setup state is unavailable")
        for field in ("pair_id", "origin_device", "target_device"):
            if not isinstance(document[field], str) or not _ID.fullmatch(document[field]):
                raise PeerSetupError("peer setup state is unavailable")
        if not _private_text(document["peer_label"], 80):
            raise PeerSetupError("peer setup state is unavailable")
        if not _timestamp(document["started_at"]):
            raise PeerSetupError("peer setup state is unavailable")
        proof = document["proof"]
        if not isinstance(proof, dict) or set(proof) != set(_default_proof()):
            raise PeerSetupError("peer setup state is unavailable")
        if any(not isinstance(proof[field], bool) for field in ("received", "played", "replied")):
            raise PeerSetupError("peer setup state is unavailable")
        for field, maximum in (("received_file", 512), ("session_id", 128)):
            if proof[field] is not None and not _private_text(proof[field], maximum):
                raise PeerSetupError("peer setup state is unavailable")
        if proof["message_id"] is not None and (
            not isinstance(proof["message_id"], str) or not _ID.fullmatch(proof["message_id"])
        ):
            raise PeerSetupError("peer setup state is unavailable")
        if proof["received"] != (proof["received_file"] is not None):
            raise PeerSetupError("peer setup state is unavailable")
        if proof["message_id"] is not None and proof["session_id"] is None:
            raise PeerSetupError("peer setup state is unavailable")
        if proof["played"] and proof["session_id"] is None:
            raise PeerSetupError("peer setup state is unavailable")
        if proof["replied"] and proof["message_id"] is None:
            raise PeerSetupError("peer setup state is unavailable")
        if document["status"] == "complete" and not all(
            proof[field] for field in ("received", "played", "replied")
        ):
            raise PeerSetupError("peer setup state is unavailable")
        return document

    def _load(self):
        try:
            with self.state_path.open(encoding="utf-8") as source:
                encoded = source.read(MAX_STATE_BYTES + 1)
            if len(encoded.encode("utf-8")) > MAX_STATE_BYTES:
                raise PeerSetupError("peer setup state is unavailable")
            document = json.loads(encoded)
        except FileNotFoundError:
            return self._default_state()
        except PeerSetupError:
            raise
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
            raise PeerSetupError("peer setup state is unavailable") from exc
        return self._validate(document)

    def _write(self, state):
        self._validate(state)
        _atomic_json(self.state_path, state)

    @synchronized
    def begin(self, configuration):
        """Start or resume the voice proof without replacing a completed proof."""
        try:
            configuration = validate_configuration(configuration)
        except (PeerConfigError, TypeError, KeyError) as exc:
            raise PeerSetupError("peer configuration is invalid") from exc
        state = self._load()
        identity = {
            "pair_id": configuration["pair_id"],
            "origin_device": configuration["peer_device"],
            "target_device": configuration["peer_device"],
            "peer_label": configuration["peer_label"],
        }
        if state["status"] != "unpaired":
            if any(state[field] != value for field, value in identity.items()):
                raise PeerSetupError("peer setup belongs to another pairing")
            _atomic_json(self.voice_request_path, {"version": 1, "enabled": True})
            return self.public_state(state)

        now = self.clock()
        if not _timestamp(now):
            raise PeerSetupError("peer setup clock is invalid")
        state.update(identity, status="testing", started_at=now, proof=_default_proof())
        # The gate must never see a request before its matching proof state.
        # A failed request write remains retryable through idempotent begin().
        self._write(state)
        _atomic_json(self.voice_request_path, {"version": 1, "enabled": True})
        return self.public_state(state)

    @synchronized
    def reset(self):
        for path in (self.state_path, self.voice_request_path):
            try:
                path.unlink(missing_ok=True)
                _fsync_directory(path.parent)
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise PeerSetupError("peer setup cleanup failed") from exc

    @synchronized
    def ensure_voice_request(self):
        state = self._load()
        if state["status"] == "unpaired":
            return False
        _atomic_json(self.voice_request_path, {"version": 1, "enabled": True})
        return True

    def _events(self, started_at):
        try:
            with self.events_path.open(encoding="utf-8") as source:
                for line in source:
                    try:
                        event = json.loads(line)
                    except (ValueError, json.JSONDecodeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    timestamp = event.get("ts")
                    if _timestamp(timestamp) and timestamp >= started_at:
                        yield event
        except FileNotFoundError:
            return
        except OSError as exc:
            raise PeerSetupError("voice proof is unavailable") from exc

    @staticmethod
    def _matching_origin(event, expected):
        supplied = False
        for field in ("origin", "origin_device"):
            if field in event:
                supplied = True
                if event[field] != expected:
                    return False
        return supplied

    def _refresh_proof(self, state, *, persist=True):
        if state["status"] != "testing":
            return state
        original = copy.deepcopy(state)
        proof = state["proof"]
        events = tuple(self._events(state["started_at"]))
        received_files = {
            event["file"]
            for event in events
            if event.get("type") == "received"
            and event.get("pair_id") == state["pair_id"]
            and self._matching_origin(event, state["origin_device"])
            and _private_text(event.get("file"), 512)
        }
        for event in events:
            event_type = event.get("type")
            if (
                event_type == "received"
                and event.get("pair_id") == state["pair_id"]
                and self._matching_origin(event, state["origin_device"])
                and _private_text(event.get("file"), 512)
            ):
                received_files.add(event["file"])
                if not proof["received"]:
                    proof["received"] = True
                    proof["received_file"] = event["file"]
            elif (
                event_type == "guided_session_started"
                and event.get("flow") == "reply"
                and event.get("source_file") in received_files
                and _private_text(event.get("session_id"), 128)
            ):
                if not proof["replied"] and proof["session_id"] != event["session_id"]:
                    proof.update(
                        received=True,
                        played=False,
                        replied=False,
                        received_file=event["source_file"],
                        session_id=event["session_id"],
                        message_id=None,
                    )
            elif (
                proof["session_id"]
                and event.get("session_id") == proof["session_id"]
                and event_type == "guided_inbound_played"
            ):
                proof["played"] = True
            elif (
                proof["session_id"]
                and event.get("session_id") == proof["session_id"]
                and event_type == "guided_approved"
                and event.get("flow") == "reply"
                and isinstance(event.get("message_id"), str)
                and _ID.fullmatch(event["message_id"])
            ):
                proof["message_id"] = event["message_id"]
            elif (
                proof["message_id"]
                and event_type == "sent"
                and event.get("flow") == "reply"
                and event.get("message_id") == proof["message_id"]
                and event.get("pair_id") == state["pair_id"]
                and event.get("target") == state["target_device"]
            ):
                proof["replied"] = True
        if all(proof[field] for field in ("received", "played", "replied")):
            state["status"] = "complete"
        if persist and state != original:
            self._write(state)
        return state

    @staticmethod
    def _projection(state):
        if state["status"] == "unpaired":
            return {
                "status": "unpaired",
                "peer_label": None,
                "proof": {"received": False, "played": False, "replied": False},
            }
        return {
            "status": state["status"],
            "peer_label": state["peer_label"],
            "proof": {
                field: state["proof"][field] for field in ("received", "played", "replied")
            },
        }

    @synchronized
    def public_state(self, state=None):
        return self._projection(self._refresh_proof(state or self._load()))

    @synchronized
    def public_state_for(self, configuration):
        """Return proof only when its private identity matches the current pair."""
        if configuration is None:
            return self._projection(self._default_state())
        try:
            configuration = validate_configuration(configuration)
        except (PeerConfigError, TypeError) as exc:
            raise PeerSetupError("peer configuration is invalid") from exc
        state = self._load()
        if state["status"] == "unpaired":
            return self._projection(state)
        if (
            state["pair_id"] != configuration["pair_id"]
            or state["origin_device"] != configuration["peer_device"]
            or state["target_device"] != configuration["peer_device"]
            or state["peer_label"] != configuration["peer_label"]
        ):
            return self._projection(self._default_state())
        # Root gates can run with the state filesystem mounted read-only.
        return self._projection(self._refresh_proof(state, persist=False))
