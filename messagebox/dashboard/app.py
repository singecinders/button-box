#!/usr/bin/env python3
"""Button Box caregiver dashboard and local queue manager.

Stdlib only (http.server) — the Pi Zero doesn't need Flask. Reads the
events JSONL written by peer_service/button_send and the queue dir. Held messages
go to QUEUE_DIR/.hold and are skipped until reinstated. Deleted messages go to
QUEUE_DIR/.trash (also reinstatable), so test messages never reach the kids but
nothing is lost by accident.

Endpoints:
  GET  /               dashboard HTML
  GET  /static/<asset> dashboard JavaScript and CSS
  GET  /api/data       stats + queue + hold + trash as JSON
  GET  /api/peer       sanitized pairing, voice-proof, and health status
  GET  /audio/<f>      stream a WAV (?hold=1 or ?trash=1)
  POST /peer/offer/start, /peer/offer/cancel, /peer/join, /peer/unpair
  POST /peer/voice-test
  POST /api/ring       request an on-demand ringtone
  POST /api/hold       ?f=<file>   queue -> hold
  POST /api/resume     ?f=<file>   hold -> queue
  POST /api/delete     ?f=<file>   queue -> trash
  POST /api/reinstate  ?f=<file>   trash -> queue
"""
import json
import fcntl
import math
import os
import secrets
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import wave
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from messagebox.identity import read_box_id
from messagebox.onboarding.peer import PairingEngine, PairingError
from messagebox.onboarding.peer_setup import PeerSetup, PeerSetupError
from messagebox.peer_client import PeerClient
from messagebox.peer_config import PEER_FILE, PeerConfigError, PeerStore
from messagebox.peer_receipts import PeerReceiptStore
from messagebox.runtime_paths import OUTBOX_DIR as DEFAULT_OUTBOX_DIR
from messagebox.runtime_paths import QUEUE_DIR as DEFAULT_QUEUE_DIR
from messagebox.runtime_paths import RUNTIME_DIR, STATE_DIR
from messagebox.played_history import (
    list_played_history,
    played_history_lock,
    read_played_file,
    requeue_played_file,
)
from messagebox.settings import (
    RINGTONES,
    RevisionConflict,
    SettingsError,
    SettingsStore,
    ringtone_path,
)
from messagebox.tailnet import (
    normalize_device_name,
    normalize_tailscale_host,
    request_origin,
)
from messagebox.wifi_change import WifiChangeError, load_status as wifi_change_status
from messagebox.wifi_change import request_change as request_wifi_change

BIND = os.environ.get("MSGBOX_DASH_BIND", "wlan0").strip()
PORT = int(os.environ.get("MSGBOX_DASH_PORT", "80"))
QUEUE_DIR = str(DEFAULT_QUEUE_DIR)
HOLD_DIR = os.path.join(QUEUE_DIR, ".hold")
TRASH_DIR = os.path.join(QUEUE_DIR, ".trash")
PLAYED_DIR = os.path.join(QUEUE_DIR, ".played")
OUTBOX_DIR = str(DEFAULT_OUTBOX_DIR)
EVENTS_FILE = str(STATE_DIR / "events.jsonl")
PEER_RECEIPTS_DIR = STATE_DIR / "peer-listened-receipts"
PEER_HEALTH_CACHE_TTL = 5.0
TAILSCALE_HOST_SETTING = os.environ.get("MSGBOX_TAILSCALE_HOST", "")
RING_REQUEST_FILE = str(RUNTIME_DIR / "ring-request")
QUEUE_ACTION_LOCK = threading.Lock()
DASHBOARD_STATIC_DIR = Path(__file__).resolve().parents[1] / "onboarding" / "static"
DASHBOARD_STATIC = {
    "/": (
        DASHBOARD_STATIC_DIR.joinpath("index.html").read_bytes(),
        "text/html; charset=utf-8",
    ),
    "/static/app.js": (
        DASHBOARD_STATIC_DIR.joinpath("app.js").read_bytes(),
        "text/javascript; charset=utf-8",
    ),
    "/static/styles.css": (
        DASHBOARD_STATIC_DIR.joinpath("styles.css").read_bytes(),
        "text/css; charset=utf-8",
    ),
    "/static/clipboard.js": (
        DASHBOARD_STATIC_DIR.joinpath("clipboard.js").read_bytes(),
        "text/javascript; charset=utf-8",
    ),
}
RINGTONE_PREVIEW_LOCK = threading.Lock()
PUBLIC_MESSAGE_LOCK = threading.Lock()
PUBLIC_MESSAGES = {}
PUBLIC_MESSAGE_REVERSE = {}
PAIRING_ENGINE_LOCK = threading.Lock()
PEER_HEALTH_LOCK = threading.Lock()
PEER_UNPAIR_LOCK = threading.Lock()
PEER_UNPAIR_HANDLES = {}
_PAIRING_ENGINE = None
_PEER_HEALTH_CACHE = {}


def resolve_bind(value):
    """Resolve an interface name without broadening the no-login listener."""
    if not value:
        raise ValueError("dashboard bind interface is required")
    if not Path("/sys/class/net", value).is_dir():
        return value
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        request = struct.pack("256s", value[:15].encode("ascii"))
        response = fcntl.ioctl(control.fileno(), 0x8915, request)
    return socket.inet_ntoa(response[20:24])


def settings_store():
    return SettingsStore()


def pairing_engine():
    global _PAIRING_ENGINE
    with PAIRING_ENGINE_LOCK:
        if _PAIRING_ENGINE is None:
            _PAIRING_ENGINE = PairingEngine()
        return _PAIRING_ENGINE


def settings_payload():
    document, warning = settings_store().load()
    return {"ok": True, "settings": document, "attention": warning}


def peer_store():
    return PeerStore(PEER_FILE)


def peer_setup():
    return PeerSetup()


def peer_client():
    return PeerClient(peer_store())


def peer_receipt_store():
    return PeerReceiptStore(PEER_RECEIPTS_DIR)


def empty_voice_state():
    return {
        "status": "unpaired",
        "peer_label": None,
        "proof": {"received": False, "played": False, "replied": False},
    }


