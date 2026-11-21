"""Durable played-receipt correlation, announcements, and outbound jobs."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from messagebox.peer_config import validate as validate_configuration
from messagebox.peer_protocol import ProtocolError, validate_envelope, validate_receipt


_ID = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)
_DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_MAX_JSON_BYTES = 64 * 1024
_SENT_KEYS = {
    "version",
    "pair_id",
    "origin_device",
    "recipient_device",
    "message_id",
    "flow",
    "sent_at",
}
_NOTICE_KEYS = {
    "version",
    "notice_id",
    "pair_id",
    "origin_device",
    "message_id",
    "listener_name",
    "clip",
    "played_at",
    "received_at",
}
_JOB_KEYS = {"version", "receipt", "state", "attempts", "created_at"}
_JOB_STATES = ("pending", "sending", "failed", "sent")


class UnknownReceipt(ProtocolError):
    """A valid receipt that has no matching original in this pair generation."""

    def __init__(self):
        super().__init__("unknown_receipt")


class AnnouncementGate:
    """Throttle idle receipt checks and back off after an audio failure."""

    def __init__(self, poll_seconds: float = 0.2, retry_seconds: float = 30.0):
        self.poll_seconds = max(0.05, float(poll_seconds))
        self.retry_seconds = max(self.poll_seconds, float(retry_seconds))
        self.next_check = 0.0
        self.retry_after = 0.0

    def ready(self, *, busy: bool, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else float(now)
        if busy or now < self.next_check or now < self.retry_after:
            return False
        self.next_check = now + self.poll_seconds
        return True

    def blocked(self, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else float(now)
        self.retry_after = now + self.retry_seconds

    def succeeded(self) -> None:
        self.retry_after = 0.0


def _key(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _message_id(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ProtocolError("invalid_message_id")
    return value


def _timestamp(value, field: str):
    if value is None:
        value = time.time()
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{field} is invalid")
    return value


def _safe_text(raw, fallback: str, limit: int) -> str:
    if not isinstance(raw, str):
        return fallback
    value = " ".join(raw.split()).strip()
    return value[:limit] or fallback


def _clip(value) -> str:
    return os.path.expanduser(value) if isinstance(value, str) else ""


def _exists(path: Path) -> bool:
    return os.path.lexists(path)


def _fsync_dir(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_json(path: Path):
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "r", encoding="utf-8") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_JSON_BYTES:
            raise ValueError("stored receipt data is unsafe")
        return json.load(source)


def _temporary_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = None
    temporary = None
    try:
        descriptor, name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        temporary = Path(name)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            descriptor = None
            json.dump(
                payload,
                output,
                ensure_ascii=True,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        return temporary
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def _write_json_atomic(path: Path, payload: dict) -> None:
    temporary = _temporary_json(path, payload)
    try:
        os.replace(temporary, path)
        temporary = None
        _fsync_dir(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _create_json_once(path: Path, payload: dict) -> bool:
    temporary = _temporary_json(path, payload)
    try:
        try:
            os.link(temporary, path)
        except FileExistsError:
            return False
        _fsync_dir(path.parent)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def _replace(source: Path, target: Path) -> None:
    os.replace(source, target)
    _fsync_dir(source.parent)
    if target.parent != source.parent:
        _fsync_dir(target.parent)


@dataclass(frozen=True)
class PlayedNotice:
    notice_id: str
    path: Path
    message_id: str
    listener_name: str
    clip: str
    received_at: float


class PeerReceiptStore:
    """Pair-scoped sent-message index and at-least-once announcement queue."""

    def __init__(self, root):
        self.root = Path(root)
        self.sent = self.root / "sent"
        self.pending = self.root / "pending"
        self.inflight = self.root / "inflight"
        self.seen = self.root / "seen"
        for path in (self.sent, self.pending, self.inflight, self.seen):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _sent_name(self, configuration: dict, message_id: str) -> str:
        return (
            _key(
                "sent",
                configuration["pair_id"],
                configuration["local_device"],
                configuration["peer_device"],
                message_id,
            )
            + ".json"
        )

    def track_sent(
        self,
        configuration,
        message_id,
        *,
        flow=None,
        sent_at=None,
    ) -> bool:
        configuration = validate_configuration(configuration)
        message_id = _message_id(message_id)
        payload = {
            "version": 1,
            "pair_id": configuration["pair_id"],
            "origin_device": configuration["local_device"],
            "recipient_device": configuration["peer_device"],
            "message_id": message_id,
            "flow": _safe_text(flow, "", 32),
            "sent_at": _timestamp(sent_at, "sent_at"),
        }
        return _create_json_once(self.sent / self._sent_name(configuration, message_id), payload)

    def is_tracked(self, configuration, message_id) -> bool:
        """Return whether this exact pair/local message has a valid sent record."""
        configuration = validate_configuration(configuration)
        message_id = _message_id(message_id)
        return self._tracked({"message_id": message_id}, configuration) is not None

    def _tracked(self, receipt: dict, configuration: dict) -> dict | None:
        path = self.sent / self._sent_name(configuration, receipt["message_id"])
        try:
            payload = _read_json(path)
            if not isinstance(payload, dict) or set(payload) != _SENT_KEYS:
                raise ValueError("invalid sent receipt record")
            if type(payload["version"]) is not int or payload["version"] != 1:
                raise ValueError("invalid sent receipt record")
            expected = {
                "pair_id": configuration["pair_id"],
                "origin_device": configuration["local_device"],
                "recipient_device": configuration["peer_device"],
                "message_id": receipt["message_id"],
            }
            if any(payload[field] != value for field, value in expected.items()):
                raise ValueError("sent receipt correlation mismatch")
            if not isinstance(payload["flow"], str):
                raise ValueError("invalid sent receipt record")
            _timestamp(payload["sent_at"], "sent_at")
            return payload
        except FileNotFoundError:
            return None

    def ingest_played(
        self,
        receipt,
        configuration,
        *,
        fallback_clip,
        listener_clip=None,
        received_at=None,
    ) -> str:
        receipt = validate_receipt(receipt)
        configuration = validate_configuration(configuration)
        validate_envelope(receipt, configuration)
        if self._tracked(receipt, configuration) is None:
            raise UnknownReceipt()

        notice_id = _key(
            receipt["pair_id"], configuration["local_device"], receipt["message_id"]
        )
        name = f"{notice_id}.json"
        if any(_exists(directory / name) for directory in (self.pending, self.inflight, self.seen)):
            return "duplicate"

        selected_clip = listener_clip or fallback_clip
        payload = {
            "version": 1,
            "notice_id": notice_id,
            "pair_id": receipt["pair_id"],
            "origin_device": configuration["local_device"],
            "message_id": receipt["message_id"],
            "listener_name": configuration["peer_label"],
            "clip": _clip(selected_clip),
            "played_at": receipt["played_at"],
            "received_at": _timestamp(received_at, "received_at"),
        }
        if not _create_json_once(self.pending / name, payload):
            return "duplicate"
        return "created"

    def load(self, path: Path) -> PlayedNotice:
        path = Path(path)
        payload = _read_json(path)
        allowed_keys = _NOTICE_KEYS | {"announced_at"}
        if not isinstance(payload, dict) or not _NOTICE_KEYS <= set(payload) <= allowed_keys:
            raise ValueError("invalid played notice")
        if type(payload["version"]) is not int or payload["version"] != 1:
            raise ValueError("invalid played notice")
        if not isinstance(payload["notice_id"], str) or not _DIGEST.fullmatch(
            payload["notice_id"]
        ):
            raise ValueError("invalid played notice")
        if path.name != f"{payload['notice_id']}.json":
            raise ValueError("invalid played notice")
        for field in ("pair_id", "origin_device", "message_id"):
            if not isinstance(payload[field], str) or not _ID.fullmatch(payload[field]):
                raise ValueError("invalid played notice")
        if not isinstance(payload["listener_name"], str) or not isinstance(payload["clip"], str):
            raise ValueError("invalid played notice")
        _timestamp(payload["played_at"], "played_at")
        received_at = _timestamp(payload["received_at"], "received_at")
        if "announced_at" in payload:
            _timestamp(payload["announced_at"], "announced_at")
        return PlayedNotice(
            notice_id=payload["notice_id"],
            path=path,
            message_id=payload["message_id"],
            listener_name=payload["listener_name"],
            clip=payload["clip"],
            received_at=received_at,
        )

    def pending_count(self) -> int:
        return sum(1 for _ in self.pending.glob("*.json"))

    def claim_next(self) -> PlayedNotice | None:
        sources = sorted(
            self.pending.glob("*.json"), key=lambda path: (path.lstat().st_mtime_ns, path.name)
        )
        for source in sources:
            target = self.inflight / source.name
            try:
                _replace(source, target)
            except FileNotFoundError:
                continue
            return self.load(target)
        return None

    def complete(self, notice: PlayedNotice) -> None:
        target = self.seen / notice.path.name
        if not _exists(notice.path) and _exists(target):
            return
        payload = _read_json(notice.path)
        self.load(notice.path)
        payload["announced_at"] = _timestamp(None, "announced_at")
        _write_json_atomic(notice.path, payload)
        _replace(notice.path, target)

    def release(self, notice: PlayedNotice) -> None:
        target = self.pending / notice.path.name
        if _exists(notice.path):
            _replace(notice.path, target)

    def recover_inflight(self) -> int:
        recovered = 0
        for source in sorted(self.inflight.glob("*.json")):
            target = self.pending / source.name
            if _exists(target):
                source.unlink()
                _fsync_dir(self.inflight)
            else:
                _replace(source, target)
                recovered += 1
        return recovered


@dataclass(frozen=True)
class ReceiptJob:
    path: Path
    receipt: dict
    state: str
    attempts: int


class ReceiptOutbox:
    """Durable, idempotent outbound played-receipt jobs."""

    def __init__(self, root):
        self.root = Path(root)
        self.pending = self.root / "pending"
        self.sending = self.root / "sending"
        self.failed = self.root / "failed"
        self.sent = self.root / "sent"
        for path in (self.pending, self.sending, self.failed, self.sent):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _name(self, receipt: dict) -> str:
        return (
            _key(receipt["pair_id"], receipt["recipient_device"], receipt["message_id"])
            + ".json"
        )

    def _record(self, path: Path) -> tuple[dict, ReceiptJob]:
        payload = _read_json(path)
        if not isinstance(payload, dict) or set(payload) != _JOB_KEYS:
            raise ValueError("invalid receipt job")
        if type(payload["version"]) is not int or payload["version"] != 1:
            raise ValueError("invalid receipt job")
        if payload["state"] not in _JOB_STATES:
            raise ValueError("invalid receipt job")
        if type(payload["attempts"]) is not int or payload["attempts"] < 0:
            raise ValueError("invalid receipt job")
        _timestamp(payload["created_at"], "created_at")
        receipt = validate_receipt(payload["receipt"])
        if path.name != self._name(receipt):
            raise ValueError("receipt job filename mismatch")
        return payload, ReceiptJob(
            path=path,
            receipt=receipt,
            state=payload["state"],
            attempts=payload["attempts"],
        )

    def load(self, path: Path) -> ReceiptJob:
        return self._record(Path(path))[1]

    def enqueue(self, receipt) -> bool:
        receipt = validate_receipt(receipt)
        name = self._name(receipt)
        if any(
            _exists(directory / name)
            for directory in (self.pending, self.sending, self.failed, self.sent)
        ):
            return False
        payload = {
            "version": 1,
            "receipt": receipt,
            "state": "pending",
            "attempts": 0,
            "created_at": _timestamp(None, "created_at"),
        }
        return _create_json_once(self.pending / name, payload)

    def jobs(self) -> list[ReceiptJob]:
        rows = []
        for path in self.pending.glob("*.json"):
            payload, job = self._record(path)
            if job.state == "pending":
                rows.append((payload["created_at"], path.lstat().st_mtime_ns, path.name, job))
        rows.sort(key=lambda row: row[:3])
        return [row[3] for row in rows]

    def pending_count(self) -> int:
        return len(self.jobs())

    def _persist_transition(
        self,
        source: Path,
        target: Path,
        payload: dict,
        state: str,
        *,
        increment: bool = False,
    ) -> ReceiptJob:
        payload = dict(payload)
        payload["state"] = state
        if increment:
            payload["attempts"] += 1
        _write_json_atomic(source, payload)
        if source != target:
            _replace(source, target)
        return self.load(target)

    def set_sending(self, job: ReceiptJob) -> ReceiptJob:
        name = self._name(job.receipt)
        target = self.sending / name
        if _exists(target):
            current = self.load(target)
            if current.state == "sending":
                return current
            raise ValueError("receipt job has a conflicting state")
        source = self.pending / name
        payload, current = self._record(source)
        if current.state not in ("pending", "sending"):
            raise ValueError("receipt job cannot be sent from its current state")
        return self._persist_transition(source, target, payload, "sending", increment=True)

    def set_pending(self, job: ReceiptJob) -> ReceiptJob:
        name = self._name(job.receipt)
        target = self.pending / name
        if _exists(target):
            source = target
        else:
            source = self.sending / name
        payload, current = self._record(source)
        if current.state == "pending" and source == target:
            return current
        if current.state not in ("pending", "sending"):
            raise ValueError("receipt job cannot return to pending")
        return self._persist_transition(source, target, payload, "pending")

    def set_failed(self, job: ReceiptJob) -> ReceiptJob:
        name = self._name(job.receipt)
        target = self.failed / name
        if _exists(target):
            current = self.load(target)
            if current.state == "failed":
                return current
            raise ValueError("receipt job has a conflicting state")
        source = self.sending / name
        if not _exists(source):
            source = self.pending / name
        payload, current = self._record(source)
        if current.state not in ("pending", "sending"):
            raise ValueError("receipt job cannot fail from its current state")
        return self._persist_transition(source, target, payload, "failed")

    def complete(self, job: ReceiptJob) -> None:
        name = self._name(job.receipt)
        target = self.sent / name
        if _exists(target):
            if self.load(target).state == "sent":
                return
            raise ValueError("receipt job has a conflicting state")
        source = self.sending / name
        if not _exists(source):
            source = self.pending / name
        if not _exists(source):
            source = self.failed / name
        payload, _ = self._record(source)
        self._persist_transition(source, target, payload, "sent")

    def recover_startup(self) -> int:
        recovered = 0
        for source in sorted(self.sending.glob("*.json")):
            payload, _ = self._record(source)
            payload["state"] = "pending"
            target = self.pending / source.name
            if _exists(target):
                pending_payload, pending_job = self._record(target)
                if pending_job.state == "sending":
                    pending_payload["state"] = "pending"
                    _write_json_atomic(target, pending_payload)
                source.unlink()
                _fsync_dir(self.sending)
            else:
                _write_json_atomic(source, payload)
                _replace(source, target)
            recovered += 1
        for path in sorted(self.pending.glob("*.json")):
            payload, job = self._record(path)
            if job.state == "sending":
                payload["state"] = "pending"
                _write_json_atomic(path, payload)
                recovered += 1
        return recovered
