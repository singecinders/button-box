#!/usr/bin/env python3
"""Button Box physical-button service with caregiver-selectable interaction."""

import json
import os
import queue
import select
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from gpiozero import Button, LED

from messagebox.guided_reply import (
    EnergyVAD,
    GuidedSession,
    OutboxStore,
    RecordingResult,
    claim_inbox_file,
    discard_held_playback_press,
    invalid_prompt_files,
    raw_pcm_to_trimmed_wav,
    recover_inflight_files,
    release_inbox_file,
    should_ring_after_unsent_session,
)
from messagebox.peer_client import PeerClient
from messagebox.peer_config import PEER_FILE, PeerConfigError, PeerStore
from messagebox.peer_receipts import AnnouncementGate, PeerReceiptStore, ReceiptOutbox
from messagebox.peer_sender import PeerJobSender, send_receipt_job
from messagebox.played_history import archive_played_file
from messagebox.runtime_paths import APP_DIR, OUTBOX_DIR as DEFAULT_OUTBOX_DIR
from messagebox.runtime_paths import QUEUE_DIR as DEFAULT_QUEUE_DIR
from messagebox.runtime_paths import RUNTIME_DIR, STATE_DIR as DEFAULT_STATE_DIR
from messagebox.settings import SettingsReader, ringtone_path


MIC_DEV = os.environ.get("MSGBOX_MIC_DEV", "plughw:CARD=Device,DEV=0")
SPK_DEV = os.environ.get("MSGBOX_SPK_DEV", "plughw:CARD=Device_1,DEV=0")
SPEAKER_CARD = os.environ.get("MSGBOX_SPEAKER_CARD", "Device")
SPEAKER_CONTROL = os.environ.get("MSGBOX_SPEAKER_CONTROL", "PCM")
BUTTON_PIN = int(os.environ.get("MSGBOX_BUTTON_PIN", "17"))
LED_PIN = int(os.environ.get("MSGBOX_LED_PIN", "26"))
QUEUE_DIR = str(DEFAULT_QUEUE_DIR)
OUTBOX_DIR = str(DEFAULT_OUTBOX_DIR)
STATE_DIR = str(DEFAULT_STATE_DIR)
TEMP_DIR = os.path.join(str(RUNTIME_DIR), "guided-reply-tmp")
EVENTS_FILE = os.path.join(STATE_DIR, "events.jsonl")
LISTENED_DIR = os.path.join(STATE_DIR, "peer-listened-receipts")
RECEIPT_OUTBOX_DIR = os.path.join(STATE_DIR, "peer-receipt-outbox")
LISTENED_FALLBACK_WAV = os.environ.get(
    "MSGBOX_LISTENED_FALLBACK_WAV",
    str(APP_DIR / "sounds" / "listen-receipts" / "someone-listened.wav"),
)
SEND_SUCCESS_WAV = str(APP_DIR / "sounds" / "feedback" / "sent-swoosh.wav")
send_success_notices = queue.SimpleQueue()

LISTENED_POLL_S = float(os.environ.get("MSGBOX_LISTENED_POLL_S", "0.2"))
LISTENED_RETRY_S = float(os.environ.get("MSGBOX_LISTENED_RETRY_S", "30"))
RING_REQUEST_FILE = str(RUNTIME_DIR / "ring-request")
GUIDED_SILENCE_SECONDS = float(os.environ.get("MSGBOX_GUIDED_SILENCE_SECONDS", "20"))
PROMPT_DIR = Path(
    os.environ.get(
        "MSGBOX_PROMPT_DIR",
        str(APP_DIR / "sounds" / "guided-reply"),
    )
)
PROMPTS = {
    "reply": PROMPT_DIR / "reply-countdown.wav",
    "standalone": PROMPT_DIR / "standalone-countdown.wav",
    "send": PROMPT_DIR / "press-to-send.wav",
    "delete_warning": PROMPT_DIR / "delete-warning.wav",
    "not_sent": PROMPT_DIR / "not-sent.wav",
}

