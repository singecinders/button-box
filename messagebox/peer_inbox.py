"""Durable, idempotent ingestion of peer voice messages into the WAV queue."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from contextlib import contextmanager
from pathlib import Path

from messagebox.peer_config import validate as validate_configuration
from messagebox.peer_protocol import (
    MAX_AUDIO_BYTES,
    MAX_DURATION_SECONDS,
    acceptance,
    validate_envelope,
    validate_message_metadata,
)
from messagebox.played_history import played_history_lock
from messagebox.runtime_paths import QUEUE_DIR


MAX_WAV_BYTES = int(MAX_DURATION_SECONDS * 48000 * 2) + 4096
MAX_QUEUE_BYTES = int(os.environ.get("MSGBOX_PEER_MAX_QUEUE_BYTES", str(512 * 1024 * 1024)))
EQ_FILTER = os.environ.get(
    "MSGBOX_EQ_FILTER", "highpass=f=150,treble=g=6:f=3000,loudnorm=I=-16:TP=-1.5"
)
_SAFE_ERRORS = {
    "invalid_media",
    "invalid_duration",
    "duration_mismatch",
    "message_conflict",
    "queue_limit",
}


class InboxRejected(ValueError):
    def __init__(self, code="invalid_media"):
        self.code = code if code in _SAFE_ERRORS else "invalid_media"
        super().__init__(self.code)


class InboxUnavailable(RuntimeError):
    """A transient local failure; the sender may retry the same message."""


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_file(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise InboxUnavailable("media is not a regular file")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=True, allow_nan=False, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        temporary = None
        _fsync_directory(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_json(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as source:
            metadata = os.fstat(source.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 65536:
                raise ValueError("unsafe JSON")
            payload = json.loads(source.read(65537).decode("utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise InboxUnavailable("durable state unavailable") from exc
    if not isinstance(payload, dict):
        raise InboxUnavailable("durable state unavailable")
    return payload


def _key(metadata):
    return hashlib.sha256(
        "\0".join(
            (metadata["pair_id"], metadata["origin_device"], metadata["message_id"])
        ).encode("ascii")
    ).hexdigest()


def _metadata_digest(metadata):
    encoded = json.dumps(
        metadata, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _regular_file(path):
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1


def peer_inbox_state(queue_dir):
    """Keep the fixed state layout derivable for the played-history boundary."""
    return Path(queue_dir).parent / "state" / "peer-inbox"


class PeerInbox:
    def __init__(
        self,
        queue_dir=QUEUE_DIR,
        state_dir=None,
        *,
        run=subprocess.run,
        clock=time.time,
        max_queue_bytes=MAX_QUEUE_BYTES,
        event_sink=None,
    ):
        self.queue = Path(queue_dir)
        self.state = peer_inbox_state(self.queue) if state_dir is None else Path(state_dir)
        self.records = self.state / "records"
        self.locks = self.state / "locks"
        self.admission_lock = self.state / "queue-admission.lock"
        self.incoming = self.queue / ".incoming"
        self.run = run
        self.clock = clock
        self.max_queue_bytes = max_queue_bytes
        self.event_sink = event_sink
        self._sequence = 0
        self._sequence_lock = threading.Lock()
        for directory in (self.queue, self.records, self.locks, self.incoming):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextmanager
    def _locked(self, key):
        path = self.locks / f"{key}.lock"
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "r+b") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise InboxUnavailable("lock unavailable")
            os.fchmod(lock.fileno(), 0o600)
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def _admission(self):
        """Serialize capacity accounting and publication across message IDs."""
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.admission_lock, flags, 0o600)
        with os.fdopen(descriptor, "r+b") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise InboxUnavailable("queue admission unavailable")
            os.fchmod(lock.fileno(), 0o600)
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _queue_name(self, key):
        with self._sequence_lock:
            self._sequence = max(int(self.clock() * 1000), self._sequence + 1)
            return f"{self._sequence}-{key[:20]}.wav"

    def _record_path(self, key):
        return self.records / f"{key}.json"

    def _check_record(self, record, metadata, key):
        expected = {
            "pair_id": metadata["pair_id"],
            "origin_device": metadata["origin_device"],
            "recipient_device": metadata["recipient_device"],
            "message_id": metadata["message_id"],
            "metadata_sha256": _metadata_digest(metadata),
        }
        if any(record.get(field) != value for field, value in expected.items()):
            raise InboxRejected("message_conflict")
        if record.get("version") != 1 or record.get("state") not in {
            "receiving",
            "committed",
            "published",
            "rejected",
        }:
            raise InboxUnavailable("durable state unavailable")
        queue_file = record.get("queue_file")
        if (
            not isinstance(queue_file, str)
            or not re.fullmatch(r"[0-9]+-[0-9a-f]{20}\.wav", queue_file)
            or not queue_file.endswith(key[:20] + ".wav")
        ):
            raise InboxUnavailable("durable state unavailable")
        return record

    def _new_record(self, metadata, key):
        now = self.clock()
        return {
            "version": 1,
            "state": "receiving",
            "pair_id": metadata["pair_id"],
            "origin_device": metadata["origin_device"],
            "recipient_device": metadata["recipient_device"],
            "message_id": metadata["message_id"],
            "metadata_sha256": _metadata_digest(metadata),
            "queue_file": self._queue_name(key),
            "created_at": now,
            "updated_at": now,
        }

    def _save_record(self, record, state):
        record = dict(record)
        record["state"] = state
        record["updated_at"] = self.clock()
        if state == "committed":
            record["committed_at"] = self.clock()
        if state == "published":
            record["published_at"] = self.clock()
        _write_json(self._record_path(_key(record)), record)
        return record

    def _run_command(self, arguments, *, timeout):
        try:
            return self.run(
                arguments,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise InboxUnavailable("media processing timed out") from exc
        except OSError as exc:
            raise InboxUnavailable("media processor unavailable") from exc

    def _source_duration(self, path, declared):
        result = self._run_command(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_name,codec_type,sample_rate,channels,duration:format=duration,format_name",
                "-f",
                "ogg",
                "-protocol_whitelist",
                "file",
                "-of",
                "json",
                os.fspath(path),
            ],
            timeout=30,
        )
        if result.returncode != 0:
            raise InboxRejected("invalid_media")
        try:
            details = json.loads(result.stdout)
            streams = details["streams"]
            stream = streams[0]
            if details["format"].get("format_name") != "ogg":
                raise ValueError("invalid container")
            if len(streams) != 1 or stream["codec_type"] != "audio":
                raise ValueError("invalid stream")
            if (
                stream["codec_name"] != "opus"
                or int(stream["sample_rate"]) != 48000
                or int(stream["channels"]) != 1
            ):
                raise ValueError("invalid stream")
            candidates = (stream.get("duration"), details["format"]["duration"])
            duration = next(float(value) for value in candidates if value is not None)
        except (KeyError, IndexError, TypeError, ValueError, StopIteration) as exc:
            raise InboxRejected("invalid_media") from exc
        if not math.isfinite(duration) or not 0 < duration <= MAX_DURATION_SECONDS:
            raise InboxRejected("invalid_duration")
        if abs(duration - declared) > max(2.0, declared * 0.1):
            raise InboxRejected("duration_mismatch")
        return duration

    def _convert(self, source, destination, declared):
        expected_duration = self._source_duration(source, declared)
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part")
        try:
            eq = ["-af", EQ_FILTER] if EQ_FILTER else []
            result = self._run_command(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-y",
                    "-loglevel",
                    "error",
                    "-f",
                    "ogg",
                    "-protocol_whitelist",
                    "file",
                    "-i",
                    os.fspath(source),
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-t",
                    str(MAX_DURATION_SECONDS),
                    "-fs",
                    str(MAX_WAV_BYTES),
                    *eq,
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "-f",
                    "wav",
                    os.fspath(temporary),
                ],
                timeout=120,
            )
            if result.returncode != 0:
                # A successful probe does not prove a decode failure is permanent:
                # destination I/O and resource failures must remain retryable.
                raise InboxUnavailable("media conversion failed")
            os.chmod(temporary, 0o600)
            if temporary.stat().st_size > MAX_WAV_BYTES:
                raise InboxRejected("invalid_duration")
            with wave.open(os.fspath(temporary), "rb") as wav:
                if (
                    wav.getnchannels() != 1
                    or wav.getsampwidth() != 2
                    or wav.getframerate() != 48000
                ):
                    raise InboxRejected("invalid_media")
                duration = wav.getnframes() / wav.getframerate()
            if not 0 < duration <= MAX_DURATION_SECONDS:
                raise InboxRejected("invalid_duration")
            if abs(duration - expected_duration) > max(1.0, expected_duration * 0.05):
                raise InboxRejected("duration_mismatch")
            _fsync_file(temporary)
            os.replace(temporary, destination)
            _fsync_directory(destination.parent)
        finally:
            temporary.unlink(missing_ok=True)

    def _queue_usage(self):
        usage = 0
        for name in (".", ".inflight", ".hold", ".trash", ".incoming"):
            directory = self.queue / name
            paths = directory.glob("*" if name == ".incoming" else "*.wav")
            try:
                for path in paths:
                    try:
                        metadata = path.lstat()
                    except FileNotFoundError:
                        continue
                    if stat.S_ISDIR(metadata.st_mode):
                        continue
                    if not stat.S_ISREG(metadata.st_mode):
                        raise InboxUnavailable("queue state unavailable")
                    usage += metadata.st_size
            except OSError as exc:
                raise InboxUnavailable("queue state unavailable") from exc
        return usage

    def _sidecar(self, metadata):
        return {
            "version": 2,
            "protocol": "p2p-v1",
            "pair_id": metadata["pair_id"],
            "origin_device": metadata["origin_device"],
            "recipient_device": metadata["recipient_device"],
            "message_id": metadata["message_id"],
            "reply_to": metadata["reply_to"],
            "created_at": metadata["created_at"],
            "received_at": self.clock(),
            "media_type": "ogg-opus",
        }

    def _expected_sidecar(self, path, metadata):
        actual = _read_json(path)
        expected = self._sidecar(metadata)
        if "received_at" in actual:
            received_at = actual["received_at"]
            if (
                type(received_at) not in (int, float)
                or not math.isfinite(received_at)
                or received_at < 0
            ):
                raise InboxUnavailable("queue state unavailable")
            # received_at is fixed at ingestion, not recomputed on a duplicate retry.
            expected["received_at"] = received_at
        else:
            expected.pop("received_at", None)
        # Playback adds consumer-owned fields such as played_at and duration_s.
        if any(actual.get(field) != value for field, value in expected.items()):
            raise InboxUnavailable("queue state unavailable")

    def _find_published(self, filename, metadata):
        for directory in (self.queue, *(self.queue / name for name in (".inflight", ".hold", ".trash", ".played"))):
            wav = directory / filename
            if _regular_file(wav):
                self._expected_sidecar(Path(str(wav) + ".json"), metadata)
                return wav
        return None

    def _publish(self, record, metadata):
        filename = record["queue_file"]
        existing = self._find_published(filename, metadata)
        if existing is not None:
            _fsync_file(existing)
            _fsync_directory(existing.parent)
            return existing
        staged = self.incoming / filename
        staged_meta = Path(str(staged) + ".json")
        final = self.queue / filename
        final_meta = Path(str(final) + ".json")
        if not _regular_file(staged) or not _regular_file(staged_meta):
            raise InboxUnavailable("interrupted message requires media retry")
        self._expected_sidecar(staged_meta, metadata)
        if final_meta.exists() or final_meta.is_symlink():
            self._expected_sidecar(final_meta, metadata)
        else:
            os.replace(staged_meta, final_meta)
            _fsync_directory(self.queue)
        os.replace(staged, final)
        _fsync_file(final)
        _fsync_directory(self.queue)
        return final

    def _after_commit(self, record):
        """Test hook for the crash window between durable commit and publish."""

    def _after_publication(self, record):
        """Test hook for the crash window before the published tombstone."""

    def _accepted(self, record, metadata):
        if self.event_sink is not None and not record.get("received_event_recorded"):
            self.event_sink(
                {
                    "type": "received",
                    "protocol": "p2p-v1",
                    "pair_id": metadata["pair_id"],
                    "origin_device": metadata["origin_device"],
                    "recipient_device": metadata["recipient_device"],
                    "message_id": metadata["message_id"],
                    "file": record["queue_file"],
                    "dur": metadata["duration"],
                    "ts": self.clock(),
                }
            )
            record = dict(record)
            record["received_event_recorded"] = True
            _write_json(self._record_path(_key(record)), record)
        return acceptance(metadata)

    def _finish_publication(self, record, metadata):
        if record["state"] == "published":
            return self._accepted(record, metadata)
        # Consumers use the same lock for claim/archive/replay. Do not let a
        # message become playable between publication and its durable tombstone.
        with played_history_lock(self.queue):
            self._publish(record, metadata)
            self._after_publication(record)
            record = self._save_record(record, "published")
            return self._accepted(record, metadata)

    def accept(self, metadata, audio, configuration):
        metadata = validate_message_metadata(metadata)
        configuration = validate_configuration(configuration)
        validate_envelope(metadata, configuration)
        if (
            not isinstance(audio, bytes)
            or not 1 <= len(audio) <= MAX_AUDIO_BYTES
            or len(audio) != metadata["size"]
            or not hmac.compare_digest(hashlib.sha256(audio).hexdigest(), metadata["sha256"])
        ):
            raise InboxRejected("invalid_media")
        key = _key(metadata)
        with self._locked(key):
            path = self._record_path(key)
            try:
                record = self._check_record(_read_json(path), metadata, key)
            except InboxUnavailable:
                if path.exists() or path.is_symlink():
                    raise
                record = self._new_record(metadata, key)
                _write_json(path, record)
            if record["state"] == "published":
                return self._accepted(record, metadata)
            if record["state"] == "rejected":
                raise InboxRejected(record.get("error", "invalid_media"))

            with self._admission():
                if record["state"] == "committed":
                    return self._finish_publication(record, metadata)

                staged = self.incoming / record["queue_file"]
                source = None
                try:
                    estimated_wav = min(
                        MAX_WAV_BYTES,
                        int(math.ceil(metadata["duration"] * 48000 * 2)) + 4096,
                    )
                    if self._queue_usage() + estimated_wav > self.max_queue_bytes:
                        raise InboxUnavailable("queue_limit")
                    descriptor, name = tempfile.mkstemp(dir=self.incoming, prefix=".source-")
                    source = Path(name)
                    with os.fdopen(descriptor, "wb") as output:
                        output.write(audio)
                        output.flush()
                        os.fsync(output.fileno())
                    if self._queue_usage() > self.max_queue_bytes:
                        raise InboxUnavailable("queue_limit")
                    self._convert(source, staged, metadata["duration"])
                    source.unlink(missing_ok=True)
                    source = None
                    if self._queue_usage() > self.max_queue_bytes:
                        raise InboxUnavailable("queue_limit")
                    _write_json(Path(str(staged) + ".json"), self._sidecar(metadata))
                    record = self._save_record(record, "committed")
                    self._after_commit(record)
                    return self._finish_publication(record, metadata)
                except InboxUnavailable as exc:
                    if str(exc) == "queue_limit":
                        staged.unlink(missing_ok=True)
                        Path(str(staged) + ".json").unlink(missing_ok=True)
                    raise
                except InboxRejected as exc:
                    staged.unlink(missing_ok=True)
                    Path(str(staged) + ".json").unlink(missing_ok=True)
                    record = dict(record)
                    record["error"] = exc.code
                    self._save_record(record, "rejected")
                    raise
                finally:
                    if source is not None:
                        source.unlink(missing_ok=True)


def mark_played(queue_dir, sidecar, queue_file):
    """Finalize a crash-interrupted publication before history can prune it."""
    if sidecar.get("protocol") != "p2p-v1":
        return
    key = _key(sidecar)
    path = peer_inbox_state(queue_dir) / "records" / f"{key}.json"
    record = _read_json(path)
    expected = {
        "pair_id": sidecar.get("pair_id"),
        "origin_device": sidecar.get("origin_device"),
        "recipient_device": sidecar.get("recipient_device"),
        "message_id": sidecar.get("message_id"),
        "queue_file": queue_file,
    }
    if any(record.get(field) != value for field, value in expected.items()):
        raise InboxUnavailable("played message does not match its inbox record")
    if record.get("version") != 1 or record.get("state") not in {"committed", "published"}:
        raise InboxUnavailable("played message has an invalid inbox state")
    if record["state"] == "published":
        return
    record["state"] = "published"
    record["published_at"] = time.time()
    record["updated_at"] = record["published_at"]
    _write_json(path, record)
