"""Validated, fail-closed configuration for one authenticated Button Box peer."""

from __future__ import annotations

import copy
import fcntl
import ipaddress
import json
import math
import os
import re
import secrets
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from messagebox.runtime_paths import STATE_DIR


SCHEMA_VERSION = 1
PEER_FILE = STATE_DIR / "peer.json"
_ID = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)
_NODE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z", re.ASCII)
_ROOT_KEYS = {
    "version",
    "revision",
    "pair_id",
    "local_device",
    "peer_device",
    "local_node",
    "peer_node",
    "peer_label",
    "secret",
    "paired_at",
}
_NODE_KEYS = {"id", "address"}


class PeerConfigError(ValueError):
    """A safe configuration error; private values are never included."""


def _identifier(value, field):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise PeerConfigError(f"{field} is invalid")
    return value


def _timestamp(value, field):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise PeerConfigError(f"{field} is invalid")
    return value


def _label(value):
    if not isinstance(value, str):
        raise PeerConfigError("peer label is invalid")
    value = " ".join(value.split()).strip()
    if not value or len(value) > 80 or any(ord(character) < 32 for character in value):
        raise PeerConfigError("peer label is invalid")
    return value


def tailscale_address(value):
    """Return a canonical literal Tailscale address, never a DNS name."""
    if not isinstance(value, str) or value != value.strip():
        raise PeerConfigError("Tailscale address is invalid")
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise PeerConfigError("Tailscale address is invalid") from exc
    if address.version == 4:
        network = ipaddress.ip_network("100.64.0.0/10")
    else:
        network = ipaddress.ip_network("fd7a:115c:a1e0::/48")
    if address not in network:
        raise PeerConfigError("Tailscale address is outside the tailnet ranges")
    return address.compressed


def _node(value, field):
    if not isinstance(value, dict) or set(value) != _NODE_KEYS:
        raise PeerConfigError(f"{field} is invalid")
    node_id = value["id"]
    if not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id):
        raise PeerConfigError(f"{field} identity is invalid")
    return {"id": node_id, "address": tailscale_address(value["address"])}


def validate(document):
    if not isinstance(document, dict) or set(document) != _ROOT_KEYS:
        raise PeerConfigError("peer configuration has an invalid schema")
    if document["version"] != SCHEMA_VERSION or type(document["version"]) is not int:
        raise PeerConfigError("peer configuration version is unsupported")
    if type(document["revision"]) is not int or document["revision"] < 1:
        raise PeerConfigError("peer configuration revision is invalid")
    result = copy.deepcopy(document)
    _identifier(result["pair_id"], "pair ID")
    _identifier(result["local_device"], "local device ID")
    _identifier(result["peer_device"], "peer device ID")
    if result["local_device"] == result["peer_device"]:
        raise PeerConfigError("a box cannot be its own peer")
    result["local_node"] = _node(result["local_node"], "local node")
    result["peer_node"] = _node(result["peer_node"], "peer node")
    if result["local_node"]["id"] == result["peer_node"]["id"]:
        raise PeerConfigError("a Tailscale node cannot be its own peer")
    if result["local_node"]["address"] == result["peer_node"]["address"]:
        raise PeerConfigError("peer addresses must be different")
    result["peer_label"] = _label(result["peer_label"])
    _timestamp(result["paired_at"], "pairing timestamp")
    if not isinstance(result["secret"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", result["secret"], re.ASCII
    ):
        raise PeerConfigError("peer credential is invalid")
    return result


def new_configuration(
    *,
    local_device,
    peer_device,
    local_node,
    peer_node,
    peer_label,
    paired_at,
    pair_id=None,
    secret=None,
):
    """Build a validated generation; callers provide both verified nodes."""
    return validate(
        {
            "version": SCHEMA_VERSION,
            "revision": 1,
            "pair_id": pair_id or secrets.token_hex(16),
            "local_device": local_device,
            "peer_device": peer_device,
            "local_node": local_node,
            "peer_node": peer_node,
            "peer_label": peer_label,
            "secret": secret or secrets.token_hex(32),
            "paired_at": paired_at,
        }
    )


def public_status(document):
    """Return only non-sensitive caregiver-facing pairing information."""
    if document is None:
        return {"paired": False, "peer_label": None}
    document = validate(document)
    return {"paired": True, "peer_label": document["peer_label"]}


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class PeerStore:
    def __init__(self, path=PEER_FILE):
        self.path = Path(path)
        self.lock_path = self.path.with_name(f".{self.path.name}.lock")

    @contextmanager
    def _locked(self, *, read_only=False):
        if not read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_RDONLY if read_only else os.O_RDWR | os.O_CREAT
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.lock_path, flags, 0o600)
        except FileNotFoundError as exc:
            if read_only:
                raise PeerConfigError("peer configuration lock is unavailable") from exc
            raise
        with os.fdopen(descriptor, "rb" if read_only else "r+b") as lock:
            metadata = os.fstat(lock.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise PeerConfigError("peer configuration lock is unsafe")
            if not read_only:
                os.fchmod(lock.fileno(), 0o600)
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH if read_only else fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _read(self):
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_NONBLOCK", 0)
            descriptor = os.open(self.path, flags)
            with os.fdopen(descriptor, "r", encoding="utf-8") as source:
                metadata = os.fstat(source.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 16384:
                    raise PeerConfigError("peer configuration is not a regular file")
                document = json.loads(source.read(16385))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, ValueError) as exc:
            raise PeerConfigError("peer configuration could not be read") from exc
        return validate(document)

    def load(self):
        if not self.path.exists() and not self.path.is_symlink():
            return None
        with self._locked(read_only=True):
            return self._read()

    @contextmanager
    def read_lock(self):
        """Hold the shared generation lock across a validation/activation transaction."""
        if not self.path.exists() and not self.path.is_symlink():
            yield
            return
        with self._locked(read_only=True):
            yield

    def _write(self, document):
        document = validate(document)
        temporary = None
        descriptor = None
        try:
            descriptor, name = tempfile.mkstemp(
                dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp"
            )
            temporary = Path(name)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                descriptor = None
                json.dump(document, output, sort_keys=True, separators=(",", ":"))
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
            temporary = None
            _fsync_directory(self.path.parent)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def create(self, document):
        """Create the sole generation without replacing an existing pairing."""
        document = validate(document)
        with self._locked():
            if self.path.exists() or self.path.is_symlink():
                raise PeerConfigError("a peer is already configured")
            self._write(document)
        return document

    def replace(self, document, *, expected_pair_id):
        """Replace only the generation the caller deliberately unpaired."""
        document = validate(document)
        _identifier(expected_pair_id, "pair ID")
        with self._locked():
            current = self._read()
            if current is None or current["pair_id"] != expected_pair_id:
                raise PeerConfigError("peer configuration changed during replacement")
            replacement = copy.deepcopy(document)
            replacement["revision"] = current["revision"] + 1
            self._write(replacement)
            return replacement

    def clear(self, *, expected_pair_id):
        _identifier(expected_pair_id, "pair ID")
        with self._locked():
            current = self._read()
            if current is None or current["pair_id"] != expected_pair_id:
                raise PeerConfigError("peer configuration changed during unpairing")
            self.path.unlink()
            _fsync_directory(self.path.parent)
            return current