# Quiet hours: lamp dark, no ringtone (messages still queue; a deliberate press
# still plays). Overnight arrivals do not ring when quiet hours end.
RING_PHRASE = [
    (True, 1.2),
    (True, 1.6),
    (False, 0.4),
    (True, 1.2),
    (True, 1.6),
    (False, 0.6),
] * 3
# The audible press acknowledgement doubles as the hold-intent window. A press
# released while the cue plays remains a playback tap; a press still held when
# it ends starts capture immediately after the speaker is quiet.
MIN_HOLD_S = 0.4
POLL_S = 0.005
SETTLE_OPEN_S = 0.5
CONFIRM_PRESS_S = 0.08
CONFIRM_RELEASE_S = 0.2
LED_REFRESH_S = 0.5
BEEPS = {
    # The press acknowledgement must survive room noise and the start of the
    # following prompt. The old 70 ms tone at ffmpeg's default level was not
    # audible in a real-box acoustic test.
    "press": (str(RUNTIME_DIR / "beep-press.wav"), "880", "0.40", "12"),
    "ready": (str(RUNTIME_DIR / "beep-ready.wav"), "1320", "0.24", "8"),
    "fail": (str(RUNTIME_DIR / "beep-fail.wav"), "220", "0.6", "0"),
}


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


_EVENT_LOCK = threading.Lock()


def _append_event(event_type, fields, *, durable):
    fields["type"] = event_type
    fields["ts"] = time.time()
    encoded = (json.dumps(fields, sort_keys=True) + "\n").encode("utf-8")
    os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with _EVENT_LOCK:
        descriptor = os.open(EVENTS_FILE, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            os.write(descriptor, encoded)
            if durable:
                os.fsync(descriptor)
        finally:
            os.close(descriptor)


def log_event(event_type, **fields):
    """Append best-effort operational events without exposing private errors."""
    try:
        _append_event(event_type, fields, durable=False)
    except Exception:
        log("event log unavailable")


def log_proof_event(event_type, **fields):
    """Persist a voice-proof transition or make its caller retry safely."""
    _append_event(event_type, fields, durable=True)


def quiet_hours(settings=None, now=None):
    settings = settings or caregiver_settings()
    quiet = settings["quiet_hours"]
    if not quiet["enabled"]:
        return False
    current = now or datetime.now(ZoneInfo(settings["timezone"]))
    minute = current.hour * 60 + current.minute
    start_hour, start_minute = (int(value) for value in quiet["start"].split(":"))
    end_hour, end_minute = (int(value) for value in quiet["end"].split(":"))
    start = start_hour * 60 + start_minute
    end = end_hour * 60 + end_minute
    if start == end:
        return True
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


_applied_volume_revision = None


def apply_master_volume(settings=None):
    global _applied_volume_revision
    settings = settings or caregiver_settings()
    if settings["revision"] == _applied_volume_revision:
        return True
    result = subprocess.run(
        [
            "amixer",
            "-q",
            "-c",
            SPEAKER_CARD,
            "sset",
            SPEAKER_CONTROL,
            f'{settings["master_volume_percent"]}%',
            "unmute",
        ],
        check=False,
    )
    if result.returncode == 0:
        _applied_volume_revision = settings["revision"]
        return True
    return False


def make_beeps():
    for path, frequency, duration, gain_db in BEEPS.values():
        # These files are generated assets, so rewrite them at startup. Keeping
        # an existing file would silently retain an older duration or gain after
        # a software update.
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={frequency}:duration={duration}",
                "-filter:a",
                f"volume={gain_db}dB",
                path,
            ],
            check=True,
        )


def beep(name):
    return subprocess.run(["aplay", "-q", "-D", SPK_DEV, BEEPS[name][0]])


def announce_runtime_ready():
    """Signal readiness once without making audio availability a boot gate."""
    try:
        result = beep("ready")
        if result.returncode != 0:
            raise subprocess.CalledProcessError(result.returncode, "aplay")
        log_event("runtime_ready_cue")
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"runtime ready cue unavailable: {exc}")
        log_event("runtime_ready_cue_unavailable", error=type(exc).__name__)


def acknowledge_guided_press(action, session_id=None):
    """Give immediate, content-free feedback for each actionable press."""
    beep("press")
    fields = {"action": action}
    if session_id:
        fields["session_id"] = session_id
    log_event("guided_press", **fields)


def queued():
    try:
        return sorted(name for name in os.listdir(QUEUE_DIR) if name.endswith(".wav"))
    except FileNotFoundError:
        return []


_recording = False
_guided_active = False
outbox_store = None
receipt_store = None
receipt_outbox = None
job_sender = None
peer_client = None
announcement_gate = AnnouncementGate(LISTENED_POLL_S, LISTENED_RETRY_S)
settings_reader = SettingsReader()


