#!/usr/bin/env python3
"""Retire WhatsApp/NFC runtime state before starting fixed-peer services.

Companion revocation remains a separate operator step.  Migration deliberately
never invokes wacli or a WhatsApp logout operation.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


LEGACY_UNITS = (
    "messagebox-sync.service",
    "messagebox-poller.service",
    "messagebox-nfc.service",
    "messagebox-onboarding-nfc.service",
    "messagebox-whatsapp-pairing.service",
)
UNIT_FILES = tuple(f"/etc/systemd/system/{unit}" for unit in LEGACY_UNITS)
WANTS_FILES = tuple(
    f"/etc/systemd/system/{target}.wants/{unit}"
    for target in (
        "multi-user.target",
        "messagebox.target",
        "messagebox-onboarding-voice.target",
        "comitup.service",
    )
    for unit in LEGACY_UNITS
)
OUTBOX_PATH = "/var/lib/messagebox/outbox"
QUEUE_PATH = "/var/lib/messagebox/queue"
EVENTS_PATH = "/var/lib/messagebox/state/events.jsonl"
STAGED_EVENTS_PATH = EVENTS_PATH + ".p2p-filtered"
VOICE_REQUEST_PATH = "/var/lib/messagebox/state/onboarding-voice-request.json"
ONBOARDING_STATE_PATH = "/var/lib/messagebox-onboarding/state.json"
PEER_PATH = "/var/lib/messagebox/state/peer.json"
PEER_SETUP_PATH = "/var/lib/messagebox/state/peer-onboarding.json"
SIMPLE_QUARANTINE_PATHS = (
    "/var/lib/messagebox/wacli",
    "/var/lib/messagebox/whatsapp-pairing",
    "/var/lib/messagebox/state/contacts.json",
    "/var/lib/messagebox/state/recipient-onboarding.json",
    "/var/lib/messagebox/state/seen.json",
    "/var/lib/messagebox/state/listened-receipts",
    "/usr/local/bin/wacli",
)
SELECTIVE_QUARANTINE_PATHS = (
    OUTBOX_PATH,
    QUEUE_PATH,
    EVENTS_PATH,
    VOICE_REQUEST_PATH,
    ONBOARDING_STATE_PATH,
)
QUARANTINE_PATHS = SIMPLE_QUARANTINE_PATHS + SELECTIVE_QUARANTINE_PATHS
RUNTIME_FILES = tuple(
    f"/opt/messagebox/messagebox/{name}"
    for name in (
        "voicepoll.py",
        "listened_receipts.py",
        "contacts.py",
        "syncloop.sh",
        "nfc.py",
        "nfc_state.py",
        "onboarding/whatsapp.py",
        "onboarding/recipients.py",
        "onboarding/nfc.py",
    )
)
LEGACY_COMMAND_PATHS = ("/usr/local/bin/messagebox-contact",)
EVIDENCE_PATHS = (
    "/usr/local/bin/wacli",
    "/var/lib/messagebox/wacli",
    *UNIT_FILES,
    *WANTS_FILES,
    "/var/lib/messagebox/state/contacts.json",
    "/var/lib/messagebox/state/recipient-onboarding.json",
    *RUNTIME_FILES,
    *LEGACY_COMMAND_PATHS,
)
ENV_FILE = "/etc/messagebox/env"
QUARANTINE_ROOT = "/var/lib/messagebox-legacy"
QUEUE_DIRECTORIES = (".inflight", ".hold", ".trash", ".played", ".incoming")
_KNOWN_ENABLED_STATES = {
    "alias",
    "disabled",
    "enabled",
    "enabled-runtime",
    "generated",
    "indirect",
    "masked",
    "masked-runtime",
    "static",
    "transient",
}
_ID = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)
_AUDIO_DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_WACLI_ASSIGNMENT = re.compile(
    rb"^[ \t]*(?:export[ \t]+)?MSGBOX_WACLI_[A-Za-z0-9_]*[ \t]*="
)
_JOB_KEYS = {
    "version",
    "message_id",
    "pair_id",
    "origin_device",
    "recipient",
    "reply_to",
    "flow_kind",
    "duration",
    "state",
    "created_at",
    "attempts",
    "audio_sha256",
    "session_id",
}
_STATE_KEYS = {
    "version",
    "phase",
    "safe_error",
    "generation",
    "dispatched_generation",
    "transitions",
    "proofs",
    "updated_at",
}
_STATE_PHASES = {
    "WIFI_SELECT",
    "WIFI_CONNECTING",
    "WIFI_ASSOCIATED",
    "WIFI_FAILED",
    "PEER_PENDING",
    "PEER_READY",
}
_WIFI_PROOFS = {
    "wlan0_nm_active",
    "wlan0_non_ap",
    "wlan0_ipv4",
    "wlan0_default_route",
    "approved_dns",
    "wlan0_https_204",
}
_ALL_PROOFS = _WIFI_PROOFS | {"peer_paired"}
_SAFE_ERRORS = {
    "ASSOCIATION_FAILED",
    "CONNECTION_LOST",
    "WLAN0_NOT_ACTIVE",
    "WLAN0_AP_MODE",
    "WLAN0_NO_IPV4",
    "WLAN0_NO_DEFAULT_ROUTE",
    "DNS_FAILED",
    "HTTPS_204_FAILED",
    "CHECK_COMMAND_FAILED",
}
_PEER_SETUP_KEYS = {
    "version",
    "status",
    "pair_id",
    "origin_device",
    "target_device",
    "peer_label",
    "started_at",
    "proof",
}
_PROOF_KEYS = {
    "received",
    "played",
    "replied",
    "received_file",
    "session_id",
    "message_id",
}
_LEGACY_EVENT_KEYS = {
    "chat",
    "chat_id",
    "chat_jid",
    "contact",
    "contact_id",
    "from",
    "jid",
    "participant",
    "phone",
    "phone_number",
    "recipient_jid",
    "recipient_phone",
    "remote_jid",
    "sender",
    "sender_jid",
    "to",
    "whatsapp_id",
}


class MigrationError(RuntimeError):
    """A safe migration failure without state or credential contents."""


def _rooted(root, absolute):
    path = PurePosixPath(absolute)
    if not path.is_absolute() or ".." in path.parts:
        raise MigrationError("migration contains an unsafe fixed path")
    return root.joinpath(*path.parts[1:])


def _lstat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _check_parents(root, path):
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise MigrationError("migration path escapes the selected root") from exc
    current = root
    for part in relative.parts[:-1]:
        current /= part
        metadata = _lstat(current)
        if metadata is None:
            continue
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise MigrationError("migration path has an unsafe parent")


def _regular(metadata):
    return metadata is not None and stat.S_ISREG(metadata.st_mode)


def _directory(metadata):
    return metadata is not None and stat.S_ISDIR(metadata.st_mode)


def _output(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _systemctl(run, arguments, *, check=True):
    command = ["systemctl", *arguments]
    try:
        result = run(command, check=check, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MigrationError(f"systemctl {arguments[0]} failed") from exc
    if check and result.returncode != 0:
        raise MigrationError(f"systemctl {arguments[0]} failed")
    return result


def _unit_is_missing(result):
    stdout = _output(result.stdout).strip().casefold()
    stderr = _output(result.stderr).casefold()
    return stdout == "not-found" or (
        "unit" in stderr
        and any(
            message in stderr
            for message in (
                "not found",
                "could not be found",
                "does not exist",
                "no such file or directory",
            )
        )
    )


def _retire_units(run):
    for unit in LEGACY_UNITS:
        result = _systemctl(run, ["is-enabled", unit], check=False)
        if _unit_is_missing(result):
            continue
        status = _output(result.stdout).strip().casefold()
        if result.returncode not in {0, 1} or status not in _KNOWN_ENABLED_STATES:
            raise MigrationError("legacy unit state is unavailable")
        _systemctl(run, ["stop", unit])
        _systemctl(run, ["disable", unit])


def _fingerprint(metadata):
    return metadata.st_dev, metadata.st_ino, stat.S_IFMT(metadata.st_mode)


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _secure_quarantine_directory(path, *, trusted_uid):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.geteuid() == 0:
        os.chown(path, 0, 0)
    os.chmod(path, 0o700)
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != trusted_uid
        or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise MigrationError("legacy quarantine directory is unsafe")


def _create_quarantine(root, metadata, trusted_uid):
    parent = _rooted(root, QUARANTINE_ROOT)
    existing = metadata[QUARANTINE_ROOT]
    if existing is not None and (
        not stat.S_ISDIR(existing.st_mode)
        or existing.st_uid != trusted_uid
        or stat.S_IMODE(existing.st_mode) != 0o700
    ):
        raise MigrationError("legacy quarantine parent is unsafe")
    _secure_quarantine_directory(parent, trusted_uid=trusted_uid)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    quarantine = parent / f"{timestamp}-{os.getpid()}"
    if _lstat(quarantine) is not None:
        raise MigrationError("legacy quarantine destination already exists")
    quarantine.mkdir(mode=0o700)
    if os.geteuid() == 0:
        os.chown(quarantine, 0, 0)
    os.chmod(quarantine, 0o700)
    current = quarantine.lstat()
    if current.st_uid != trusted_uid or stat.S_IMODE(current.st_mode) != 0o700:
        raise MigrationError("legacy quarantine ownership or mode is unsafe")
    _fsync_directory(parent)
    return quarantine


def _prepare_destination(quarantine, absolute, *, trusted_uid):
    destination = quarantine.joinpath(*PurePosixPath(absolute).parts[1:])
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    current = destination.parent
    while current != quarantine.parent:
        if os.geteuid() == 0:
            os.chown(current, 0, 0)
        os.chmod(current, 0o700)
        current = current.parent
    if _lstat(destination) is not None:
        raise MigrationError("legacy quarantine file destination already exists")
    return destination


def _move_to_quarantine(root, quarantine, absolute, expected, *, trusted_uid):
    source = _rooted(root, absolute)
    current = _lstat(source)
    if current is None or _fingerprint(current) != _fingerprint(expected):
        raise MigrationError("legacy state changed during migration")
    destination = _prepare_destination(quarantine, absolute, trusted_uid=trusted_uid)
    os.rename(source, destination)
    _fsync_directory(source.parent)
    _fsync_directory(destination.parent)


def _remove(path, expected):
    current = _lstat(path)
    if current is None:
        return
    if _fingerprint(current) != _fingerprint(expected):
        raise MigrationError("legacy file changed during migration")
    path.unlink()
    _fsync_directory(path.parent)


def _read_bytes(path, expected, *, maximum=None):
    current = _lstat(path)
    if current is None or _fingerprint(current) != _fingerprint(expected):
        raise MigrationError("migration state changed during inspection")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or _fingerprint(opened) != _fingerprint(expected):
            raise MigrationError("migration input is not a regular file")
        if maximum is not None and opened.st_size > maximum:
            raise ValueError("migration JSON input is too large")
        with os.fdopen(descriptor, "rb") as source:
            descriptor = None
            content = source.read() if maximum is None else source.read(maximum + 1)
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if maximum is not None and len(content) > maximum:
        raise ValueError("migration JSON input is too large")
    return content


def _json_document(path, expected, *, maximum=65536):
    content = _read_bytes(path, expected, maximum=maximum)
    return json.loads(content.decode("utf-8"))


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _timestamp(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _private_text(value, maximum):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= maximum
        and not any(ord(character) < 32 for character in value)
    )


def _legacy_line(line):
    return _WACLI_ASSIGNMENT.match(line) is not None


def _atomic_write(path, content, expected, *, prefix):
    temporary = None
    descriptor = None
    try:
        descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=prefix)
        temporary = Path(name)
        with os.fdopen(descriptor, "wb") as output:
            descriptor = None
            os.fchown(output.fileno(), expected.st_uid, expected.st_gid)
            os.fchmod(output.fileno(), stat.S_IMODE(expected.st_mode))
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        temporary = None
        _fsync_directory(path.parent)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _remove_wacli_environment(path, expected):
    lines = _read_bytes(path, expected).splitlines(keepends=True)
    retained = [line for line in lines if not _legacy_line(line)]
    if retained == lines:
        return
    _atomic_write(
        path,
        b"".join(retained),
        expected,
        prefix=".messagebox-p2p-env.",
    )


def _validate_tree(path):
    """Reject links and special files throughout a tree before any write."""
    metadata = _lstat(path)
    if metadata is None:
        return
    if stat.S_ISLNK(metadata.st_mode) or not (
        stat.S_ISREG(metadata.st_mode) or stat.S_ISDIR(metadata.st_mode)
    ):
        raise MigrationError("managed state contains a symbolic link or special file")
    if not stat.S_ISDIR(metadata.st_mode):
        return
    with os.scandir(path) as entries:
        for entry in entries:
            _validate_tree(Path(entry.path))


def _peer_configuration(root, metadata):
    current = metadata[PEER_PATH]
    if current is None:
        return None
    try:
        document = _json_document(_rooted(root, PEER_PATH), current)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(document, dict):
        return None
    if any(not _identifier(document.get(field)) for field in ("pair_id", "local_device", "peer_device")):
        return None
    if document["local_device"] == document["peer_device"]:
        return None
    return document


def _valid_outbox_job(root, absolute, configuration):
    if configuration is None:
        return False
    directory = _rooted(root, absolute)
    try:
        with os.scandir(directory) as scan:
            entries = {entry.name: entry for entry in scan}
        if not {"job.json", "audio.wav"} <= set(entries):
            return False
        audio = _lstat(directory / "audio.wav")
        if not _regular(audio):
            return False
        job_path = directory / "job.json"
        job_metadata = _lstat(job_path)
        if not _regular(job_metadata):
            return False
        document = _json_document(job_path, job_metadata)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return False
    if not isinstance(document, dict) or not _JOB_KEYS <= set(document) <= _JOB_KEYS | {"updated_at"}:
        return False
    if type(document.get("version")) is not int or document["version"] != 2:
        return False
    if PurePosixPath(absolute).name != f"{document.get('message_id')}.job":
        return False
    if any(
        not _identifier(document.get(field))
        for field in ("message_id", "pair_id", "origin_device", "recipient")
    ):
        return False
    if (
        document["pair_id"] != configuration["pair_id"]
        or document["origin_device"] != configuration["local_device"]
        or document["recipient"] != configuration["peer_device"]
    ):
        return False
    if document["reply_to"] is not None and not _identifier(document["reply_to"]):
        return False
    if document["flow_kind"] not in {"standalone", "reply"}:
        return False
    if document["state"] not in {"approving", "pending", "sending", "failed"}:
        return False
    try:
        duration = float(document["duration"])
        created_at = float(document["created_at"])
    except (TypeError, ValueError, OverflowError):
        return False
    if not math.isfinite(duration) or not 0 < duration <= 120:
        return False
    if not math.isfinite(created_at) or created_at < 0:
        return False
    if "updated_at" in document and not _timestamp(document["updated_at"]):
        return False
    if type(document["attempts"]) is not int or document["attempts"] < 0:
        return False
    if not isinstance(document["audio_sha256"], str) or not _AUDIO_DIGEST.fullmatch(
        document["audio_sha256"]
    ):
        return False
    session_id = document["session_id"]
    if session_id is not None and not _private_text(session_id, 128):
        return False
    return document["state"] != "approving" or session_id is not None


def _plan_outbox(root, metadata, configuration):
    current = metadata[OUTBOX_PATH]
    if current is None:
        return []
    if not _directory(current):
        return [(OUTBOX_PATH, current)]
    _validate_tree(_rooted(root, OUTBOX_PATH))
    moves = []
    with os.scandir(_rooted(root, OUTBOX_PATH)) as entries:
        for entry in sorted(entries, key=lambda item: item.name):
            absolute = str(PurePosixPath(OUTBOX_PATH) / entry.name)
            entry_metadata = _lstat(Path(entry.path))
            valid = (
                stat.S_ISDIR(entry_metadata.st_mode)
                and entry.name.endswith(".job")
                and _valid_outbox_job(root, absolute, configuration)
            )
            if not valid:
                moves.append((absolute, entry_metadata))
                continue
            # Committed job/audio are valid; only interrupted auxiliary writes
            # are quarantined separately from the valid job.
            with os.scandir(_rooted(root, absolute)) as auxiliary_entries:
                for auxiliary in auxiliary_entries:
                    if auxiliary.name not in {"job.json", "audio.wav"}:
                        auxiliary_path = str(PurePosixPath(absolute) / auxiliary.name)
                        moves.append((auxiliary_path, _lstat(_rooted(root, auxiliary_path))))
    return moves


def _contains_legacy_identifiers(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                return True
            folded = key.casefold()
            if folded in _LEGACY_EVENT_KEYS or "whatsapp" in folded or folded.endswith("_jid"):
                return True
            if _contains_legacy_identifiers(item):
                return True
    elif isinstance(value, list):
        return any(_contains_legacy_identifiers(item) for item in value)
    elif isinstance(value, str):
        folded = value.casefold()
        return "whatsapp" in folded or any(
            marker in folded for marker in ("@g.us", "@c.us", "@s.whatsapp.net", "@lid", "@broadcast")
        )
    return False


def _valid_sidecar(document, configuration):
    if configuration is None or not isinstance(document, dict):
        return False
    if document.get("protocol") != "p2p-v1" or _contains_legacy_identifiers(document):
        return False
    expected = {
        "pair_id": configuration["pair_id"],
        "origin_device": configuration["peer_device"],
        "recipient_device": configuration["local_device"],
    }
    if any(document.get(field) != value for field, value in expected.items()):
        return False
    return _identifier(document.get("message_id"))


def _plan_queue_directory(root, absolute, configuration, *, root_directory=False):
    directory = _rooted(root, absolute)
    with os.scandir(directory) as scan:
        entries = {entry.name: Path(entry.path) for entry in scan}
    metadata = {name: _lstat(path) for name, path in entries.items()}
    sidecars = {}
    for name, path in entries.items():
        if not name.endswith(".json") or not _regular(metadata[name]):
            continue
        try:
            document = _json_document(path, metadata[name])
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            document = None
        sidecars[name] = _valid_sidecar(document, configuration)

    moves = []
    for name, path in entries.items():
        item = metadata[name]
        absolute_item = str(PurePosixPath(absolute) / name)
        if root_directory and name == ".played.lock" and _regular(item):
            continue
        if stat.S_ISDIR(item.st_mode):
            if not (root_directory and name in QUEUE_DIRECTORIES):
                moves.append((absolute_item, item))
            continue
        if name.endswith(".json"):
            if not sidecars.get(name, False):
                moves.append((absolute_item, item))
                media_name = name[:-5]
                if media_name in entries and media_name != name:
                    moves.append((str(PurePosixPath(absolute) / media_name), metadata[media_name]))
            continue
        if sidecars.get(name + ".json", False):
            continue
        moves.append((absolute_item, item))
    return moves


def _plan_queue(root, metadata, configuration):
    current = metadata[QUEUE_PATH]
    if current is None:
        return []
    if not _directory(current):
        return [(QUEUE_PATH, current)]
    _validate_tree(_rooted(root, QUEUE_PATH))
    moves = _plan_queue_directory(root, QUEUE_PATH, configuration, root_directory=True)
    for name in QUEUE_DIRECTORIES:
        absolute = str(PurePosixPath(QUEUE_PATH) / name)
        item = _lstat(_rooted(root, absolute))
        if _directory(item):
            moves.extend(_plan_queue_directory(root, absolute, configuration))
    # A bad sidecar also selects its media.  Keep one fingerprinted move per path.
    return list({absolute: (absolute, expected) for absolute, expected in moves}.values())


def _valid_event(document, configuration):
    if not isinstance(document, dict) or _contains_legacy_identifiers(document):
        return False
    if not _private_text(document.get("type"), 128) or not _timestamp(document.get("ts")):
        return False
    if "protocol" in document and document["protocol"] != "p2p-v1":
        return False
    for field in ("message_id", "source_message_id"):
        if field in document and not _identifier(document[field]):
            return False
    scoped_fields = {
        "pair_id",
        "source_pair_id",
        "origin",
        "origin_device",
        "source_origin_device",
        "recipient",
        "recipient_device",
        "target",
        "local_device",
        "peer_device",
    }
    if scoped_fields & set(document) and configuration is None:
        return False
    if configuration is not None:
        exact = {
            "pair_id": configuration["pair_id"],
            "source_pair_id": configuration["pair_id"],
            "origin": configuration["peer_device"],
            "origin_device": configuration["peer_device"],
            "source_origin_device": configuration["peer_device"],
            "recipient": configuration["peer_device"],
            "recipient_device": configuration["local_device"],
            "target": configuration["peer_device"],
            "local_device": configuration["local_device"],
            "peer_device": configuration["peer_device"],
        }
        for field, expected in exact.items():
            if field in document and document[field] != expected:
                return False
        for field in ("origin", "origin_device", "source_origin_device", "recipient", "recipient_device", "target"):
            if field in document and not _identifier(document[field]):
                return False
    return True


def _plan_events(root, metadata, configuration):
    current = metadata[EVENTS_PATH]
    if current is None:
        return None
    if not _regular(current):
        _validate_tree(_rooted(root, EVENTS_PATH))
        return []
    content = _read_bytes(_rooted(root, EVENTS_PATH), current)
    retained = []
    changed = False
    for line in content.splitlines(keepends=True):
        if not line.strip():
            retained.append(line)
            continue
        try:
            document = json.loads(line.decode("utf-8"))
        except (UnicodeError, ValueError, json.JSONDecodeError):
            changed = True
            continue
        if _valid_event(document, configuration):
            retained.append(line)
        else:
            changed = True
    return b"".join(retained) if changed else None


def _valid_onboarding_state(document):
    if not isinstance(document, dict) or set(document) != _STATE_KEYS:
        return False
    if type(document["version"]) is not int or document["version"] != 1:
        return False
    if document["phase"] not in _STATE_PHASES:
        return False
    if document["safe_error"] is not None and document["safe_error"] not in _SAFE_ERRORS:
        return False
    if document["phase"] in {"PEER_PENDING", "PEER_READY"} and document["safe_error"] is not None:
        return False
    generation = document["generation"]
    dispatched = document["dispatched_generation"]
    if type(generation) is not int or generation < 0:
        return False
    if dispatched is not None and (
        type(dispatched) is not int or dispatched < 1 or dispatched > generation
    ):
        return False
    if not _timestamp(document["updated_at"]):
        return False
    transitions = document["transitions"]
    if not isinstance(transitions, list) or not transitions:
        return False
    previous = -1
    for transition in transitions:
        if (
            not isinstance(transition, dict)
            or set(transition) != {"phase", "at"}
            or transition["phase"] not in _STATE_PHASES
            or not _timestamp(transition["at"])
            or transition["at"] < previous
        ):
            return False
        previous = transition["at"]
    if transitions[-1]["phase"] != document["phase"]:
        return False
    proofs = document["proofs"]
    allowed = _ALL_PROOFS if document["phase"] in {"PEER_PENDING", "PEER_READY"} else _WIFI_PROOFS
    if (
        not isinstance(proofs, list)
        or any(not isinstance(item, str) or item not in allowed for item in proofs)
        or len(proofs) != len(set(proofs))
    ):
        return False
    if document["phase"] in {"PEER_PENDING", "PEER_READY"}:
        expected = _WIFI_PROOFS if document["phase"] == "PEER_PENDING" else _ALL_PROOFS
        return set(proofs) == expected
    return set(proofs) <= _WIFI_PROOFS


def _valid_peer_setup(document, configuration):
    if configuration is None or not isinstance(document, dict) or set(document) != _PEER_SETUP_KEYS:
        return False
    if type(document["version"]) is not int or document["version"] != 1:
        return False
    if document["status"] not in {"testing", "complete"}:
        return False
    expected = {
        "pair_id": configuration["pair_id"],
        "origin_device": configuration["peer_device"],
        "target_device": configuration["peer_device"],
    }
    if any(document.get(field) != value for field, value in expected.items()):
        return False
    if not _private_text(document["peer_label"], 80) or not _timestamp(document["started_at"]):
        return False
    if "peer_label" in configuration and document["peer_label"] != configuration["peer_label"]:
        return False
    proof = document["proof"]
    if not isinstance(proof, dict) or set(proof) != _PROOF_KEYS:
        return False
    if any(type(proof[field]) is not bool for field in ("received", "played", "replied")):
        return False
    for field, maximum in (("received_file", 512), ("session_id", 128)):
        if proof[field] is not None and not _private_text(proof[field], maximum):
            return False
    if proof["message_id"] is not None and not _identifier(proof["message_id"]):
        return False
    if proof["received"] != (proof["received_file"] is not None):
        return False
    if proof["message_id"] is not None and proof["session_id"] is None:
        return False
    if proof["played"] and proof["session_id"] is None:
        return False
    if proof["replied"] and proof["message_id"] is None:
        return False
    return document["status"] != "complete" or all(
        proof[field] for field in ("received", "played", "replied")
    )


def _plan_json_state(root, metadata, absolute, validator):
    current = metadata[absolute]
    if current is None:
        return None
    if not _regular(current):
        _validate_tree(_rooted(root, absolute))
        return (absolute, current)
    try:
        document = _json_document(_rooted(root, absolute), current)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        document = None
    return None if validator(document) else (absolute, current)


def _plan_voice_request(root, metadata, configuration):
    current = metadata[VOICE_REQUEST_PATH]
    if current is None:
        return None

    def valid(document):
        if document != {"version": 1, "enabled": True}:
            return False
        setup_metadata = metadata[PEER_SETUP_PATH]
        if setup_metadata is None:
            return False
        try:
            setup = _json_document(_rooted(root, PEER_SETUP_PATH), setup_metadata)
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            return False
        return _valid_peer_setup(setup, configuration)

    return _plan_json_state(root, metadata, VOICE_REQUEST_PATH, valid)


def _resume_filtered_events(root):
    events = _rooted(root, EVENTS_PATH)
    staged = _rooted(root, STAGED_EVENTS_PATH)
    current = _lstat(staged)
    if current is None:
        return
    if not _regular(current):
        raise MigrationError("filtered event staging is not a regular file")
    if _lstat(events) is None:
        os.replace(staged, events)
    else:
        staged.unlink()
    _fsync_directory(events.parent)


def migrate(root=Path("/"), run=subprocess.run):
    """Migrate one installation, returning its quarantine directory if one was needed."""

    root = Path(root).resolve()
    if root == Path("/") and os.geteuid() != 0:
        raise MigrationError("P2P migration requires root")
    trusted_uid = 0 if root == Path("/") else os.geteuid()
    fixed_paths = {
        *QUARANTINE_PATHS,
        *RUNTIME_FILES,
        *UNIT_FILES,
        *WANTS_FILES,
        *LEGACY_COMMAND_PATHS,
        ENV_FILE,
        QUARANTINE_ROOT,
        PEER_PATH,
        PEER_SETUP_PATH,
        STAGED_EVENTS_PATH,
    }
    for absolute in fixed_paths:
        _check_parents(root, _rooted(root, absolute))

    metadata = {absolute: _lstat(_rooted(root, absolute)) for absolute in fixed_paths}
    for absolute in QUARANTINE_PATHS:
        current = metadata[absolute]
        if current is not None and not (stat.S_ISREG(current.st_mode) or stat.S_ISDIR(current.st_mode)):
            raise MigrationError("legacy state is not a regular file or directory")
    for absolute in (*RUNTIME_FILES, *UNIT_FILES, *LEGACY_COMMAND_PATHS):
        if metadata[absolute] is not None and not _regular(metadata[absolute]):
            raise MigrationError("legacy installed file is not a regular file")
    for absolute in WANTS_FILES:
        current = metadata[absolute]
        if current is not None and not stat.S_ISLNK(current.st_mode):
            raise MigrationError("legacy enablement path is not a symbolic link")
    if metadata[ENV_FILE] is not None and not _regular(metadata[ENV_FILE]):
        raise MigrationError("runtime environment is not a regular file")
    for absolute in (PEER_PATH, PEER_SETUP_PATH):
        if metadata[absolute] is not None and not _regular(metadata[absolute]):
            raise MigrationError("current peer state is not a regular file")
    quarantine_parent = metadata[QUARANTINE_ROOT]
    if quarantine_parent is not None and not _directory(quarantine_parent):
        raise MigrationError("legacy quarantine parent is unsafe")
    if quarantine_parent is not None and (
        quarantine_parent.st_uid != trusted_uid
        or stat.S_IMODE(quarantine_parent.st_mode) != 0o700
    ):
        raise MigrationError("legacy quarantine parent is unsafe")

    environment_lines = []
    if metadata[ENV_FILE] is not None:
        environment_lines = _read_bytes(
            _rooted(root, ENV_FILE), metadata[ENV_FILE]
        ).splitlines(keepends=True)
    environment_needs_scrub = any(_legacy_line(line) for line in environment_lines)
    configuration = _peer_configuration(root, metadata)

    moves = [
        (absolute, metadata[absolute])
        for absolute in SIMPLE_QUARANTINE_PATHS
        if metadata[absolute] is not None
    ]
    moves.extend(_plan_outbox(root, metadata, configuration))
    moves.extend(_plan_queue(root, metadata, configuration))
    for absolute, validator in (
        (ONBOARDING_STATE_PATH, _valid_onboarding_state),
    ):
        planned = _plan_json_state(root, metadata, absolute, validator)
        if planned is not None:
            moves.append(planned)
    voice_request = _plan_voice_request(root, metadata, configuration)
    if voice_request is not None:
        moves.append(voice_request)
    retained_events = _plan_events(root, metadata, configuration)
    if retained_events is not None and not _regular(metadata[EVENTS_PATH]):
        moves.append((EVENTS_PATH, metadata[EVENTS_PATH]))
        retained_events = None

    # Moves are deduplicated after media/sidecar pairing, before any system or
    # filesystem mutation.  Every source carries its preflight fingerprint.
    moves = list({absolute: (absolute, expected) for absolute, expected in moves}.values())
    evidence = any(metadata[path] is not None for path in EVIDENCE_PATHS)
    resume_needed = metadata[STAGED_EVENTS_PATH] is not None
    if not (evidence or environment_needs_scrub or moves or retained_events is not None or resume_needed):
        return None

    # No filesystem writes occur until every legacy unit has been retired.
    _retire_units(run)
    _resume_filtered_events(root)
    metadata[EVENTS_PATH] = _lstat(_rooted(root, EVENTS_PATH))

    quarantine = None
    if moves or retained_events is not None:
        quarantine = _create_quarantine(root, metadata, trusted_uid)
        for absolute, expected in moves:
            _move_to_quarantine(
                root,
                quarantine,
                absolute,
                expected,
                trusted_uid=trusted_uid,
            )
        if retained_events is not None:
            expected = metadata[EVENTS_PATH]
            _atomic_write(
                _rooted(root, STAGED_EVENTS_PATH),
                retained_events,
                expected,
                prefix=".messagebox-p2p-events.",
            )
            _move_to_quarantine(
                root,
                quarantine,
                EVENTS_PATH,
                expected,
                trusted_uid=trusted_uid,
            )
            os.replace(_rooted(root, STAGED_EVENTS_PATH), _rooted(root, EVENTS_PATH))
            _fsync_directory(_rooted(root, EVENTS_PATH).parent)
    for absolute in (*UNIT_FILES, *WANTS_FILES, *RUNTIME_FILES, *LEGACY_COMMAND_PATHS):
        if metadata[absolute] is not None:
            _remove(_rooted(root, absolute), metadata[absolute])
    if metadata[ENV_FILE] is not None:
        _remove_wacli_environment(_rooted(root, ENV_FILE), metadata[ENV_FILE])
    _systemctl(run, ["daemon-reload"])
    return quarantine


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="/", help=argparse.SUPPRESS)
    options = parser.parse_args(arguments)
    try:
        migrate(Path(options.root))
    except (MigrationError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"P2P migration: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