def public_pairing_state(document, *, include_phrase=False):
    if not isinstance(document, dict) or document.get("status") not in {
        "unpaired", "offer", "paired"
    }:
        raise PairingError("pairing_response_invalid")
    status = document["status"]
    label = document.get("peer_label")
    if status == "paired":
        if not isinstance(label, str) or not label or len(label) > 80:
            raise PairingError("pairing_response_invalid")
    else:
        label = None
    result = {"status": status, "peer_label": label}
    offer_id = document.get("offer_id")
    if status == "offer" and isinstance(offer_id, str) and len(offer_id) == 64:
        result["offer_id"] = offer_id
    if include_phrase:
        phrase = document.get("pairing_phrase")
        if status != "offer" or not isinstance(phrase, str) or not phrase.startswith("BBP1."):
            raise PairingError("pairing_response_invalid")
        result["pairing_phrase"] = phrase
    return result


def public_voice_state(document):
    if not isinstance(document, dict) or document.get("status") not in {
        "unpaired", "testing", "complete"
    }:
        raise PairingError("pairing_response_invalid")
    status = document["status"]
    proof = document.get("proof")
    fields = ("received", "played", "replied")
    if not isinstance(proof, dict) or any(
        not isinstance(proof.get(field), bool) for field in fields
    ):
        raise PairingError("pairing_response_invalid")
    label = document.get("peer_label")
    if status == "unpaired":
        label = None
        proof = {field: False for field in fields}
    elif not isinstance(label, str) or not label or len(label) > 80:
        raise PairingError("pairing_response_invalid")
    if status == "complete" and not all(proof[field] for field in fields):
        raise PairingError("pairing_response_invalid")
    return {
        "status": status,
        "peer_label": label,
        "proof": {field: proof[field] for field in fields},
    }


def load_peer_configuration():
    try:
        return peer_store().load(), True
    except (PeerConfigError, OSError):
        return None, False


def unpair_handle(configuration):
    pair_id = configuration["pair_id"]
    with PEER_UNPAIR_LOCK:
        for token, existing in list(PEER_UNPAIR_HANDLES.items()):
            if existing != pair_id:
                del PEER_UNPAIR_HANDLES[token]
        for token, existing in PEER_UNPAIR_HANDLES.items():
            if existing == pair_id:
                return token
        token = secrets.token_urlsafe(18)
        PEER_UNPAIR_HANDLES[token] = pair_id
        return token


def resolve_unpair_handle(token, configuration):
    if not isinstance(token, str) or not 16 <= len(token) <= 64:
        raise PairingError("stale_unpair_handle")
    with PEER_UNPAIR_LOCK:
        expected = PEER_UNPAIR_HANDLES.get(token)
    if (
        expected is None
        or configuration is None
        or expected != configuration["pair_id"]
    ):
        raise PairingError("stale_unpair_handle")
    return expected


def clear_peer_health_cache():
    with PEER_HEALTH_LOCK:
        _PEER_HEALTH_CACHE.clear()


def cached_peer_health(configuration):
    if configuration is None:
        return "unpaired"
    pair_id = configuration["pair_id"]
    now = time.monotonic()
    with PEER_HEALTH_LOCK:
        cached = _PEER_HEALTH_CACHE.get(pair_id)
        if cached is not None and now - cached[0] < PEER_HEALTH_CACHE_TTL:
            return cached[1]
    try:
        peer_client().health(pair_id=pair_id)
    except Exception:
        status = "degraded"
    else:
        status = "reachable"
    with PEER_HEALTH_LOCK:
        _PEER_HEALTH_CACHE[pair_id] = (now, status)
    return status


def peer_snapshot(*, include_offer=False):
    configuration, readable = load_peer_configuration()
    voice = empty_voice_state()
    if configuration is not None:
        pairing = {"status": "paired", "peer_label": configuration["peer_label"]}
        try:
            voice = public_voice_state(
                peer_setup().public_state_for(configuration)
            )
        except (OSError, PairingError, PeerSetupError):
            voice = {
                **empty_voice_state(),
                "status": "error",
                "peer_label": configuration["peer_label"],
            }
        health = cached_peer_health(configuration)
    else:
        pairing = {"status": "unpaired" if readable else "failed", "peer_label": None}
        health = "unpaired" if readable else "degraded"
        if include_offer and readable:
            try:
                offered = public_pairing_state(pairing_engine().public_state())
            except (OSError, PairingError):
                pass
            else:
                if offered["status"] == "offer":
                    pairing = offered
    result = {
        "peer": pairing,
        "voice_test": voice,
        "health": {"peer": health},
    }
    if include_offer and configuration is not None:
        result["unpair_token"] = unpair_handle(configuration)
    return result