def caregiver_settings():
    return settings_reader.snapshot()


def current_peer_configuration():
    try:
        return PeerStore(PEER_FILE).load()
    except (PeerConfigError, OSError):
        return None


def current_recipient_context(*, claim=False):
    """Return the sole peer snapshot; there is deliberately no fallback."""
    configuration = current_peer_configuration()
    if configuration is None:
        return None
    return {
        "contact": {
            "jid": configuration["peer_device"],
            "label": configuration["peer_label"],
        },
        "via_card": False,
        "configuration": configuration,
    }


def recording_recipient_context():
    return current_recipient_context(claim=True)


def routing_mode():
    if current_peer_configuration() is None:
        return "unavailable"
    return "peer"


def wait_for_hold_intent(
    is_pressed,
    minimum_hold_s,
    poll_s,
    *,
    started_at=None,
    monotonic=time.monotonic,
    sleeper=time.sleep,
):
    """Classify the shared button before resolving or claiming a recipient."""
    if minimum_hold_s <= 0 or poll_s <= 0:
        raise ValueError("button timing values must be positive")
    started = monotonic() if started_at is None else started_at
    while monotonic() - started < minimum_hold_s:
        if not is_pressed():
            return "play"
        sleeper(poll_s)
    return "record" if is_pressed() else "play"


def acknowledge_and_classify_legacy_press(pressed_at=None):
    """Acknowledge the initial press, then classify it after the cue ends."""
    started = time.monotonic() if pressed_at is None else pressed_at
    beep("press")
    log_event("legacy_press")
    return wait_for_hold_intent(
        lambda: button.is_pressed,
        MIN_HOLD_S,
        POLL_S,
        started_at=started,
    )


def block_unavailable_recipient():
    log_event("peer_required", routing_mode=routing_mode())
    beep("fail")


def log_sent_proof(job):
    log_proof_event(
        "sent",
        flow=job.flow_kind,
        pair_id=job.pair_id,
        message_id=job.message_id,
        target=job.recipient,
        dur=job.duration,
    )


def send_guided_job(job):
    """Send only the exact pair-bound job through the durable P2P adapter."""
    result = job_sender.send(job)
    if result == "sent":
        log("SENT guided voice message")
        return True
    if result == "failed":
        log_event("outbox_failed", message_id=job.message_id, reason="peer_rejected")
        return True
    log_event("outbox_retry", message_id=job.message_id, flow=job.flow_kind)
    return False


def sender_loop():
    failures = 0
    while True:
        try:
            guided = outbox_store.jobs()
            if guided:
                if send_guided_job(guided[0]):
                    failures = 0
                    continue
                failures += 1
                time.sleep(min(60, 5 * failures))
                continue
            receipts = receipt_outbox.jobs()
            if receipts:
                result = send_receipt_job(receipt_outbox, receipts[0], peer_client)
                if result in {"sent", "failed"}:
                    failures = 0
                    continue
                failures += 1
                time.sleep(min(60, 5 * failures))
                continue
            failures = 0
            time.sleep(0.5)
        except Exception as exc:
            # Keep the network owner alive after local I/O failures without
            # logging identifiers, paths, credentials, or raw transport output.
            failures += 1
            log_event("sender_loop_retry", error=type(exc).__name__)
            time.sleep(min(60, 5 * failures))


_led_last = 0.0


def refresh_led(force=False, settings=None):
    global _led_last
    now = time.monotonic()
    if not force and now - _led_last < LED_REFRESH_S:
        return
    _led_last = now
    settings = settings or caregiver_settings()
    lamp_enabled = settings["arrival_signal"] in {"ring_and_lamp", "lamp_only"}
    (led.on if queued() and lamp_enabled and not quiet_hours(settings) else led.off)()


def ring_windows():
    windows, elapsed = [], 0.0
    for is_note, duration in RING_PHRASE:
        if is_note:
            windows.append((elapsed, elapsed + min(0.8, duration / 2)))
        elapsed += duration
    return windows


RING_WINS = ring_windows()
def ring_lamp_on(elapsed, ringtone_id):
    if ringtone_id != "ding_dong":
        return (elapsed % 0.9) < 0.45
    return any(start <= elapsed < end for start, end in RING_WINS)


_known = None
_seen_ever = set()
_ring_last = 0.0


