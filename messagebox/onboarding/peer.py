"""Private fixed-peer pairing engine, HTTP exchange, and local onboarding RPC."""

from __future__ import annotations

import argparse
import base64
import grp
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from messagebox.onboarding.activity import setup_activity
from messagebox.onboarding.paths import PEER_PAIRING_ROOT, PEER_SOCKET_PATH
from messagebox.onboarding.peer_setup import PeerSetup, PeerSetupError
from messagebox.peer_config import (
    PeerConfigError,
    PeerStore,
    new_configuration,
    tailscale_address,
    validate as validate_configuration,
)
from messagebox.runtime_paths import STATE_DIR


SOCKET_PATH = str(PEER_SOCKET_PATH)
PAIRING_ROOT = str(PEER_PAIRING_ROOT)
DEFAULT_PAIRING_PORT = 8766
OFFER_TTL_SECONDS = 300
PAIRING_TIMEOUT_SECONDS = 10
INSPECTOR_TIMEOUT_SECONDS = 5
MAX_INSPECTOR_OUTPUT = 1024 * 1024
MAX_PHRASE_BYTES = 4096
MAX_HTTP_BODY_BYTES = 8192
MAX_HTTP_RESPONSE_BYTES = 8192
MAX_REQUEST_BYTES = 8192
MAX_RESPONSE_BYTES = 64 * 1024
MAX_ENGINE_STATE_BYTES = 64 * 1024
MAX_OFFER_WORKERS = 2
_ID = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)
_SECRET = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_NODE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z", re.ASCII)
_SAFE_ERROR = re.compile(r"[a-z][a-z0-9_]{0,48}\Z", re.ASCII)
_PHRASE_BODY = re.compile(r"[A-Za-z0-9_-]+\Z", re.ASCII)


class PairingError(RuntimeError):
    """A safe error code that never contains pairing material or node details."""

    def __init__(self, code="pairing_failed"):
        self.code = code if isinstance(code, str) and _SAFE_ERROR.fullmatch(code) else "pairing_failed"
        super().__init__(self.code)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _json_loads(value):
    return json.loads(value, object_pairs_hook=_unique_object)


def _timestamp(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise PairingError("invalid_pairing_request")
    return value


def _credential(value):
    if not isinstance(value, str) or not _SECRET.fullmatch(value):
        raise PairingError("invalid_pairing_request")
    return value


def _node(value):
    try:
        if not isinstance(value, dict) or set(value) != {"id", "address"}:
            raise PairingError("invalid_node")
        node_id = value["id"]
        if not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id):
            raise PairingError("invalid_node")
        return {"id": node_id, "address": tailscale_address(value["address"])}
    except (PeerConfigError, KeyError, TypeError) as exc:
        raise PairingError("invalid_node") from exc