def runtime_running():
    try:
        result = subprocess.run(
            ["systemctl", "is-active", "--quiet", "messagebox-button.service"],
            capture_output=True,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def runtime_state():
    wifi_connected = False
    network_name = None
    try:
        for line in Path("/proc/net/route").read_text(encoding="ascii").splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 4 and fields[0] == "wlan0" and fields[1] == "00000000":
                wifi_connected = bool(int(fields[3], 16) & 0x2)
                break
    except (OSError, ValueError):
        pass
    if wifi_connected:
        try:
            connection = subprocess.run(
                ["nmcli", "--get-values", "GENERAL.CONNECTION", "device", "show", "wlan0"],
                capture_output=True,
                check=False,
                text=True,
                timeout=2,
            )
            candidate = connection.stdout.strip()
            if connection.returncode == 0 and candidate and len(candidate) <= 64:
                network_name = candidate
        except (OSError, subprocess.SubprocessError):
            pass
    peer = peer_snapshot()
    return {
        "mode": "RUNTIME",
        "phase": "COMPLETE",
        "product": "Button Box",
        "box_id": read_box_id(),
        "setup": {
            "wifi": "complete" if wifi_connected else "attention",
            "peer": "complete" if peer["peer"]["status"] == "paired" else "attention",
            "voice_test": (
                "complete" if peer["voice_test"]["status"] == "complete" else "attention"
            ),
        },
        "health": {
            "wifi": "connected" if wifi_connected else "attention",
            "network_name": network_name,
            "peer": peer["health"]["peer"],
            "runtime": "running" if runtime_running() else "attention",
            "software_version": os.environ.get("MSGBOX_VERSION", "installed"),
        },
    }


def preview_ringtone(ringtone_id):
    document, _warning = settings_store().load()
    if ringtone_id not in RINGTONES:
        raise SettingsError("ringtone is invalid")
    preview = {**document, "ringtone_id": ringtone_id}
    path = ringtone_path(preview)
    if not path.is_file():
        raise SettingsError("ringtone is unavailable")
    if not RINGTONE_PREVIEW_LOCK.acquire(blocking=False):
        raise SettingsError("Button Box audio is busy")

    try:
        subprocess.run(
            ["aplay", "-q", "-D", os.environ.get("MSGBOX_SPK_DEV", "default"), os.fspath(path)],
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SettingsError("Button Box audio could not play") from exc
    finally:
        RINGTONE_PREVIEW_LOCK.release()


def log_event(**ev):
    ev["ts"] = time.time()
    os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
    with open(EVENTS_FILE, "a") as f:
        f.write(json.dumps(ev) + "\n")


def load_events():
    events = []
    try:
        with open(EVENTS_FILE) as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except FileNotFoundError:
        pass
    return events


def wav_meta(path):
    try:
        with wave.open(path) as w:
            dur = w.getnframes() / w.getframerate()
    except Exception:
        dur = None
    name = os.path.basename(path)
    try:
        ts = int(name.split("-", 1)[0]) / 1000
    except ValueError:
        ts = os.path.getmtime(path)
    return {"file": name, "dur": dur, "ts": ts}


def list_wavs(d):
    try:
        items = [wav_meta(os.path.join(d, f))
                 for f in os.listdir(d) if f.endswith(".wav")]
        return sorted(items, key=lambda x: x["ts"])
    except FileNotFoundError:
        return []


def public_message_token(kind, name):
    """Return a process-local opaque handle; never expose the queue filename."""
    key = (kind, name)
    with PUBLIC_MESSAGE_LOCK:
        token = PUBLIC_MESSAGE_REVERSE.get(key)
        if token is None:
            token = secrets.token_urlsafe(18)
            PUBLIC_MESSAGE_REVERSE[key] = token
            PUBLIC_MESSAGES[token] = key
        return token


def resolve_message_token(token, expected_kind):
    if not isinstance(token, str) or len(token) > 64:
        return None
    with PUBLIC_MESSAGE_LOCK:
        value = PUBLIC_MESSAGES.get(token)
    if value is None or value[0] != expected_kind:
        return None
    return value[1]


def move_queue_message(
    source_dir, destination_dir, name, *, queue_dir, exposing_to_player
):
    """Move a WAV and routing sidecar without exposing a metadata-less item."""
    source = os.path.join(source_dir, name)
    destination = os.path.join(destination_dir, name)
    source_meta = source + ".json"
    destination_meta = destination + ".json"
    # The cross-process history lock is always acquired before the dashboard's
    # process-local action lock. Replay scans and every queue move therefore
    # observe one complete state without holding either lock during playback.
    with played_history_lock(queue_dir), QUEUE_ACTION_LOCK:
        if not os.path.exists(source):
            raise FileNotFoundError(source)
        if os.path.exists(destination) or os.path.exists(destination_meta):
            raise FileExistsError(destination)
        os.makedirs(destination_dir, exist_ok=True)
        moved_wav = moved_meta = False
        try:
            # When returning to the playable queue, place routing metadata
            # first and expose the WAV last. When holding/deleting, hide the
            # WAV first so the button cannot claim it mid-move.
            if exposing_to_player and os.path.exists(source_meta):
                os.replace(source_meta, destination_meta)
                moved_meta = True
            os.replace(source, destination)
            moved_wav = True
            if not exposing_to_player and os.path.exists(source_meta):
                os.replace(source_meta, destination_meta)
                moved_meta = True
        except Exception:
            # Best-effort rollback in the inverse safe order.
            if exposing_to_player:
                if moved_wav and os.path.exists(destination):
                    os.replace(destination, source)
                if moved_meta and os.path.exists(destination_meta):
                    os.replace(destination_meta, source_meta)
            else:
                if moved_meta and os.path.exists(destination_meta):
                    os.replace(destination_meta, source_meta)
                if moved_wav and os.path.exists(destination):
                    os.replace(destination, source)
            raise


def p2p_received(event):
    return (
        event.get("protocol") == "p2p-v1"
        and all(
            isinstance(event.get(field), str)
            for field in ("pair_id", "origin_device", "message_id")
        )
    )


def p2p_sent(event):
    return all(
        isinstance(event.get(field), str)
        for field in ("pair_id", "target", "message_id")
    )


def safe_peer_label(configuration, event=None):
    pair_id = event.get("pair_id") if isinstance(event, dict) else None
    if isinstance(configuration, dict):
        current_pair = configuration.get("pair_id")
        if pair_id is None or pair_id == current_pair:
            return configuration.get("peer_label") or "Peer box"
    if isinstance(pair_id, str) and pair_id:
        return "Removed peer"
    return "Peer box"


def guided_outbox_counts():
    """Content-free delivery health; routing metadata never leaves the Pi."""
    counts = {"pending": 0, "attention": 0}
    try:
        paths = [
            os.path.join(OUTBOX_DIR, name, "job.json")
            for name in os.listdir(OUTBOX_DIR)
            if name.endswith(".job")
        ]
    except FileNotFoundError:
        return counts
    for path in paths:
        try:
            with open(path) as handle:
                state = json.load(handle).get("state", "pending")
        except (OSError, ValueError):
            state = "failed"
        if state == "pending":
            counts["pending"] += 1
        elif state in {"approving", "failed", "uncertain"}:
            counts["attention"] += 1
    return counts


def guided_outbox_states():
    """Map internal message IDs to delivery state for session correlation only."""
    states = {}
    try:
        names = [name for name in os.listdir(OUTBOX_DIR) if name.endswith(".job")]
    except FileNotFoundError:
        return states
    for name in names:
        try:
            with open(os.path.join(OUTBOX_DIR, name, "job.json")) as handle:
                job = json.load(handle)
            if job.get("message_id"):
                states[job["message_id"]] = job.get("state", "pending")
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    return states


OUTCOME_LABELS = {
    "delivered": ("Delivered", "ok"),
    "queued": ("Approved · waiting", "warn"),
    "sending": ("Sending", "warn"),
    "retrying": ("Retrying silently", "warn"),
    "needs_attention": ("Delivery needs attention", "bad"),
    "approved": ("Approved · delivery unknown", "warn"),
    "no_speech": ("No speech captured", "dim"),
    "not_sent": ("Not approved", "dim"),
    "played_only": ("Played", "ok"),
    "interrupted": ("Interrupted", "bad"),
    "incomplete": ("Incomplete", "bad"),
    "in_progress": ("In progress", "warn"),
}


def build_guided_observability(
    events, configuration, outbox_states=None, now=None, limit=30, replay_history=None
):
    """Build a content-free behavioral funnel and recent session timeline.

    Pair, message, session and queue identities are used only for local
    correlation and are never returned by this function.
    """
    outbox_states = outbox_states or {}
    now = time.time() if now is None else now
    ordered = sorted(
        (event for event in events if isinstance(event.get("ts"), (int, float))),
        key=lambda event: event["ts"],
    )
    received = [
        event
        for event in ordered
        if event.get("type") == "received" and p2p_received(event)
    ]
    received_by_file = {
        event.get("file"): event for event in received if event.get("file")
    }
    received_by_id = {
        event.get("message_id"): event for event in received if event.get("message_id")
    }
    received_by_identity = {
        (event.get("pair_id"), event.get("origin_device"), event.get("message_id")): event
        for event in received
    }
    replay_history = replay_history or {}
    used_sources = set()
    sessions = {}
    session_order = []

    def source_for(event):
        source_file = event.get("source_file")
        source = received_by_file.get(source_file)
        confidence = "exact" if source else None
        if source is None and source_file:
            # The guided event retains the original composite identity even
            # after replay sidecars have been archived and aliases removed.
            identity = (
                event.get("source_pair_id"),
                event.get("source_origin_device"),
                event.get("source_message_id"),
            )
            if all(isinstance(value, str) and value for value in identity):
                source = received_by_identity.get(identity)
                if source is None:
                    received_at = event.get("source_received_at")
                    if (
                        type(received_at) not in (int, float)
                        or not math.isfinite(received_at)
                        or received_at < 0
                    ):
                        received_at = None
                    source = {
                        "protocol": "p2p-v1",
                        "pair_id": identity[0],
                        "origin_device": identity[1],
                        "message_id": identity[2],
                        "file": source_file,
                        "ts": received_at,
                    }
                confidence = "exact"
        if source is None and source_file:
            # Older replay records without durable source identity can still
            # use their preserved original message ID alias.
            original_id = replay_history.get(source_file)
            if original_id:
                source = received_by_id.get(original_id)
                confidence = "exact" if source else None
        if source is None and not source_file:
            # Only source-less legacy sessions may use the FIFO heuristic. An
            # unknown explicit source or replay never guesses another generation.
            for candidate in received:
                filename = candidate.get("file")
                if (
                    filename
                    and filename not in used_sources
                    and candidate["ts"] <= event["ts"]
                ):
                    source = candidate
                    source_file = filename
                    confidence = "oldest_first"
                    break
        if source_file:
            used_sources.add(source_file)
        return source, confidence

    def latest_open(flow=None, event_ts=None):
        for session in reversed(session_order):
            if flow and session["flow"] != flow:
                continue
            if event_ts is not None and session["ts"] > event_ts:
                continue
            if session.get("ended_at") is None:
                return session
        return None

    for event in ordered:
        kind = event.get("type")
        sid = event.get("session_id")
        if kind == "guided_session_started":
            sid = sid or f"legacy-{len(session_order)}-{event['ts']}"
            source = confidence = None
            if event.get("flow") == "reply":
                source, confidence = source_for(event)
            source_label = safe_peer_label(configuration, source or event)
            session = {
                "_sid": sid,
                "_message_id": None,
                "_pair_id": source.get("pair_id") if source and confidence == "exact" else None,
                "ts": event["ts"],
                "flow": event.get("flow") or "unknown",
                "sender": (
                    "Child" if event.get("flow") == "standalone" else source_label
                ),
                "chat": source_label if event.get("flow") == "reply" else None,
                "source_confidence": confidence,
                "received_at": source.get("ts") if source else None,
                "played_at": None,
                "reviewed_at": None,
                "approved_at": None,
                "delivered_at": None,
                "listened_at": None,
                "listeners": [],
                "ended_at": None,
                "duration": None,
                "actions": [],
                "outcome": "in_progress",
            }
            sessions[sid] = session
            session_order.append(session)
            continue

        session = sessions.get(sid)
        if session is None and kind == "guided_press" and event.get("action") != "start_session":
            session = latest_open(event_ts=event["ts"])
        if session is None and kind == "guided_session_interrupted":
            session = latest_open(event.get("flow"), event["ts"])
        if session is None:
            continue

        if kind == "guided_inbound_played":
            session["played_at"] = event["ts"]
        elif kind == "guided_playback_only":
            session["ended_at"] = event["ts"]
            session["outcome"] = "played_only"
        elif kind in {"guided_review_played", "guided_review_approved"}:
            session["reviewed_at"] = event["ts"]
            session["duration"] = event.get("duration")
        elif kind == "guided_press":
            action = event.get("action")
            if action and action not in session["actions"]:
                session["actions"].append(action)
        elif kind == "guided_approved":
            session["approved_at"] = event["ts"]
            session["ended_at"] = event["ts"]
            session["duration"] = event.get("duration", session["duration"])
            session["_message_id"] = event.get("message_id")
            session["outcome"] = "approved"
        elif kind == "guided_recording_empty":
            session["ended_at"] = event["ts"]
            session["outcome"] = "no_speech"
        elif kind == "guided_deleted":
            session["ended_at"] = event["ts"]
            session["outcome"] = "not_sent"
        elif kind == "guided_session_interrupted":
            session["ended_at"] = event["ts"]
            session["outcome"] = "interrupted"

    by_message_id = {
        session["_message_id"]: session
        for session in session_order
        if session.get("_message_id")
    }
    for event in ordered:
        kind = event.get("type")
        if kind == "sent" and not p2p_sent(event):
            continue
        if kind == "listen_receipt" and not all(
            isinstance(event.get(field), str) for field in ("pair_id", "message_id")
        ):
            continue
        session = by_message_id.get(event.get("message_id"))
        if not session:
            continue
        if kind in {"sent", "listen_receipt"}:
            pair_id = event.get("pair_id")
            if session["_pair_id"] is not None and session["_pair_id"] != pair_id:
                continue
            session["_pair_id"] = pair_id
        if kind == "sent":
            session["delivered_at"] = event["ts"]
            session["outcome"] = "delivered"
        elif kind == "outbox_retry":
            session["outcome"] = "retrying"
        elif kind in {"outbox_failed", "outbox_uncertain"}:
            session["outcome"] = "needs_attention"
        elif kind == "listen_receipt":
            listener = safe_peer_label(configuration, event)
            if listener not in session["listeners"]:
                session["listeners"].append(listener)
            session["listened_at"] = event["ts"]

    for session in session_order:
        if session["outcome"] == "approved":
            state = outbox_states.get(session.get("_message_id"))
            session["outcome"] = {
                "pending": "queued",
                "sending": "sending",
                "approving": "needs_attention",
                "failed": "needs_attention",
                "uncertain": "needs_attention",
            }.get(state, "approved")
        if session["outcome"] == "in_progress" and now - session["ts"] > 120:
            session["outcome"] = "incomplete"

    cutoff = now - 7 * 86400
    recent = [session for session in session_order if session["ts"] >= cutoff]
    replies = [
        session
        for session in recent
        if session["flow"] == "reply" and session["outcome"] != "played_only"
    ]
    reviewed = [session for session in recent if session["reviewed_at"] is not None]
    approved_outcomes = {
        "approved", "queued", "sending", "retrying", "needs_attention", "delivered"
    }
    approved = [session for session in recent if session["outcome"] in approved_outcomes]
    approved_replies = [session for session in replies if session["outcome"] in approved_outcomes]
    play_waits = [
        session["played_at"] - session["received_at"]
        for session in replies
        if session["played_at"] is not None and session["received_at"] is not None
    ]

    def percentage(numerator, denominator):
        return round(100 * numerator / denominator) if denominator else None

    behavior = {
        "period_days": 7,
        "reply_sessions": len(replies),
        "reply_approved": len(approved_replies),
        "reply_rate": percentage(len(approved_replies), len(replies)),
        "reviewed": len(reviewed),
        "review_send_rate": percentage(len(approved), len(reviewed)),
        "no_speech": sum(session["outcome"] == "no_speech" for session in recent),
        "not_sent": sum(session["outcome"] == "not_sent" for session in recent),
        "incomplete": sum(
            session["outcome"] in {"incomplete", "interrupted"} for session in recent
        ),
        "standalone_sessions": sum(
            session["flow"] == "standalone" for session in recent
        ),
        "listened_messages": sum(bool(session["listeners"]) for session in recent),
        "avg_wait_to_play_s": round(sum(play_waits) / len(play_waits), 1)
        if play_waits
        else None,
    }

    def stages_for(session):
        outcome = session["outcome"]
        stopped = "stop_recording" in session["actions"]
        reviewed = session["reviewed_at"] is not None
        approved = session["approved_at"] is not None
        stages = []

        def add(label, state):
            stages.append({"label": label, "state": state})

        if session["flow"] == "reply":
            add("Received", "done")
            if session["played_at"] is not None:
                add("Played", "done")
            elif outcome in {"incomplete", "interrupted"}:
                add("Interrupted", "failed")
            else:
                add("Played", "current" if outcome == "in_progress" else "muted")
        else:
            add("Started", "done")

        if outcome == "no_speech":
            add("No speech", "failed")
        elif stopped or reviewed:
            add("Recorded", "done")
        else:
            add("Recorded", "current" if outcome == "in_progress" else "muted")

        if reviewed:
            add("Reviewed", "done")
        elif outcome in {"incomplete", "interrupted"} and stopped:
            add("Interrupted", "failed")
        else:
            add("Reviewed", "muted")

        if approved:
            add("Approved", "done")
        elif outcome == "not_sent":
            add("Not approved", "failed")
        elif outcome == "in_progress" and reviewed:
            add("Approve", "current")
        else:
            add("Approved", "muted")

        if outcome == "delivered":
            add("Sent", "done")
        elif outcome in {"approved", "queued", "sending", "retrying"}:
            add("Waiting", "current")
        elif outcome == "needs_attention":
            add("Send failed", "failed")
        else:
            add("Sent", "muted")
        return stages

    timeline = []
    for session in reversed(session_order[-limit:]):
        journey = []
        if session["flow"] == "reply":
            journey.append("Message received")
        else:
            journey.append("New message started")
        if session["played_at"] is not None:
            journey.append("Message played")
        if "stop_recording" in session["actions"]:
            journey.append("Stop pressed")
        if session["reviewed_at"] is not None:
            duration = session["duration"]
            journey.append(
                f"Recording reviewed ({duration:.1f}s)"
                if isinstance(duration, (int, float))
                else "Recording reviewed"
            )
        if session["approved_at"] is not None:
            journey.append("Send approved")
        if session["outcome"] == "delivered":
            journey.append("Delivered")
        elif session["outcome"] == "played_only":
            journey.append("Playback complete")
        elif session["outcome"] == "not_sent":
            journey.append("Not approved · deleted")
        elif session["outcome"] == "no_speech":
            journey.append("No meaningful speech")
        elif session["outcome"] in {"incomplete", "interrupted"}:
            journey.append("Session ended early")
        for listener in session["listeners"]:
            journey.append(f"{listener} listened")
        label, tone = OUTCOME_LABELS[session["outcome"]]
        timeline.append(
            {
                "ts": session["ts"],
                "flow": session["flow"],
                "sender": session["sender"],
                "chat": session["chat"],
                "source_confidence": session["source_confidence"],
                "outcome": session["outcome"],
                "outcome_label": label,
                "outcome_tone": tone,
                "duration": session["duration"],
                "listeners": list(session["listeners"]),
                "wait_to_play_s": round(
                    session["played_at"] - session["received_at"], 1
                )
                if session["played_at"] is not None
                and session["received_at"] is not None
                else None,
                "stages": stages_for(session),
                "journey": journey,
            }
        )
    return {"behavior": behavior, "interactions": timeline}


def build_data():
    events = load_events()
    configuration, _readable = load_peer_configuration()
    days = 14
    today = time.strftime("%Y-%m-%d")
    day_keys = [time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * i))
                for i in range(days - 1, -1, -1)]
    sent_day = defaultdict(int)
    recv_day = defaultdict(int)
    by_chat_in = defaultdict(int)
    by_chat_out = defaultdict(int)
    durs_sent, durs_recv, waits = [], [], []
    plays = rings = listened = 0
    file_meta = {}
    identity_meta = {}
    replay_history = {}
    for event in events:
        if not isinstance(event.get("ts"), (int, float)):
            continue
        day = time.strftime("%Y-%m-%d", time.localtime(event["ts"]))
        kind = event.get("type")
        if kind == "sent" and p2p_sent(event):
            sent_day[day] += 1
            by_chat_out[safe_peer_label(configuration, event)] += 1
            if event.get("dur"):
                durs_sent.append(event["dur"])
        elif kind == "received" and p2p_received(event):
            recv_day[day] += 1
            by_chat_in[safe_peer_label(configuration, event)] += 1
            if event.get("dur"):
                durs_recv.append(event["dur"])
            if event.get("file"):
                file_meta[event["file"]] = event
            identity_meta[
                (event["pair_id"], event["origin_device"], event["message_id"])
            ] = event
        elif kind == "played":
            plays += 1
            if event.get("wait_s") is not None:
                waits.append(event["wait_s"])
        elif kind == "ring":
            rings += 1
        elif kind == "listen_receipt" and all(
            isinstance(event.get(field), str) for field in ("pair_id", "message_id")
        ):
            listened += 1

    def raw_metadata(directory, name):
        try:
            with open(os.path.join(directory, name) + ".json") as handle:
                return json.load(handle)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return {}

    def message_identity(directory, name, metadata=None):
        if metadata is None:
            metadata = raw_metadata(directory, name)
        if not isinstance(metadata, dict):
            metadata = {}

        history_name = metadata.get("replay_history_file")
        if not isinstance(history_name, str):
            history_name = name
        event = file_meta.get(history_name) or file_meta.get(name)
        source = event
        if metadata.get("protocol") == "p2p-v1":
            identity = tuple(
                metadata.get(field)
                for field in ("pair_id", "origin_device", "message_id")
            )
            if all(isinstance(value, str) for value in identity):
                event = identity_meta.get(identity) or event
            source = metadata
        if source is None:
            return "Peer box", "Peer box"
        label = safe_peer_label(configuration, source)
        return label, label

    queue = list_wavs(QUEUE_DIR)
    hold = list_wavs(HOLD_DIR)
    trash = list_wavs(TRASH_DIR)
    for kind, directory, items in (
        ("queue", QUEUE_DIR, queue),
        ("hold", HOLD_DIR, hold),
        ("trash", TRASH_DIR, trash),
    ):
        for item in items:
            metadata = raw_metadata(directory, item["file"])
            if metadata.get("replay_history_file") and metadata.get("message_id"):
                replay_history[item["file"]] = metadata["message_id"]
            item["chat"], item["sender"] = message_identity(directory, item["file"], metadata)
            item["token"] = public_message_token(kind, item.pop("file"))

    recent = []
    for record in list_played_history(QUEUE_DIR):
        metadata = record["metadata"]
        if metadata.get("replay_name") and metadata.get("message_id"):
            replay_history[metadata["replay_name"]] = metadata["message_id"]
        chat, sender = message_identity(
            PLAYED_DIR, record["file"], metadata=metadata
        )
        recent.append(
            {
                "ts": record["played_at"],
                "dur": record["metadata"].get("duration_s"),
                "chat": chat,
                "sender": sender,
                "media_kind": "voice_message",
                "available": record["available"],
                "queued": record["queued"],
                "token": public_message_token("played", record["file"]),
            }
        )

    def avg(values):
        return round(sum(values) / len(values), 1) if values else None

    outbox = guided_outbox_counts()
    observability = build_guided_observability(
        events, configuration, guided_outbox_states(), replay_history=replay_history
    )
    return {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "today": today,
        "cards": {
            "sent_total": sum(sent_day.values()),
            "recv_total": sum(recv_day.values()),
            "sent_today": sent_day[today],
            "recv_today": recv_day[today],
            "plays": plays,
            "rings": rings,
            "listened": listened,
            "listened_pending": peer_receipt_store().pending_count(),
            "avg_sent_dur": avg(durs_sent),
            "avg_recv_dur": avg(durs_recv),
            "avg_wait_min": round(avg(waits) / 60, 1) if waits else None,
            "outbox_pending": outbox["pending"],
            "outbox_attention": outbox["attention"],
        },
        "days": day_keys,
        "sent_per_day": [sent_day[d] for d in day_keys],
        "recv_per_day": [recv_day[d] for d in day_keys],
        "by_chat_in": sorted(by_chat_in.items(), key=lambda item: -item[1]),
        "by_chat_out": sorted(by_chat_out.items(), key=lambda item: -item[1]),
        "behavior": observability["behavior"],
        "interactions": observability["interactions"],
        "queue": queue,
        "hold": hold,
        "trash": trash,
        "recently_played": recent,
    }