def mark_queue_known():
    """Suppress a delayed ring for arrivals that queued during a child session."""
    global _known
    snapshot = set(queued())
    _known = snapshot
    _seen_ever.update(snapshot)


def maybe_ring():
    global _known, _ring_last
    now = time.monotonic()
    if now - _ring_last < LED_REFRESH_S:
        return
    _ring_last = now
    snapshot = set(queued())
    if _known is None:
        _known = snapshot
        _seen_ever.update(snapshot)
        return
    fresh = (snapshot - _known) - _seen_ever
    _known = snapshot
    _seen_ever.update(snapshot)
    settings = caregiver_settings()
    if fresh and not quiet_hours(settings) and settings["arrival_signal"] != "silent":
        ring_alert(settings=settings)


def maybe_manual_ring():
    if not os.path.exists(RING_REQUEST_FILE):
        return
    # Keep the marker in place so a crash cannot lose the request and repeated
    # dashboard taps stay idempotent until playback finishes.
    if not ring_alert(source="dashboard"):
        return
    try:
        os.remove(RING_REQUEST_FILE)
    except FileNotFoundError:
        pass
    except OSError as exc:
        log(f"manual ring request error: {exc}")


def ring_alert(source="new_message", settings=None):
    settings = settings or caregiver_settings()
    path = os.fspath(ringtone_path(settings))
    manual = source == "dashboard"
    signal = "ring_and_lamp" if manual else settings["arrival_signal"]
    play_ring = signal in {"ring_and_lamp", "ring_only"}
    flash_lamp = signal in {"ring_and_lamp", "lamp_only"}
    if play_ring and not os.path.exists(path):
        log(f"ring skipped ({source}): ringtone unavailable")
        return False
    log(f"ringing: {source}")
    log_event("ring", source=source)
    process = subprocess.Popen(["aplay", "-q", "-D", SPK_DEV, path]) if play_ring else None
    started = time.monotonic()
    try:
        while (process is not None and process.poll() is None) or (
            process is None and time.monotonic() - started < 9
        ):
            elapsed = time.monotonic() - started
            (led.on if flash_lamp and ring_lamp_on(elapsed, settings["ringtone_id"]) else led.off)()
            if button.is_pressed:
                if process is not None:
                    process.terminate()
                log("ring cut by press")
                break
            time.sleep(0.02)
    finally:
        if process is not None and process.poll() is None:
            process.wait()
        refresh_led(force=True)
    return process is None or process.returncode == 0


def load_event_metadata(fname):
    """Legacy event-derived routing is intentionally disabled."""
    return None


