"""Authenticated Tailscale-only HTTP receiver for messages and played receipts."""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from messagebox.peer_config import PEER_FILE, PeerConfigError, PeerStore
from messagebox.peer_inbox import InboxRejected, InboxUnavailable, PeerInbox
from messagebox.peer_protocol import (
    MAX_MESSAGE_BYTES,
    MAX_RECEIPT_BYTES,
    MESSAGE_CONTENT_TYPE,
    PROTOCOL_VERSION,
    ProtocolError,
    decode_message,
    decode_receipt,
    receipt_acceptance,
    validate_envelope,
    validate_remote_address,
    valid_authorization,
)
from messagebox.peer_receipts import PeerReceiptStore, UnknownReceipt
from messagebox.runtime_paths import APP_DIR, STATE_DIR


DEFAULT_PEER_PORT = 8765
MAX_WORKERS = 4
REQUEST_TIMEOUT_SECONDS = 15
LISTENED_FALLBACK_WAV = os.environ.get(
    "MSGBOX_LISTENED_FALLBACK_WAV",
    str(APP_DIR / "sounds" / "listen-receipts" / "someone-listened.wav"),
)
_EVENT_LOCK = threading.Lock()


def peer_event(event):
    """Append private pair-scoped proof events without exposing them in logs."""
    encoded = (json.dumps(event, sort_keys=True) + "\n").encode("utf-8")
    path = STATE_DIR / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with _EVENT_LOCK:
        descriptor = os.open(path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            os.write(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class RequestFailure(ValueError):
    def __init__(self, status, code):
        self.status = status
        self.code = code
        super().__init__(code)


class PeerApplication:
    def __init__(
        self,
        store=None,
        inbox=None,
        receipts=None,
        fallback_clip=LISTENED_FALLBACK_WAV,
        event_sink=None,
    ):
        self.store = store or PeerStore(PEER_FILE)
        self.event_sink = event_sink or peer_event
        self.inbox = inbox or PeerInbox(event_sink=self.event_sink)
        self.receipts = receipts or PeerReceiptStore(STATE_DIR / "peer-listened-receipts")
        self.fallback_clip = fallback_clip

    def authenticate(self, remote_address, authorization):
        try:
            configuration = self.store.load()
        except (PeerConfigError, OSError) as exc:
            raise RequestFailure(503, "peer_unavailable") from exc
        if configuration is None:
            raise RequestFailure(503, "peer_unavailable")
        try:
            validate_remote_address(remote_address, configuration)
        except ProtocolError as exc:
            raise RequestFailure(403, "unauthorized") from exc
        if not valid_authorization(configuration, authorization):
            raise RequestFailure(403, "unauthorized")
        return configuration

    def dispatch(self, method, path, content_type, body, configuration):
        try:
            if method == "GET" and path == "/v1/health":
                if body:
                    raise RequestFailure(400, "invalid_request")
                return 200, {
                    "version": PROTOCOL_VERSION,
                    "status": "ok",
                    "pair_id": configuration["pair_id"],
                }
            if method == "POST" and path == "/v1/messages":
                if content_type != MESSAGE_CONTENT_TYPE:
                    raise RequestFailure(415, "unsupported_media_type")
                metadata, audio = decode_message(body)
                validate_envelope(metadata, configuration)
                return 200, self.inbox.accept(metadata, audio, configuration)
            if method == "POST" and path == "/v1/receipts/played":
                if content_type != "application/json":
                    raise RequestFailure(415, "unsupported_media_type")
                receipt = decode_receipt(body)
                validate_envelope(receipt, configuration)
                result = self.receipts.ingest_played(
                    receipt, configuration, fallback_clip=self.fallback_clip
                )
                if result == "created":
                    # The durable receipt and its ACK must not depend on the
                    # best-effort local activity timeline.
                    try:
                        self.event_sink(
                            {
                                "type": "listen_receipt",
                                "listener": configuration["peer_label"],
                                "pair_id": receipt["pair_id"],
                                "message_id": receipt["message_id"],
                                "ts": receipt["played_at"],
                            }
                        )
                    except (OSError, TypeError, ValueError):
                        pass
                return 200, receipt_acceptance(receipt)
            raise RequestFailure(404, "not_found")
        except RequestFailure:
            raise
        except UnknownReceipt as exc:
            raise RequestFailure(404, "unknown_receipt") from exc
        except InboxRejected as exc:
            status = 409 if exc.code == "message_conflict" else 422
            raise RequestFailure(status, exc.code) from exc
        except ProtocolError as exc:
            permanent = {
                "wrong_pair",
                "wrong_origin",
                "wrong_recipient",
                "wrong_source",
            }
            status = 403 if exc.code in permanent else 400
            raise RequestFailure(status, "invalid_request") from exc
        except (InboxUnavailable, OSError, ValueError) as exc:
            raise RequestFailure(503, "temporarily_unavailable") from exc
        except Exception as exc:
            raise RequestFailure(503, "temporarily_unavailable") from exc


class PeerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 8
    allow_reuse_address = True

    def __init__(self, address, application, *, source_resolver=None, max_workers=MAX_WORKERS):
        self.application = application
        self.source_resolver = source_resolver or (lambda client: client[0])
        self._slots = threading.BoundedSemaphore(max_workers)
        if ipaddress.ip_address(address[0]).version == 6:
            self.address_family = socket.AF_INET6
        super().__init__(address, PeerRequestHandler)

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
        """Never print peer addresses, headers, paths, or exception details."""


class PeerRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "ButtonBoxPeer"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
        self.close_connection = True

    def log_message(self, format, *args):
        """Access logs are deliberately content-free (and therefore empty)."""

    def version_string(self):
        return self.server_version

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def _json_response(self, status, payload):
        try:
            body = json.dumps(
                payload, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass

    def _length(self, limit):
        if self.headers.get("Transfer-Encoding") is not None:
            raise RequestFailure(400, "invalid_request")
        values = self.headers.get_all("Content-Length") or []
        if len(values) > 1:
            raise RequestFailure(400, "invalid_request")
        if not values:
            if self.command == "POST":
                raise RequestFailure(411, "length_required")
            return 0
        try:
            length = int(values[0], 10)
        except (TypeError, ValueError) as exc:
            raise RequestFailure(400, "invalid_request") from exc
        if length < 0:
            raise RequestFailure(400, "invalid_request")
        if length > limit:
            raise RequestFailure(413, "request_too_large")
        return length

    def _handle(self):
        try:
            remote = self.server.source_resolver(self.client_address)
            configuration = self.server.application.authenticate(
                remote, self.headers.get("Authorization")
            )
            limit = MAX_MESSAGE_BYTES if self.path == "/v1/messages" else MAX_RECEIPT_BYTES
            length = self._length(limit)
            body = self.rfile.read(length) if length else b""
            if len(body) != length:
                raise RequestFailure(400, "incomplete_request")
            status, payload = self.server.application.dispatch(
                self.command,
                self.path,
                self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower(),
                body,
                configuration,
            )
            self._json_response(status, payload)
        except RequestFailure as exc:
            self._json_response(exc.status, {"error": exc.code})
        except (socket.timeout, TimeoutError):
            self._json_response(408, {"error": "request_timeout"})
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        except Exception:
            self._json_response(500, {"error": "temporarily_unavailable"})


def _port():
    raw = os.environ.get("MSGBOX_PEER_PORT", str(DEFAULT_PEER_PORT))
    try:
        port = int(raw, 10)
    except ValueError as exc:
        raise SystemExit("invalid peer port") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("invalid peer port")
    return port


def serve():
    store = PeerStore()
    try:
        configuration = store.load()
    except PeerConfigError as exc:
        raise SystemExit("peer configuration unavailable") from exc
    if configuration is None:
        raise SystemExit("peer is not configured")
    application = PeerApplication(store=store)
    server = PeerHTTPServer((configuration["local_node"]["address"], _port()), application)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()


if __name__ == "__main__":
    serve()