def safe_name(raw):
    name = os.path.basename(urllib.parse.unquote(raw))
    if not name.endswith(".wav") or "/" in name or name.startswith("."):
        return None
    return name


class Handler(BaseHTTPRequestHandler):
    local_host = None
    tailscale_host = None

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'self'; object-src 'none'; script-src 'self'; "
            "style-src 'self'; connect-src 'self'; media-src 'self'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.end_headers()
        self.wfile.write(data)

    def _require_json(self):
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._send(415, json.dumps({"ok": False, "error": "application/json required"}))
            return False
        return True

    def _trusted_origin(self):
        headers = getattr(self, "headers", {})
        host = headers.get("Host", "")
        local_host = self.local_host
        http_hosts = (local_host,) if local_host else ()
        client = getattr(self, "client_address", ("", 0))
        return request_origin(
            host,
            remote_addr=client[0],
            forwarded_proto=headers.get("X-Forwarded-Proto"),
            http_hosts=http_hosts,
            tailscale_host=self.tailscale_host,
        )

    def _require_trusted_host(self):
        if self._trusted_origin() is None:
            self._send(400, json.dumps({"ok": False, "error": "invalid dashboard address"}))
            return False
        return True

    def _require_same_origin(self):
        headers = getattr(self, "headers", {})
        if headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
            self._send(403, json.dumps({"ok": False, "error": "cross-site request rejected"}))
            return False
        expected_origin = self._trusted_origin()
        if expected_origin is None:
            self._send(400, json.dumps({"ok": False, "error": "invalid dashboard address"}))
            return False
        origin = headers.get("Origin")
        if origin and origin.rstrip("/").casefold() != expected_origin.casefold():
            self._send(403, json.dumps({"ok": False, "error": "cross-site request rejected"}))
            return False
        return True

    def _json_body(self, limit=16384):
        if not self._require_json():
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send(400, json.dumps({"ok": False, "error": "invalid request size"}))
            return None
        if length < 2 or length > limit:
            self._send(400, json.dumps({"ok": False, "error": "invalid request size"}))
            return None
        try:
            payload = json.loads(self.rfile.read(length))
        except (UnicodeError, json.JSONDecodeError):
            self._send(400, json.dumps({"ok": False, "error": "invalid JSON"}))
            return None
        if not isinstance(payload, dict):
            self._send(400, json.dumps({"ok": False, "error": "request must be an object"}))
            return None
        return payload

    def _form_body(self, limit=8192):
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            self._send(415, json.dumps({"ok": False, "error": "form submission required"}))
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > limit:
                raise ValueError
            text = self.rfile.read(length).decode("utf-8")
            # strict_parsing rejects an empty string, but an empty body is how
            # the endpoints that take no fields are called.
            pairs = (
                urllib.parse.parse_qsl(text, keep_blank_values=True, strict_parsing=True)
                if text
                else []
            )
            if len({key for key, _value in pairs}) != len(pairs):
                raise ValueError
            return dict(pairs)
        except (UnicodeError, ValueError):
            self._send(400, json.dumps({"ok": False, "error": "invalid form submission"}))
            return None

    def do_GET(self):
        if not self._require_trusted_host():
            return
        url = urllib.parse.urlparse(self.path)
        static = DASHBOARD_STATIC.get(url.path)
        if static is not None:
            return self._send(200, *static)
        if url.path == "/api/state":
            return self._send(200, json.dumps(runtime_state()))
        if url.path == "/api/settings":
            return self._send(200, json.dumps(settings_payload()))
        if url.path == "/api/peer":
            return self._send(200, json.dumps(peer_snapshot(include_offer=True)))
        if url.path == "/api/wifi-change":
            try:
                return self._send(200, json.dumps(wifi_change_status()))
            except WifiChangeError as exc:
                return self._send(503, json.dumps({"error": str(exc)}))
        if url.path == "/api/data":
            return self._send(200, json.dumps(build_data()))
        if url.path.startswith("/audio/"):
            query = urllib.parse.parse_qs(url.query or "")
            if query.get("played") == ["1"]:
                d, kind = PLAYED_DIR, "played"
            elif query.get("hold") == ["1"]:
                d, kind = HOLD_DIR, "hold"
            elif query.get("trash") == ["1"]:
                d, kind = TRASH_DIR, "trash"
            else:
                d, kind = QUEUE_DIR, "queue"
            token = urllib.parse.unquote(url.path[len("/audio/"):])
            name = resolve_message_token(token, kind)
            if not name:
                return self._send(400, "{}")
            if kind == "played":
                try:
                    return self._send(
                        200, read_played_file(QUEUE_DIR, name), "audio/wav"
                    )
                except FileNotFoundError:
                    return self._send(404, "{}")
            path = os.path.join(d, name)
            if not os.path.exists(path):
                return self._send(404, "{}")
            with open(path, "rb") as f:
                return self._send(200, f.read(), "audio/wav")
        return self._send(404, "{}")

    def do_PUT(self):
        url = urllib.parse.urlparse(self.path)
        if url.path != "/api/settings":
            return self._send(404, "{}")
        if not self._require_same_origin():
            return
        payload = self._json_body()
        if payload is None:
            return
        try:
            if set(payload) != {"revision", "settings"}:
                raise SettingsError("settings request has an invalid schema")
            document = settings_store().update(payload["settings"], payload["revision"])
        except RevisionConflict as exc:
            return self._send(409, json.dumps({"ok": False, "error": str(exc)}))
        except (OSError, SettingsError) as exc:
            return self._send(400, json.dumps({"ok": False, "error": str(exc)}))
        log_event(type="settings_updated", revision=document["revision"])
        return self._send(200, json.dumps({"ok": True, "settings": document, "attention": False}))

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        if not self._require_same_origin():
            return
        if url.path == "/api/ringtone-preview":
            payload = self._json_body(1024)
            if payload is None:
                return
            try:
                if set(payload) != {"ringtone_id"}:
                    raise SettingsError("ringtone preview request is invalid")
                preview_ringtone(payload["ringtone_id"])
            except SettingsError as exc:
                return self._send(409, json.dumps({"ok": False, "error": str(exc)}))
            return self._send(200, json.dumps({"ok": True}))
        if url.path in {
            "/peer/offer/start",
            "/peer/offer/cancel",
            "/peer/join",
            "/peer/unpair",
            "/peer/voice-test",
        }:
            payload = self._form_body()
            if payload is None:
                return
            invalid_messages = {
                "/peer/offer/start": "Invalid peer offer request",
                "/peer/offer/cancel": "Invalid pairing cancellation",
                "/peer/join": "Enter a pairing phrase",
                "/peer/unpair": "Invalid peer unpairing request",
                "/peer/voice-test": "Invalid voice-test request",
            }
            expected = (
                {"phrase"}
                if url.path == "/peer/join"
                else {"token"}
                if url.path == "/peer/unpair"
                else set()
            )
            if set(payload) != expected or (
                url.path == "/peer/join" and not payload["phrase"]
            ):
                return self._send(
                    400, json.dumps({"error": invalid_messages[url.path]})
                )
            try:
                engine = pairing_engine()
                if url.path == "/peer/offer/start":
                    result = public_pairing_state(
                        engine.start_offer(), include_phrase=True
                    )
                elif url.path == "/peer/offer/cancel":
                    result = public_pairing_state(engine.cancel())
                elif url.path == "/peer/join":
                    result = public_pairing_state(engine.join(payload["phrase"]))
                elif url.path == "/peer/unpair":
                    expected_pair = resolve_unpair_handle(
                        payload["token"], peer_store().load()
                    )
                    result = public_pairing_state(
                        engine.unpair(expected_pair_id=expected_pair)
                    )
                else:
                    result = public_voice_state(engine.voice_state())
                    if result["status"] == "unpaired":
                        return self._send(
                            409, json.dumps({"error": "Pair a peer before testing voice"})
                        )
                if url.path != "/peer/voice-test":
                    clear_peer_health_cache()
                return self._send(200, json.dumps(result))
            except PairingError as exc:
                if url.path == "/peer/join" and exc.code in {
                    "invalid_pairing_phrase", "offer_expired"
                }:
                    return self._send(
                        400,
                        json.dumps({"error": "Pairing phrase is invalid or expired"}),
                    )
                if exc.code in {
                    "already_paired",
                    "pairing_in_progress",
                    "wrong_pairing_generation",
                    "peer_not_paired",
                    "pairing_rejected",
                    "third_party_rejected",
                    "self_pairing_rejected",
                    "tailscale_identity_mismatch",
                    "stale_unpair_handle",
                }:
                    return self._send(
                        409, json.dumps({"error": "Peer pairing cannot be updated now"})
                    )
                return self._send(
                    503, json.dumps({"error": "Peer setup is temporarily unavailable"})
                )
            except OSError:
                return self._send(
                    503, json.dumps({"error": "Peer setup is temporarily unavailable"})
                )
        if url.path == "/api/wifi-change":
            payload = self._json_body(2048)
            if payload is None:
                return
            try:
                request_wifi_change(payload)
                return self._send(
                    202,
                    json.dumps(
                        {
                            "status": "connecting",
                            "message": "Reconnect this phone after Button Box changes networks",
                        }
                    ),
                )
            except WifiChangeError as exc:
                return self._send(409, json.dumps({"error": str(exc)}))
            except OSError:
                return self._send(503, json.dumps({"error": "Wi-Fi change is unavailable"}))
        if url.path == "/api/ring":
            try:
                # O_EXCL makes repeated taps idempotent until the button service
                # consumes the request. The marker persists while it is busy.
                os.makedirs(os.path.dirname(RING_REQUEST_FILE) or ".", exist_ok=True)
                fd = os.open(RING_REQUEST_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
            except OSError as e:
                return self._send(500, json.dumps({"ok": False, "error": str(e)}))
            return self._send(202, '{"ok":true,"status":"queued"}')
        if url.path == "/api/requeue":
            q = urllib.parse.parse_qs(url.query or "")
            token = (q.get("f") or [""])[0]
            name = resolve_message_token(token, "played")
            if not name:
                return self._send(400, "{}")
            try:
                status = requeue_played_file(QUEUE_DIR, name)
            except FileNotFoundError:
                return self._send(
                    409,
                    json.dumps({"ok": False, "error": "Audio is no longer available"}),
                )
            except ValueError as exc:
                return self._send(409, json.dumps({"ok": False, "error": str(exc)}))
            except OSError as exc:
                return self._send(500, json.dumps({"ok": False, "error": str(exc)}))
            log_event(type="dash_requeue_played", status=status)
            return self._send(200, json.dumps({"ok": True, "status": status}))
        q = urllib.parse.parse_qs(url.query or "")
        if url.path == "/api/hold":
            source_kind, source_dir, destination_dir = "queue", QUEUE_DIR, HOLD_DIR
            ev = "dash_hold"
        elif url.path == "/api/resume":
            source_kind, source_dir, destination_dir = "hold", HOLD_DIR, QUEUE_DIR
            ev = "dash_resume"
        elif url.path == "/api/delete":
            source_kind, source_dir, destination_dir = "queue", QUEUE_DIR, TRASH_DIR
            ev = "dash_delete"
        elif url.path == "/api/reinstate":
            source_kind, source_dir, destination_dir = "trash", TRASH_DIR, QUEUE_DIR
            ev = "dash_reinstate"
        else:
            return self._send(404, "{}")
        token = (q.get("f") or [""])[0]
        name = resolve_message_token(token, source_kind)
        if not name:
            return self._send(400, "{}")
        try:
            move_queue_message(
                source_dir,
                destination_dir,
                name,
                queue_dir=QUEUE_DIR,
                exposing_to_player=destination_dir == QUEUE_DIR,
            )
        except FileNotFoundError:
            return self._send(
                409,
                json.dumps({"ok": False, "error": "Message was claimed by Button Box"}),
            )
        except FileExistsError:
            return self._send(
                409,
                json.dumps({"ok": False, "error": "Message already exists in destination"}),
            )
        except OSError as exc:
            return self._send(
                500, json.dumps({"ok": False, "error": str(exc)})
            )
        log_event(type=ev, file=name)
        return self._send(200, '{"ok":true}')

    def log_message(self, fmt, *args):  # quiet the access log
        pass


def dashboard_bind_addresses(bind, tailscale_host):
    """Return the narrow LAN listener plus loopback for Tailscale Serve."""
    primary = resolve_bind(bind)
    addresses = [primary]
    if tailscale_host and primary not in {"127.0.0.1", "0.0.0.0"}:
        addresses.append("127.0.0.1")
    return addresses


def serve_dashboard(server_factory=ThreadingHTTPServer):
    device_name = normalize_device_name(socket.gethostname())
    local_host = f"{device_name}.local"
    tailscale_host = normalize_tailscale_host(
        TAILSCALE_HOST_SETTING, device_host=device_name
    )
    handler = type(
        "ConfiguredHandler",
        (Handler,),
        {"local_host": local_host, "tailscale_host": tailscale_host},
    )
    addresses = dashboard_bind_addresses(BIND, tailscale_host)
    os.makedirs(HOLD_DIR, exist_ok=True)
    os.makedirs(TRASH_DIR, exist_ok=True)
    servers = [server_factory((address, PORT), handler) for address in addresses]
    for server in servers[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    print(
        "dashboard on " + ", ".join(f"http://{address}:{PORT}" for address in addresses),
        flush=True,
    )
    servers[0].serve_forever()


if __name__ == "__main__":
    serve_dashboard()