def queue_metadata(wav_path):
    meta_path = str(wav_path) + ".json"
    try:
        with open(meta_path, encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        return load_event_metadata(os.path.basename(wav_path))


def recover_inflight():
    for _filename in recover_inflight_files(QUEUE_DIR):
        log_event("guided_inbound_recovered")


def claim_oldest():
    names = queued()
    if not names:
        return None
    source = Path(QUEUE_DIR) / names[0]
    metadata = queue_metadata(source)
    claimed = claim_inbox_file(QUEUE_DIR, source.name)
    return {"path": claimed, "meta": metadata}


def finish_claim(claim):
    archive_played_file(
        QUEUE_DIR,
        claim["path"],
        metadata=claim.get("meta"),
        played_at=claim.get("played_at"),
    )


def release_claim(claim):
    release_inbox_file(QUEUE_DIR, claim["path"])


def react_played(meta):
    if not meta or meta.get("protocol") != "p2p-v1":
        return
    # Playback receipt storage failures must propagate before archive; only a
    # genuinely absent or different pair is safe to skip.
    configuration = PeerStore(PEER_FILE).load()
    if configuration is None:
        return
    if (
        meta.get("pair_id") != configuration["pair_id"]
        or meta.get("origin_device") != configuration["peer_device"]
        or meta.get("recipient_device") != configuration["local_device"]
    ):
        return
    receipt = {
        "version": 1,
        "pair_id": meta["pair_id"],
        "origin_device": configuration["local_device"],
        "recipient_device": meta["origin_device"],
        "message_id": meta.get("message_id"),
        "played_at": time.time(),
    }
    try:
        receipt_outbox.enqueue(receipt)
    except (OSError, ValueError) as exc:
        log_event("played_receipt_enqueue_failed", error=type(exc).__name__)
        raise


def wait_for_stable_open():
    since = None
    while True:
        time.sleep(0.05)
        if not _guided_active:
            refresh_led()
        if not button.is_pressed:
            since = since or time.monotonic()
            if time.monotonic() - since >= SETTLE_OPEN_S:
                return
        else:
            since = None


def wait_for_confirmed_press(timeout=None):
    deadline = None if timeout is None else time.monotonic() + timeout
    closed_since = None
    while deadline is None or time.monotonic() < deadline:
        now = time.monotonic()
        if button.is_pressed:
            closed_since = closed_since or now
            if now - closed_since >= CONFIRM_PRESS_S:
                return True
        else:
            closed_since = None
        time.sleep(POLL_S)
    return False


def play_audio_ordinary(path):
    """Play all audio and discard every press made during it."""
    subprocess.run(
        ["aplay", "-q", "-D", SPK_DEV, str(path)],
        check=True,
        timeout=600,
    )
    discard_held_playback_press(lambda: button.is_pressed, wait_for_stable_open)


def play_pending_listened(limit=4):
    """Play durable acknowledgements while the button service owns audio."""
    played = 0
    for _ in range(max(0, limit)):
        notice = receipt_store.claim_next()
        if notice is None:
            break
        clip = notice.clip or LISTENED_FALLBACK_WAV
        if not os.path.isabs(clip) or not os.path.exists(clip):
            receipt_store.release(notice)
            announcement_gate.blocked()
            log_event(
                "listen_announcement_blocked",
                listener=notice.listener_name,
                reason="missing_clip",
            )
            log(f"listen announcement blocked: missing {clip}")
            break
        try:
            play_audio_ordinary(clip)
            receipt_store.complete(notice)
            played += 1
            log_event("listen_announced", listener=notice.listener_name)
            log(f"announced listened receipt: {notice.listener_name}")
        except Exception as exc:
            receipt_store.release(notice)
            announcement_gate.blocked()
            log_event(
                "listen_announcement_blocked",
                listener=notice.listener_name,
                reason=type(exc).__name__,
            )
            log(f"listen announcement error: {exc}")
            break
    return played


def play_send_success_cue():
    """Keep one audio owner, but yield to a new press without consuming it."""
    process = subprocess.Popen(["aplay", "-q", "-D", SPK_DEV, SEND_SUCCESS_WAV])
    deadline = time.monotonic() + 5
    try:
        while (code := process.poll()) is None:
            if button.is_pressed:
                return
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("aplay", 5)
            time.sleep(POLL_S)
        if code:
            raise subprocess.CalledProcessError(code, "aplay")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=0.2)


def maybe_play_send_success():
    """The main audio owner plays accepted-send cues only while idle."""
    if _recording or _guided_active or button.is_pressed:
        return False
    try:
        accepted_at = send_success_notices.get_nowait()
    except queue.Empty:
        return False
    # A late cue could be mistaken for confirmation of a newer recording.
    if time.monotonic() - accepted_at > 30:
        return False
    try:
        play_send_success_cue()
    except (OSError, subprocess.SubprocessError):
        # Audio failure must never turn an accepted message into a retry.
        log_event("send_cue_unavailable")
        return False
    return True


def maybe_play_pending_listened():
    """Announce new played receipts promptly whenever the speaker is idle."""
    busy = _recording or _guided_active or button.is_pressed
    if not announcement_gate.ready(busy=busy):
        return 0
    if receipt_store.pending_count() == 0:
        return 0
    announcement_gate.succeeded()
    return play_pending_listened()


def wait_for_approval(timeout, session_id=None):
    if not wait_for_confirmed_press(timeout):
        return False
    acknowledge_guided_press("approve", session_id)
    wait_for_stable_open()
    return True


def play_audio_for_approval(path, session_id=None, *, action="approve_warning"):
    """Consume only a fresh deliberate press in review or deletion warning."""
    discard_held_playback_press(lambda: button.is_pressed, wait_for_stable_open)
    process = subprocess.Popen(["aplay", "-q", "-D", SPK_DEV, str(path)])
    approved = False
    try:
        closed_since = None
        while process.poll() is None:
            now = time.monotonic()
            if button.is_pressed:
                closed_since = closed_since or now
                if now - closed_since >= CONFIRM_PRESS_S:
                    approved = True
                    process.terminate()
                    break
            else:
                closed_since = None
            time.sleep(POLL_S)
    finally:
        if process.poll() is None:
            process.wait()
    if approved:
        acknowledge_guided_press(action, session_id)
    wait_for_stable_open()
    return approved