def _label(value):
    if not isinstance(value, str):
        raise PairingError("invalid_peer_label")
    cleaned = unicodedata.normalize("NFC", " ".join(value.split())).strip()
    if (
        not cleaned
        or len(cleaned) > 80
        or cleaned != value
        or any(unicodedata.category(character).startswith("C") for character in cleaned)
    ):
        raise PairingError("invalid_peer_label")
    return cleaned


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as output:
            temporary = Path(output.name)
            os.fchmod(output.fileno(), 0o600)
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
        os.replace(temporary, path)
        temporary = None
        _fsync_directory(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _phrase_document(offer):
    return {
        "version": 1,
        "address": offer["local_node"]["address"],
        "port": offer["port"],
        "pair_id": offer["pair_id"],
        "code": offer["code"],
        "node_id": offer["local_node"]["id"],
        "label": offer["label"],
        "expires_at": offer["expires_at"],
    }


def offer_public_id(offer):
    """Return an opaque generation handle, never the raw pair identifier."""
    return hashlib.sha256(offer["pair_id"].encode("ascii")).hexdigest()


def encode_pairing_phrase(offer):
    """Encode a validated offer without including any long-term credential."""
    document = _phrase_document(offer)
    encoded = json.dumps(
        document, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("ascii")
    body = base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")
    phrase = f"BBP1.{body}"
    if len(phrase.encode("ascii")) > MAX_PHRASE_BYTES:
        raise PairingError("pairing_phrase_too_large")
    return phrase


def parse_pairing_phrase(phrase, *, now=None):
    """Validate the complete, canonical offer schema and its literal address."""
    if not isinstance(phrase, str) or not phrase.startswith("BBP1."):
        raise PairingError("invalid_pairing_phrase")
    try:
        if len(phrase.encode("ascii")) > MAX_PHRASE_BYTES:
            raise PairingError("invalid_pairing_phrase")
    except UnicodeError as exc:
        raise PairingError("invalid_pairing_phrase") from exc
    body = phrase[5:]
    if not body or not _PHRASE_BODY.fullmatch(body):
        raise PairingError("invalid_pairing_phrase")
    try:
        encoded = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        if not encoded or len(encoded) > MAX_PHRASE_BYTES:
            raise PairingError("invalid_pairing_phrase")
        if base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=") != body:
            raise PairingError("invalid_pairing_phrase")
        document = _json_loads(encoded.decode("utf-8"))
    except PairingError:
        raise
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise PairingError("invalid_pairing_phrase") from exc
    expected = {"version", "address", "port", "pair_id", "code", "node_id", "label", "expires_at"}
    if not isinstance(document, dict) or set(document) != expected:
        raise PairingError("invalid_pairing_phrase")
    if document["version"] != 1 or type(document["version"]) is not int:
        raise PairingError("invalid_pairing_phrase")
    try:
        address = tailscale_address(document["address"])
    except PeerConfigError as exc:
        raise PairingError("invalid_pairing_phrase") from exc
    if address != document["address"]:
        raise PairingError("invalid_pairing_phrase")
    if type(document["port"]) is not int or not 1 <= document["port"] <= 65535:
        raise PairingError("invalid_pairing_phrase")
    if not isinstance(document["pair_id"], str) or not _ID.fullmatch(document["pair_id"]):
        raise PairingError("invalid_pairing_phrase")
    if not isinstance(document["code"], str) or not _SECRET.fullmatch(document["code"]):
        raise PairingError("invalid_pairing_phrase")
    if not isinstance(document["node_id"], str) or not _NODE_ID.fullmatch(document["node_id"]):
        raise PairingError("invalid_pairing_phrase")
    try:
        _label(document["label"])
    except PairingError as exc:
        raise PairingError("invalid_pairing_phrase") from exc
    if not _timestamp(document["expires_at"]):
        raise PairingError("invalid_pairing_phrase")
    if now is not None and now >= document["expires_at"]:
        raise PairingError("offer_expired")
    return document


class TailscaleInspector:
    """Resolve literal tailnet nodes through bounded, sanitized CLI queries."""

    def __init__(self, *, executable="tailscale", run=subprocess.run, timeout=INSPECTOR_TIMEOUT_SECONDS):
        self.executable = executable
        self.run = run
        self.timeout = timeout

    def _query(self, arguments):
        try:
            result = self.run(
                [self.executable, *arguments],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="strict",
                timeout=self.timeout,
                check=False,
            )
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            raise PairingError("tailscale_unavailable") from exc
        output = getattr(result, "stdout", None)
        if (
            getattr(result, "returncode", None) != 0
            or not isinstance(output, str)
            or len(output) > MAX_INSPECTOR_OUTPUT
        ):
            raise PairingError("tailscale_unavailable")
        try:
            document = _json_loads(output)
        except (ValueError, json.JSONDecodeError) as exc:
            raise PairingError("tailscale_unavailable") from exc
        if not isinstance(document, dict):
            raise PairingError("tailscale_unavailable")
        return document

    @staticmethod
    def _identity(value):
        if type(value) is int and value >= 0:
            value = str(value)
        if not isinstance(value, str) or not _NODE_ID.fullmatch(value):
            raise PairingError("tailscale_identity_invalid")
        return value

    @staticmethod
    def _addresses(value):
        if not isinstance(value, list) or not value:
            raise PairingError("tailscale_identity_invalid")
        addresses = []
        for item in value:
            try:
                # status uses literal TailscaleIPs; whois uses CIDR Addresses.
                parsed = ipaddress.ip_interface(str(item)).ip
                address = tailscale_address(parsed.compressed)
            except (PeerConfigError, ValueError):
                continue
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            raise PairingError("tailscale_identity_invalid")
        return addresses

    def local_node(self):
        document = self._query(["status", "--json", "--self=true", "--peers=false"])
        local = document.get("Self")
        if not isinstance(local, dict):
            raise PairingError("tailscale_identity_invalid")
        return {
            "id": self._identity(local.get("ID")),
            "address": self._addresses(local.get("TailscaleIPs"))[0],
        }

    def remote_node(self, address):
        try:
            address = tailscale_address(address)
        except PeerConfigError as exc:
            raise PairingError("invalid_node") from exc
        document = self._query(["whois", "--json", address])
        remote = document.get("Node")
        if not isinstance(remote, dict):
            raise PairingError("tailscale_identity_invalid")
        addresses = self._addresses(remote.get("Addresses") or remote.get("TailscaleIPs"))
        if address not in addresses:
            raise PairingError("tailscale_identity_mismatch")
        # Self.ID in status and Node.StableID in whois are the same stable node
        # identity. Numeric Node.ID belongs to a different identifier namespace.
        return {"id": self._identity(remote.get("StableID")), "address": address}

    def verify_remote(self, address, *, expected_id=None):
        remote = self.remote_node(address)
        if expected_id is not None and not hmac.compare_digest(remote["id"], expected_id):
            raise PairingError("tailscale_identity_mismatch")
        return remote


class _OfferServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 4
    allow_reuse_address = True

    def __init__(self, address, engine):
        self.engine = engine
        self._slots = threading.BoundedSemaphore(MAX_OFFER_WORKERS)
        if ipaddress.ip_address(address[0]).version == 6:
            self.address_family = socket.AF_INET6
        super().__init__(address, _OfferHandler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.close()
            except OSError:
                pass
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        """Never emit source addresses, request bodies, or exception details."""


class _OfferHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "ButtonBoxPairing"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(PAIRING_TIMEOUT_SECONDS)
        self.close_connection = True

    def log_message(self, format, *args):
        """Pairing exchanges deliberately have no access log."""

    def version_string(self):
        return self.server_version

    def do_POST(self):
        status = 400
        try:
            if self.headers.get("Transfer-Encoding") is not None:
                raise PairingError("invalid_pairing_request")
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                raise PairingError("invalid_pairing_request")
            length_text = self.headers.get("Content-Length")
            if not isinstance(length_text, str) or not length_text.isdigit():
                raise PairingError("invalid_pairing_request")
            length = int(length_text)
            if not 1 <= length <= MAX_HTTP_BODY_BYTES:
                raise PairingError("invalid_pairing_request")
            body = self.rfile.read(length)
            if len(body) != length:
                raise PairingError("invalid_pairing_request")
            request = _json_loads(body.decode("utf-8"))
            if not isinstance(request, dict):
                raise PairingError("invalid_pairing_request")
            source = self.server.engine.source_resolver(self.client_address)
            if self.path == "/v1/pair/join":
                response = self.server.engine._accept_join(request, source)
            elif self.path == "/v1/pair/confirm":
                response = self.server.engine._accept_confirm(request, source)
            else:
                status = 404
                raise PairingError("invalid_pairing_request")
            self._respond(200, response)
        except PairingError as exc:
            if exc.code in {"pairing_unreachable", "peer_store_unavailable", "voice_setup_unavailable"}:
                status = 503
            elif exc.code not in {"invalid_pairing_request", "offer_expired"}:
                status = 403
            self._respond(status, {"error": exc.code})
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            self._respond(400, {"error": "invalid_pairing_request"})
        except Exception:
            self._respond(503, {"error": "pairing_unavailable"})

    def do_GET(self):
        self._respond(404, {"error": "invalid_pairing_request"})

    do_PUT = do_GET
    do_DELETE = do_GET

    def _respond(self, status, document):
        try:
            encoded = json.dumps(document, separators=(",", ":")).encode("utf-8")
            if len(encoded) > MAX_HTTP_RESPONSE_BYTES:
                raise PairingError("pairing_response_too_large")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(encoded)
        except (OSError, PairingError):
            pass


class PairingEngine:
    """Own one fixed-peer generation and its bounded two-step pairing exchange."""

    def __init__(
        self,
        *,
        pairing_root=PAIRING_ROOT,
        store=None,
        peer_setup=None,
        inspector=None,
        events_path=None,
        clock=time.time,
        random_hex=secrets.token_hex,
        label="Button Box",
        port=DEFAULT_PAIRING_PORT,
        offer_ttl=OFFER_TTL_SECONDS,
        request_timeout=PAIRING_TIMEOUT_SECONDS,
        connection_factory=http.client.HTTPConnection,
        server_factory=_OfferServer,
        source_resolver=None,
        recover=True,
    ):
        self.root = Path(pairing_root)
        self.state_path = self.root / "state.json"
        self.store = store or PeerStore()
        self.peer_setup = peer_setup or PeerSetup()
        self.inspector = inspector or TailscaleInspector()
        self.events_path = Path(events_path or getattr(self.peer_setup, "events_path", STATE_DIR / "events.jsonl"))
        self.clock = clock
        self.random_hex = random_hex
        self.label = _label(label)
        self.port = port
        self.offer_ttl = offer_ttl
        self.request_timeout = request_timeout
        self.connection_factory = connection_factory
        self.server_factory = server_factory
        self.source_resolver = source_resolver or (lambda client: client[0])
        self._lock = threading.RLock()
        self._server = None
        self._server_thread = None
        self._server_stop = None
        if type(self.port) is not int or not 0 <= self.port <= 65535:
            raise PairingError("invalid_pairing_port")
        if type(offer_ttl) not in (int, float) or not math.isfinite(offer_ttl) or offer_ttl <= 0:
            raise PairingError("invalid_offer_lifetime")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        if not self.state_path.exists():
            self._write_state(self._default_state())
        if recover:
            self._recover()

    def _now(self):
        now = self.clock()
        if not _timestamp(now):
            raise PairingError("pairing_clock_invalid")
        return now

    def _default_state(self):
        return {
            "version": 1,
            "status": "unpaired",
            "offer": None,
            "join": None,
            "updated_at": self._now(),
        }

    def _validate_offer(self, offer):
        expected = {
            "pair_id", "code", "created_at", "expires_at", "local_device",
            "local_node", "label", "port", "pending",
        }
        if not isinstance(offer, dict) or set(offer) != expected:
            raise PairingError("pairing_state_unavailable")
        _identifier(offer["pair_id"])
        _credential(offer["code"])
        _identifier(offer["local_device"])
        offer["local_node"] = _node(offer["local_node"])
        _label(offer["label"])
        if type(offer["port"]) is not int or not 1 <= offer["port"] <= 65535:
            raise PairingError("pairing_state_unavailable")
        if not _timestamp(offer["created_at"]) or not _timestamp(offer["expires_at"]):
            raise PairingError("pairing_state_unavailable")
        if offer["expires_at"] <= offer["created_at"]:
            raise PairingError("pairing_state_unavailable")
        pending = offer["pending"]
        if pending is not None:
            try:
                pending = validate_configuration(pending)
            except (PeerConfigError, TypeError) as exc:
                raise PairingError("pairing_state_unavailable") from exc
            if (
                pending["pair_id"] != offer["pair_id"]
                or pending["local_device"] != offer["local_device"]
                or pending["local_node"] != offer["local_node"]
            ):
                raise PairingError("pairing_state_unavailable")
            offer["pending"] = pending
        return offer

    def _validate_join(self, join):
        expected = {"phrase", "local_device", "pair_id", "configuration"}
        if not isinstance(join, dict) or set(join) != expected:
            raise PairingError("pairing_state_unavailable")
        phrase = parse_pairing_phrase(join["phrase"])
        _identifier(join["local_device"])
        if join["pair_id"] != phrase["pair_id"]:
            raise PairingError("pairing_state_unavailable")
        configuration = join["configuration"]
        if configuration is not None:
            try:
                configuration = validate_configuration(configuration)
            except (PeerConfigError, TypeError) as exc:
                raise PairingError("pairing_state_unavailable") from exc
            if (
                configuration["pair_id"] != phrase["pair_id"]
                or configuration["local_device"] != join["local_device"]
                or configuration["peer_node"] != {"id": phrase["node_id"], "address": phrase["address"]}
                or configuration["peer_label"] != phrase["label"]
            ):
                raise PairingError("pairing_state_unavailable")
            join["configuration"] = configuration
        return join

    def _load_state(self):
        try:
            with self.state_path.open(encoding="utf-8") as source:
                encoded = source.read(MAX_ENGINE_STATE_BYTES + 1)
            if len(encoded.encode("utf-8")) > MAX_ENGINE_STATE_BYTES:
                raise PairingError("pairing_state_unavailable")
            document = _json_loads(encoded)
        except PairingError:
            raise
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
            raise PairingError("pairing_state_unavailable") from exc
        if not isinstance(document, dict) or set(document) != set(self._default_state()):
            raise PairingError("pairing_state_unavailable")
        if document["version"] != 1 or type(document["version"]) is not int:
            raise PairingError("pairing_state_unavailable")
        if document["status"] not in {"unpaired", "offer", "paired"}:
            raise PairingError("pairing_state_unavailable")
        if not _timestamp(document["updated_at"]):
            raise PairingError("pairing_state_unavailable")
        if document["offer"] is not None:
            document["offer"] = self._validate_offer(document["offer"])
        if document["join"] is not None:
            document["join"] = self._validate_join(document["join"])
        if document["status"] == "offer" and (document["offer"] is None or document["join"] is not None):
            raise PairingError("pairing_state_unavailable")
        if document["status"] != "offer" and document["offer"] is not None and document["join"] is not None:
            raise PairingError("pairing_state_unavailable")
        if document["status"] == "unpaired" and document["offer"] is not None:
            raise PairingError("pairing_state_unavailable")
        return document

    def _write_state(self, state):
        state = dict(state)
        state["updated_at"] = self._now()
        _atomic_json(self.state_path, state)
        return state

    def _configuration(self):
        try:
            return self.store.load()
        except (PeerConfigError, OSError) as exc:
            raise PairingError("peer_store_unavailable") from exc

    def _create_or_match(self, configuration):
        current = self._configuration()
        if current is not None:
            if current != configuration:
                raise PairingError("wrong_pairing_generation")
            return current
        try:
            return self.store.create(configuration)
        except PeerConfigError as exc:
            current = self._configuration()
            if current == configuration:
                return current
            if current is not None:
                raise PairingError("wrong_pairing_generation") from exc
            raise PairingError("peer_store_unavailable") from exc
        except OSError as exc:
            raise PairingError("peer_store_unavailable") from exc

    def _begin_voice_proof(self, configuration):
        try:
            self.peer_setup.begin(configuration)
        except (PeerSetupError, OSError, ValueError) as exc:
            raise PairingError("voice_setup_unavailable") from exc

    def _recover(self):
        with self._lock:
            state = self._load_state()
            configuration = self._configuration()
            if state["status"] == "paired":
                if configuration is None:
                    raise PairingError("pairing_state_unavailable")
                if state["offer"] is not None and configuration != state["offer"]["pending"]:
                    raise PairingError("pairing_state_unavailable")
                if state["join"] is not None and configuration != state["join"]["configuration"]:
                    raise PairingError("pairing_state_unavailable")
                self._begin_voice_proof(configuration)
                if state["offer"] is not None and self._now() < state["offer"]["expires_at"]:
                    self._start_offer_server(state)
                return
            if state["status"] == "offer":
                offer = state["offer"]
                if configuration is not None:
                    if offer["pending"] is None or configuration != offer["pending"]:
                        raise PairingError("pairing_state_unavailable")
                    self._begin_voice_proof(configuration)
                    state["status"] = "paired"
                    self._write_state(state)
                elif self._now() >= offer["expires_at"]:
                    self._write_state(self._default_state())
                    return
                if self._now() < offer["expires_at"]:
                    self._start_offer_server(state)
                return
            join = state["join"]
            if configuration is not None:
                if join is None or join["configuration"] != configuration:
                    raise PairingError("pairing_state_unavailable")
            if join is not None and join["configuration"] is not None:
                self._create_or_match(join["configuration"])

    def _start_offer_server(self, state, *, server=None):
        if self._server is not None:
            if server is not None:
                server.server_close()
            return
        offer = state["offer"]
        try:
            if server is None:
                server = self.server_factory((offer["local_node"]["address"], offer["port"]), self)
            actual_port = server.server_address[1]
            if offer["port"] != actual_port:
                offer["port"] = actual_port
                self._write_state(state)
        except OSError as exc:
            if server is not None:
                server.server_close()
            raise PairingError("pairing_server_unavailable") from exc
        except Exception:
            if server is not None:
                server.server_close()
            raise
        stop = threading.Event()
        thread = threading.Thread(
            target=self._serve_offer,
            args=(server, stop, offer["expires_at"]),
            name="fixed-peer-offer",
            daemon=True,
        )
        self._server = server
        self._server_stop = stop
        self._server_thread = thread
        try:
            thread.start()
        except Exception:
            server.server_close()
            self._server = None
            self._server_stop = None
            self._server_thread = None
            raise

    def _serve_offer(self, server, stop, expires_at):
        server.timeout = 0.1
        try:
            while not stop.is_set() and self.clock() < expires_at:
                try:
                    server.handle_request()
                except OSError:
                    break
        finally:
            server.server_close()

    def _stop_offer_server(self):
        server = self._server
        stop = self._server_stop
        thread = self._server_thread
        self._server = None
        self._server_stop = None
        self._server_thread = None
        if stop is not None:
            stop.set()
        if server is not None:
            server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)

    def _expire_offer(self, state):
        offer = state["offer"]
        if offer is None or self._now() < offer["expires_at"]:
            return state
        self._stop_offer_server()
        state["offer"] = None
        if state["status"] == "offer":
            state["status"] = "unpaired"
        self._write_state(state)
        return state

    def status(self):
        with self._lock:
            state = self._expire_offer(self._load_state())
            if state["status"] == "paired":
                configuration = self._configuration()
                if configuration is None:
                    raise PairingError("pairing_state_unavailable")
                if state["offer"] is not None and configuration != state["offer"]["pending"]:
                    raise PairingError("pairing_state_unavailable")
                if state["join"] is not None and configuration != state["join"]["configuration"]:
                    raise PairingError("pairing_state_unavailable")
                return {"status": "paired", "pairing_phrase": None, "peer_label": configuration["peer_label"]}
            if state["status"] == "offer":
                return {
                    "status": "offer",
                    "pairing_phrase": encode_pairing_phrase(state["offer"]),
                    "offer_id": offer_public_id(state["offer"]),
                    "peer_label": None,
                }
            return {"status": "unpaired", "pairing_phrase": None, "peer_label": None}

    def public_state(self):
        return self.status()

    def start_offer(self):
        with self._lock:
            state = self._expire_offer(self._load_state())
            if state["status"] == "paired":
                raise PairingError("already_paired")
            if state["status"] == "offer":
                return self.status()
            if state["join"] is not None:
                raise PairingError("pairing_in_progress")
            if self._configuration() is not None:
                raise PairingError("wrong_pairing_generation")
            try:
                local_node = _node(self.inspector.local_node())
            except PairingError:
                raise
            except Exception as exc:
                raise PairingError("tailscale_unavailable") from exc
            created_at = self._now()
            offer = {
                "pair_id": self.random_hex(16),
                "code": self.random_hex(32),
                "created_at": created_at,
                "expires_at": created_at + self.offer_ttl,
                "local_device": self.random_hex(16),
                "local_node": local_node,
                "label": self.label,
                "port": self.port,
                "pending": None,
            }
            _identifier(offer["pair_id"])
            _credential(offer["code"])
            _identifier(offer["local_device"])
            state = {
                "version": 1,
                "status": "offer",
                "offer": offer,
                "join": None,
                "updated_at": created_at,
            }
            server = None
            if self.port == 0:
                try:
                    server = self.server_factory((local_node["address"], 0), self)
                except OSError as exc:
                    raise PairingError("pairing_server_unavailable") from exc
                offer["port"] = server.server_address[1]
            try:
                self._validate_offer(offer)
                self._write_state(state)
                self._start_offer_server(state, server=server)
            except Exception:
                if server is not None:
                    server.server_close()
                self._write_state(self._default_state())
                raise
            return self.status()

    def _request(self, phrase, path, document, local_node):
        connection = None
        try:
            connection = self.connection_factory(
                phrase["address"],
                phrase["port"],
                timeout=self.request_timeout,
                source_address=(local_node["address"], 0),
            )
            body = json.dumps(
                document, ensure_ascii=True, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
            if len(body) > MAX_HTTP_BODY_BYTES:
                raise PairingError("invalid_pairing_request")
            connection.request(
                "POST",
                path,
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            encoded = response.read(MAX_HTTP_RESPONSE_BYTES + 1)
            if len(encoded) > MAX_HTTP_RESPONSE_BYTES:
                raise PairingError("invalid_pairing_response")
            if response.status != 200:
                code = "pairing_rejected" if 400 <= response.status < 500 else "pairing_unreachable"
                try:
                    error = _json_loads(encoded.decode("utf-8")).get("error")
                    if isinstance(error, str) and _SAFE_ERROR.fullmatch(error):
                        code = error
                except (AttributeError, UnicodeError, ValueError, json.JSONDecodeError):
                    pass
                raise PairingError(code)
            if response.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise PairingError("invalid_pairing_response")
            result = _json_loads(encoded.decode("utf-8"))
            if not isinstance(result, dict):
                raise PairingError("invalid_pairing_response")
            return result
        except PairingError:
            raise
        except (OSError, http.client.HTTPException, TimeoutError) as exc:
            raise PairingError("pairing_unreachable") from exc
        except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
            raise PairingError("invalid_pairing_response") from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass

    def _verified_remote(self, address, expected_id=None):
        try:
            remote = _node(self.inspector.remote_node(address))
        except PairingError:
            raise
        except Exception as exc:
            raise PairingError("tailscale_unavailable") from exc
        if expected_id is not None and not hmac.compare_digest(remote["id"], expected_id):
            raise PairingError("tailscale_identity_mismatch")
        return remote

    def join(self, phrase):
        with self._lock:
            now = self._now()
            parsed = parse_pairing_phrase(phrase, now=now)
            state = self._load_state()
            if state["status"] == "paired":
                if state["join"] is not None and state["join"]["phrase"] == phrase:
                    return self.status()
                raise PairingError("already_paired")
            if state["offer"] is not None:
                raise PairingError("pairing_in_progress")
            if state["join"] is not None and state["join"]["phrase"] != phrase:
                raise PairingError("pairing_in_progress")
            try:
                local_node = _node(self.inspector.local_node())
            except PairingError:
                raise
            except Exception as exc:
                raise PairingError("tailscale_unavailable") from exc
            if (
                local_node["address"] == parsed["address"]
                or local_node["id"] == parsed["node_id"]
            ):
                raise PairingError("self_pairing_rejected")
            remote_node = self._verified_remote(parsed["address"], expected_id=parsed["node_id"])
            if remote_node["address"] != parsed["address"]:
                raise PairingError("tailscale_identity_mismatch")
            join = state["join"]
            if join is None:
                join = {
                    "phrase": phrase,
                    "local_device": self.random_hex(16),
                    "pair_id": parsed["pair_id"],
                    "configuration": None,
                }
                _identifier(join["local_device"])
                state["join"] = join
                self._write_state(state)
            configuration = join["configuration"]
            if configuration is None:
                response = self._request(
                    parsed,
                    "/v1/pair/join",
                    {
                        "version": 1,
                        "pair_id": parsed["pair_id"],
                        "code": parsed["code"],
                        "device": join["local_device"],
                        "node": local_node,
                        "label": self.label,
                    },
                    local_node,
                )
                expected = {"version", "pair_id", "device", "node", "label", "secret"}
                if (
            not isinstance(response, dict)
            or set(response) != expected
            or type(response["version"]) is not int
            or response["version"] != 1
        ):
                    raise PairingError("invalid_pairing_response")
                if response["pair_id"] != parsed["pair_id"] or response["label"] != parsed["label"]:
                    raise PairingError("invalid_pairing_response")
                peer_device = _identifier(response["device"])
                peer_node = _node(response["node"])
                if peer_node != {"id": parsed["node_id"], "address": parsed["address"]}:
                    raise PairingError("tailscale_identity_mismatch")
                if peer_device == join["local_device"]:
                    raise PairingError("self_pairing_rejected")
                secret = _credential(response["secret"])
                try:
                    configuration = new_configuration(
                        local_device=join["local_device"],
                        peer_device=peer_device,
                        local_node=local_node,
                        peer_node=peer_node,
                        peer_label=parsed["label"],
                        paired_at=self._now(),
                        pair_id=parsed["pair_id"],
                        secret=secret,
                    )
                except (PeerConfigError, TypeError) as exc:
                    raise PairingError("invalid_pairing_response") from exc
                join["configuration"] = configuration
                state["join"] = join
                self._write_state(state)
            self._create_or_match(configuration)
            response = self._request(
                parsed,
                "/v1/pair/confirm",
                {
                    "version": 1,
                    "pair_id": parsed["pair_id"],
                    "code": parsed["code"],
                    "device": configuration["local_device"],
                    "secret": configuration["secret"],
                },
                local_node,
            )
            expected = {"version", "status", "pair_id", "local_device", "peer_device"}
            if (
                not isinstance(response, dict)
                or set(response) != expected
                or type(response["version"]) is not int
                or response["version"] != 1
                or response["status"] != "confirmed"
                or response["pair_id"] != configuration["pair_id"]
                or response["local_device"] != configuration["peer_device"]
                or response["peer_device"] != configuration["local_device"]
            ):
                raise PairingError("invalid_pairing_response")
            # Only a successful confirm response activates the durable local setup.
            self._begin_voice_proof(configuration)
            state["status"] = "paired"
            state["join"] = join
            self._write_state(state)
            return self.status()

    def _verify_join_source(self, source, claimed_node):
        try:
            source = tailscale_address(source)
        except PeerConfigError as exc:
            raise PairingError("wrong_source") from exc
        if source != claimed_node["address"]:
            raise PairingError("wrong_source")
        remote = self._verified_remote(source, expected_id=claimed_node["id"])
        if remote != claimed_node:
            raise PairingError("wrong_source")
        return remote

    def _accept_join(self, request, source):
        expected = {"version", "pair_id", "code", "device", "node", "label"}
        if (
            not isinstance(request, dict)
            or set(request) != expected
            or type(request["version"]) is not int
            or request["version"] != 1
        ):
            raise PairingError("invalid_pairing_request")
        pair_id = _identifier(request["pair_id"])
        code = _credential(request["code"])
        peer_device = _identifier(request["device"])
        peer_node = _node(request["node"])
        peer_label = _label(request["label"])
        with self._lock:
            state = self._load_state()
            offer = state["offer"]
            if offer is None or state["status"] not in {"offer", "paired"}:
                raise PairingError("pairing_rejected")
            if self._now() >= offer["expires_at"]:
                raise PairingError("offer_expired")
            if not hmac.compare_digest(pair_id, offer["pair_id"]) or not hmac.compare_digest(code, offer["code"]):
                raise PairingError("pairing_rejected")
            self._verify_join_source(source, peer_node)
            if (
                peer_device == offer["local_device"]
                or peer_node["id"] == offer["local_node"]["id"]
                or peer_node["address"] == offer["local_node"]["address"]
            ):
                raise PairingError("self_pairing_rejected")
            pending = offer["pending"]
            if pending is not None:
                if (
                    pending["peer_device"] != peer_device
                    or pending["peer_node"] != peer_node
                    or pending["peer_label"] != peer_label
                ):
                    raise PairingError("third_party_rejected")
                if state["status"] == "paired":
                    self._create_or_match(pending)
                return self._join_response(pending, offer["label"])
            if self._configuration() is not None:
                raise PairingError("wrong_pairing_generation")
            try:
                pending = new_configuration(
                    local_device=offer["local_device"],
                    peer_device=peer_device,
                    local_node=offer["local_node"],
                    peer_node=peer_node,
                    peer_label=peer_label,
                    paired_at=self._now(),
                    pair_id=offer["pair_id"],
                    secret=self.random_hex(32),
                )
            except (PeerConfigError, TypeError) as exc:
                raise PairingError("invalid_pairing_request") from exc
            offer["pending"] = pending
            self._write_state(state)
            return self._join_response(pending, offer["label"])

    @staticmethod
    def _join_response(configuration, local_label):
        return {
            "version": 1,
            "pair_id": configuration["pair_id"],
            "device": configuration["local_device"],
            "node": configuration["local_node"],
            "label": local_label,
            "secret": configuration["secret"],
        }

    def _accept_confirm(self, request, source):
        expected = {"version", "pair_id", "code", "device", "secret"}
        if (
            not isinstance(request, dict)
            or set(request) != expected
            or type(request["version"]) is not int
            or request["version"] != 1
        ):
            raise PairingError("invalid_pairing_request")
        pair_id = _identifier(request["pair_id"])
        code = _credential(request["code"])
        peer_device = _identifier(request["device"])
        secret = _credential(request["secret"])
        with self._lock:
            state = self._load_state()
            offer = state["offer"]
            if offer is None or offer["pending"] is None or state["status"] not in {"offer", "paired"}:
                raise PairingError("pairing_rejected")
            if self._now() >= offer["expires_at"]:
                raise PairingError("offer_expired")
            pending = offer["pending"]
            if (
                not hmac.compare_digest(pair_id, pending["pair_id"])
                or not hmac.compare_digest(code, offer["code"])
                or not hmac.compare_digest(secret, pending["secret"])
                or peer_device != pending["peer_device"]
            ):
                raise PairingError("pairing_rejected")
            self._verify_join_source(source, pending["peer_node"])
            self._create_or_match(pending)
            self._begin_voice_proof(pending)
            state["status"] = "paired"
            self._write_state(state)
            return {
                "version": 1,
                "status": "confirmed",
                "pair_id": pending["pair_id"],
                "local_device": pending["local_device"],
                "peer_device": pending["peer_device"],
            }

    def cancel(self):
        with self._lock:
            state = self._load_state()
            self._stop_offer_server()
            if state["status"] == "paired":
                if state["offer"] is not None:
                    state["offer"] = None
                    self._write_state(state)
                return self.status()
            if state["join"] is not None:
                configuration = self._configuration()
                expected = state["join"]["configuration"]
                if configuration is not None:
                    if expected != configuration:
                        raise PairingError("wrong_pairing_generation")
                    try:
                        self.store.clear(expected_pair_id=configuration["pair_id"])
                    except (PeerConfigError, OSError) as exc:
                        raise PairingError("peer_store_unavailable") from exc
                try:
                    self.peer_setup.reset()
                except (PeerSetupError, OSError) as exc:
                    raise PairingError("pairing_cleanup_failed") from exc
            self._write_state(self._default_state())
            return self.status()

    def unpair(self, expected_pair_id=None):
        if expected_pair_id is not None:
            _identifier(expected_pair_id)
        with self._lock:
            configuration = self._configuration()
            if configuration is None:
                raise PairingError("peer_not_paired")
            if expected_pair_id is None:
                expected_pair_id = configuration["pair_id"]
            if not hmac.compare_digest(configuration["pair_id"], expected_pair_id):
                raise PairingError("wrong_pairing_generation")
            self._stop_offer_server()
            try:
                self.store.clear(expected_pair_id=expected_pair_id)
            except (PeerConfigError, OSError) as exc:
                raise PairingError("peer_store_unavailable") from exc
            try:
                self.peer_setup.reset()
            except (PeerSetupError, OSError) as exc:
                self._write_state(self._default_state())
                raise PairingError("pairing_cleanup_failed") from exc
            self._write_state(self._default_state())
            return self.status()

    def activity_state(self):
        return setup_activity(self.events_path)

    def voice_state(self):
        try:
            return self.peer_setup.public_state_for(self._configuration())
        except (PeerSetupError, OSError) as exc:
            raise PairingError("voice_state_unavailable") from exc


class PeerPairingClient:
    """Bounded request/response client used by the unprivileged setup portal."""

    def __init__(self, socket_path=SOCKET_PATH, *, timeout=10):
        self.socket_path = socket_path
        self.timeout = timeout

    def _request(self, document, *, timeout=None):
        try:
            encoded = json.dumps(document, separators=(",", ":")).encode("utf-8") + b"\n"
        except (TypeError, ValueError) as exc:
            raise PairingError("invalid_pairing_request") from exc
        if len(encoded) > MAX_REQUEST_BYTES:
            raise PairingError("pairing_request_too_large")
        response = bytearray()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(self.timeout if timeout is None else timeout)
                connection.connect(self.socket_path)
                connection.sendall(encoded)
                while b"\n" not in response:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    response.extend(chunk)
                    if len(response) > MAX_RESPONSE_BYTES:
                        raise PairingError("pairing_response_too_large")
        except PairingError:
            raise
        except OSError as exc:
            raise PairingError("pairing_worker_unavailable") from exc
        try:
            result = _json_loads(bytes(response).split(b"\n", 1)[0])
        except (ValueError, json.JSONDecodeError) as exc:
            raise PairingError("invalid_pairing_response") from exc
        if not isinstance(result, dict):
            raise PairingError("invalid_pairing_response")
        if result.get("ok") is not True:
            error = result.get("error")
            if not isinstance(error, str) or not _SAFE_ERROR.fullmatch(error):
                error = "pairing_worker_failed"
            raise PairingError(error)
        state = result.get("state")
        if not isinstance(state, dict):
            raise PairingError("invalid_pairing_response")
        return state

    def status(self):
        return self._request({"action": "status"})

    def start_offer(self):
        return self._request({"action": "start_offer"}, timeout=20)

    def join(self, phrase):
        if not isinstance(phrase, str):
            raise PairingError("invalid_pairing_phrase")
        return self._request({"action": "join", "phrase": phrase}, timeout=60)

    def cancel(self):
        return self._request({"action": "cancel"})

    def unpair(self, expected_pair_id=None):
        if expected_pair_id is not None:
            _identifier(expected_pair_id)
            return self._request({"action": "unpair", "expected_pair_id": expected_pair_id})
        return self._request({"action": "unpair"})

    def activity_state(self):
        return self._request({"action": "activity_state"})

    def voice_state(self):
        return self._request({"action": "voice_state"})


class _PairingHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(PAIRING_TIMEOUT_SECONDS)
        raw = self.rfile.readline(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            return self._respond({"ok": False, "error": "pairing_request_too_large"})
        try:
            request = _json_loads(raw)
            if not isinstance(request, dict):
                raise PairingError("invalid_pairing_request")
            action = request.get("action")
            if action == "status" and set(request) == {"action"}:
                state = self.server.engine.status()
            elif action == "start_offer" and set(request) == {"action"}:
                state = self.server.engine.start_offer()
            elif action == "join" and set(request) == {"action", "phrase"}:
                state = self.server.engine.join(request["phrase"])
            elif action == "cancel" and set(request) == {"action"}:
                state = self.server.engine.cancel()
            elif action == "unpair" and set(request) in ({"action"}, {"action", "expected_pair_id"}):
                state = self.server.engine.unpair(request.get("expected_pair_id"))
            elif action == "activity_state" and set(request) == {"action"}:
                state = self.server.engine.activity_state()
            elif action == "voice_state" and set(request) == {"action"}:
                state = self.server.engine.voice_state()
            else:
                raise PairingError("invalid_pairing_request")
            return self._respond({"ok": True, "state": state})
        except PairingError as exc:
            return self._respond({"ok": False, "error": exc.code})
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            return self._respond({"ok": False, "error": "invalid_pairing_request"})
        except Exception:
            return self._respond({"ok": False, "error": "pairing_request_failed"})

    def _respond(self, document):
        encoded = json.dumps(document, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(encoded) > MAX_RESPONSE_BYTES:
            encoded = b'{"ok":false,"error":"pairing_response_too_large"}\n'
        try:
            self.wfile.write(encoded)
        except OSError:
            pass


class _PairingServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, engine):
        self.engine = engine
        super().__init__(path, _PairingHandler)


def serve(socket_path=SOCKET_PATH):
    socket_path = Path(socket_path)
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    if socket_path.is_symlink():
        raise PairingError("symlinked_socket_rejected")
    socket_path.unlink(missing_ok=True)
    server = _PairingServer(str(socket_path), PairingEngine())
    os.chmod(socket_path, 0o660)
    group_name = os.environ.get("MSGBOX_PAIRING_SOCKET_GROUP", "messagebox-onboarding")
    os.chown(socket_path, -1, grp.getgrnam(group_name).gr_gid)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
        socket_path.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Button Box fixed-peer pairing worker")
    parser.add_argument("--serve", action="store_true")
    arguments = parser.parse_args(argv)
    if not arguments.serve:
        parser.error("--serve is required")
    serve()


if __name__ == "__main__":
    main()