def play_warning_for_approval(path, session_id=None):
    return play_audio_for_approval(path, session_id)


def cleanup_temp_recordings():
    os.makedirs(TEMP_DIR, exist_ok=True)
    for path in Path(TEMP_DIR).iterdir():
        if path.is_file() and path.suffix in {".raw", ".wav", ".ogg", ".part"}:
            path.unlink()


def capture_guided_recording(recipient, session_id=None, max_seconds=60):
    global _recording
    _recording = True
    led.on()
    capture_id = uuid.uuid4().hex
    raw_path = Path(TEMP_DIR) / f"{capture_id}.raw"
    wav_path = Path(TEMP_DIR) / f"{capture_id}.wav"
    vad = EnergyVAD(silence_seconds=GUIDED_SILENCE_SECONDS)
    process = subprocess.Popen(
        [
            "arecord",
            "-q",
            "-D",
            MIC_DEV,
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-r",
            "16000",
            "-c",
            "1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    started = time.monotonic()
    vad.start(started)
    closed_since = None
    stopped_by_press = False
    try:
        with open(raw_path, "wb") as raw:
            while True:
                now = time.monotonic()
                readable, _, _ = select.select([process.stdout], [], [], 0.02)
                if readable:
                    chunk = os.read(process.stdout.fileno(), 4096)
                    if chunk:
                        raw.write(chunk)
                        vad.feed(chunk, now=now)
                if button.is_pressed:
                    closed_since = closed_since or now
                    if now - closed_since >= CONFIRM_PRESS_S:
                        stopped_by_press = True
                        break
                else:
                    closed_since = None
                if vad.silence_expired(now):
                    break
                if now - started >= max_seconds:
                    break
                if process.poll() is not None:
                    raise RuntimeError("arecord exited unexpectedly")
            process.send_signal(signal.SIGINT)
            try:
                remainder, _ = process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                remainder, _ = process.communicate(timeout=3)
            if remainder:
                raw.write(remainder)
                vad.feed(remainder, now=time.monotonic())
            raw.flush()
            os.fsync(raw.fileno())
    except Exception:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=3)
        for path in (raw_path, wav_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        raise
    finally:
        led.off()
        _recording = False
        if stopped_by_press:
            acknowledge_guided_press("stop_recording", session_id)
            wait_for_stable_open()

    bounds = vad.trim_bounds()
    if bounds is None:
        raw_path.unlink(missing_ok=True)
        return RecordingResult(None, time.monotonic() - started, False)
    duration = raw_pcm_to_trimmed_wav(str(raw_path), str(wav_path), bounds)
    raw_path.unlink(missing_ok=True)
    return RecordingResult(str(wav_path), duration, True)


class PiGuidedIO:
    def __init__(self, recipient, session_id, max_seconds):
        self.recipient = recipient
        self.session_id = session_id
        self.max_seconds = max_seconds

    def play_ordinary(self, path):
        play_audio_ordinary(path)

    def play_review_for_approval(self, path):
        return play_audio_for_approval(path, self.session_id, action="approve_review")

    def record(self):
        return capture_guided_recording(
            self.recipient, self.session_id, self.max_seconds
        )

    def wait_for_approval(self, timeout):
        return wait_for_approval(timeout, self.session_id)

    def play_warning_for_approval(self, path):
        return play_warning_for_approval(path, self.session_id)

    def delete(self, path):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def play_next_legacy():
    play_pending_listened()
    names = queued()
    if not names:
        return
    path = Path(QUEUE_DIR) / names[0]
    meta = queue_metadata(path)
    log(f"playing {names[0]} ({len(names)} waiting)")
    try:
        subprocess.run(["aplay", "-q", "-D", SPK_DEV, str(path)], check=True, timeout=600)
        played_at = time.time()
        react_played(meta)
        archive_played_file(
            QUEUE_DIR, path, metadata=meta, played_at=played_at
        )
        try:
            wait_s = time.time() - int(names[0].split("-", 1)[0]) / 1000
        except ValueError:
            wait_s = None
        log_event("played", wait_s=wait_s)
    except Exception as exc:
        log(f"play error: {exc}")
        beep("fail")
    wait_for_stable_open()
    refresh_led(force=True)


def record_and_send_legacy(settings=None, pressed_at=None):
    global _recording
    settings = settings or caregiver_settings()
    max_seconds = settings["max_recording_seconds"]
    intent = acknowledge_and_classify_legacy_press(pressed_at)
    if intent == "play":
        wait_for_stable_open()
        play_next_legacy()
        return
    context = recording_recipient_context()
    if context is None:
        block_unavailable_recipient()
        return
    recipient = context["contact"]["jid"]
    configuration = context["configuration"]
    _recording = True
    led.on()
    part = os.path.join(TEMP_DIR, f"hold-{uuid.uuid4().hex}.part")
    final_path = None
    recorder = subprocess.Popen(
        [
            "arecord",
            "-q",
            "-D",
            MIC_DEV,
            "-t",
            "wav",
            "-f",
            "S16_LE",
            "-r",
            "48000",
            "-c",
            "1",
            "-d",
            str(max_seconds + 2),
            part,
        ]
    )
    started = time.monotonic()
    open_since = None
    try:
        while True:
            time.sleep(POLL_S)
            now = time.monotonic()
            if not button.is_pressed:
                open_since = open_since or now
                if now - open_since >= CONFIRM_RELEASE_S:
                    break
            else:
                open_since = None
            if now - started >= max_seconds:
                break
        held = min(time.monotonic() - started, max_seconds)
        recorder.send_signal(signal.SIGINT)
        recorder.wait()
        final_path = part[:-5] + f"-{held:.1f}.wav"
        os.replace(part, final_path)
        outbox_store.approve(
            final_path,
            recipient,
            "standalone",
            held,
            configuration=configuration,
        )
        Path(final_path).unlink()
        final_path = None
    finally:
        led.off()
        _recording = False
        Path(part).unlink(missing_ok=True)
        if final_path is not None:
            Path(final_path).unlink(missing_ok=True)


def run_guided_once(settings=None):
    global _guided_active
    settings = settings or caregiver_settings()
    session_id = uuid.uuid4().hex
    context = recording_recipient_context()
    claim = claim_oldest()
    flow_kind = "reply" if claim else "standalone"
    metadata = claim["meta"] if claim else None
    configuration = context["configuration"] if context else None
    routable = bool(
        configuration
        and metadata
        and metadata.get("protocol") == "p2p-v1"
        and metadata.get("pair_id") == configuration["pair_id"]
        and metadata.get("origin_device") == configuration["peer_device"]
        and metadata.get("recipient_device") == configuration["local_device"]
    )
    if claim and not routable:
        try:
            play_audio_ordinary(claim["path"])
            claim["played_at"] = time.time()
            finish_claim(claim)
            log_event("guided_unroutable_inbound")
        except Exception:
            release_claim(claim)
            raise
        return
    if not claim and configuration is None:
        block_unavailable_recipient()
        return

    recipient = configuration["peer_device"]
    reply_to = metadata["message_id"] if claim else None
    led.off()
    io = PiGuidedIO(recipient, session_id, settings["max_recording_seconds"])

    def session_event(kind, **data):
        if kind == "guided_session_started" and claim:
            data["source_file"] = claim["path"].name
            data["source_pair_id"] = metadata.get("pair_id")
            data["source_origin_device"] = metadata.get("origin_device")
            data["source_message_id"] = metadata.get("message_id")
            data["source_received_at"] = metadata.get(
                "received_at", metadata.get("created_at")
            )
        if kind in {"guided_session_started", "guided_inbound_played", "guided_approved"}:
            log_proof_event(kind, **data)
        else:
            log_event(kind, **data)
        if kind == "guided_inbound_played":
            claim["played_at"] = time.time()
            react_played(metadata)

    session = GuidedSession(
        io, outbox_store, session_event, peer_configuration=configuration
    )
    _guided_active = True
    outcome = None
    try:
        play_pending_listened()
        outcome = session.run(
            recipient=recipient,
            flow_kind=flow_kind,
            countdown_path=str(PROMPTS["reply" if claim else "standalone"]),
            send_prompt_path=str(PROMPTS["send"]),
            delete_warning_path=str(PROMPTS["delete_warning"]),
            not_sent_path=str(PROMPTS["not_sent"]),
            incoming_path=str(claim["path"]) if claim else None,
            reply_to=reply_to,
            session_id=session_id,
            auto_record_after_incoming=settings["after_listening"] == "invite_reply",
        )
        if claim:
            finish_claim(claim)
    except Exception:
        cleanup_temp_recordings()
        if claim:
            release_claim(claim)
        log_event(
            "guided_session_interrupted", flow=flow_kind, session_id=session_id
        )
        raise
    finally:
        _guided_active = False
        ring_waiting = should_ring_after_unsent_session(
            outcome, bool(queued()), quiet_hours(settings)
        )
        mark_queue_known()
        refresh_led(force=True)
        if ring_waiting:
            ring_alert(source="queued_after_unsent")


def validate_prompts():
    invalid = invalid_prompt_files(PROMPTS.values())
    if invalid:
        raise RuntimeError(
            "guided reply prompt assets missing/invalid: " + ", ".join(invalid)
        )


def main():
    global button, led, outbox_store, receipt_store, receipt_outbox, job_sender, peer_client
    make_beeps()
    os.makedirs(QUEUE_DIR, exist_ok=True)
    os.makedirs(OUTBOX_DIR, exist_ok=True)
    os.makedirs(TEMP_DIR, exist_ok=True)
    peer_store = PeerStore(PEER_FILE)
    peer_client = PeerClient(peer_store, port=int(os.environ.get("MSGBOX_PEER_PORT", "8765")))
    outbox_store = OutboxStore(OUTBOX_DIR, peer_store=peer_store)
    receipt_store = PeerReceiptStore(LISTENED_DIR)
    receipt_outbox = ReceiptOutbox(RECEIPT_OUTBOX_DIR)
    job_sender = PeerJobSender(
        outbox_store,
        peer_client,
        receipt_store,
        success_cue=lambda: send_success_notices.put(time.monotonic()),
        acceptance_event=log_sent_proof,
    )
    recover_inflight()
    for _ in range(receipt_store.recover_inflight()):
        log_event("listen_announcement_recovered")
    receipt_outbox.recover_startup()
    cleanup_temp_recordings()
    for partial in Path(OUTBOX_DIR).glob("*.part"):
        partial.unlink()
    for message_id in outbox_store.recover_startup():
        log_event("outbox_retry_recovered", message_id=message_id)

    if "--drain" in sys.argv:
        ok = True
        for job in outbox_store.jobs():
            ok = send_guided_job(job) and ok
        for job in receipt_outbox.jobs():
            ok = send_receipt_job(receipt_outbox, job, peer_client) != "retry" and ok
        return 0 if ok else 1

    try:
        validate_prompts()
    except RuntimeError as exc:
        log(str(exc))
        return 2

    threading.Thread(target=sender_loop, daemon=True).start()
    button = Button(BUTTON_PIN)
    led = LED(LED_PIN)
    apply_master_volume()
    if button.is_pressed:
        log("switch CLOSED at startup - waiting for it to open")
    wait_for_stable_open()
    refresh_led(force=True)
    startup_settings = caregiver_settings()
    log(
        f'armed: recording_mode={startup_settings["recording_mode"]} '
        f'after_listening={startup_settings["after_listening"]} '
        f"routing_mode={routing_mode()} "
        f"({len(queued())} queued, "
        f"{len(outbox_store.jobs()) + receipt_outbox.pending_count()} unsent)"
    )
    announce_runtime_ready()

    while True:
        wait_for_stable_open()
        while not button.is_pressed:
            time.sleep(POLL_S)
            apply_master_volume()
            maybe_play_send_success()
            if button.is_pressed:
                break
            maybe_play_pending_listened()
            refresh_led()
            maybe_manual_ring()
            maybe_ring()
        closed_at = time.monotonic()
        solid = True
        while time.monotonic() - closed_at < CONFIRM_PRESS_S:
            time.sleep(POLL_S)
            if not button.is_pressed:
                solid = False
                break
        if not solid:
            continue
        interaction_settings = caregiver_settings()
        try:
            if interaction_settings["recording_mode"] == "tap_review":
                # The session starts from this press only after its release; it can
                # never be carried into incoming audio, countdown, or recording.
                acknowledge_guided_press("start_session")
                wait_for_stable_open()
                run_guided_once(interaction_settings)
            else:
                record_and_send_legacy(interaction_settings, pressed_at=closed_at)
        except Exception as exc:
            log(f"button flow error: {exc}")
            log_event(
                "button_flow_error",
                recording_mode=interaction_settings["recording_mode"],
                error=type(exc).__name__,
            )
            if not _guided_active:
                beep("fail")
        finally:
            refresh_led(force=True)


if __name__ == "__main__":
    raise SystemExit(main())
