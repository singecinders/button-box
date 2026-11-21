"""Bounded HTTP client for the sole configured Button Box peer."""

from __future__ import annotations

import hmac
import http.client
import json
import os
import re
import stat

from messagebox.peer_config import PEER_FILE, PeerStore
from messagebox.peer_protocol import (
    MAX_AUDIO_BYTES,
    MAX_RESPONSE_BYTES,
    MESSAGE_CONTENT_TYPE,
    PROTOCOL_VERSION,
    ProtocolError,
    encode_message,
    encode_receipt,
    message_metadata,
    validate_acceptance,
    validate_receipt,
    validate_receipt_acceptance,
)


DEFAULT_PORT = 8765
VOICE_TIMEOUT_SECONDS = 150
RECEIPT_TIMEOUT_SECONDS = 30
HEALTH_TIMEOUT_SECONDS = 10
_SAFE_ERROR = re.compile(r"[a-z][a-z0-9_]{0,48}\Z", re.ASCII)


class PeerUnavailable(RuntimeError):
    """A transient network, timeout, or remote-service failure."""


class PeerRejected(ValueError):
    """A permanent remote rejection; automatic retry cannot repair it."""

    def __init__(self, code="peer_rejected"):
        self.code = code if _SAFE_ERROR.fullmatch(code) else "peer_rejected"
        super().__init__(self.code)


def _read_audio(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as source:
            metadata = os.fstat(source.fileno())
            if not stat.S_ISREG(metadata.st_mode) or not 1 <= metadata.st_size <= MAX_AUDIO_BYTES:
                raise PeerRejected("invalid_audio")
            audio = source.read(MAX_AUDIO_BYTES + 1)
    except FileNotFoundError as exc:
        raise PeerRejected("invalid_audio") from exc
    except OSError as exc:
        raise PeerUnavailable("audio_unavailable") from exc
    if not 1 <= len(audio) <= MAX_AUDIO_BYTES:
        raise PeerRejected("invalid_audio")
    return audio


class PeerClient:
    def __init__(
        self,
        store=None,
        *,
        port=DEFAULT_PORT,
        connection_factory=http.client.HTTPConnection,
    ):
        self.store = store or PeerStore(PEER_FILE)
        self.port = port
        self.connection_factory = connection_factory

    def _configuration(self, pair_id=None):
        try:
            configuration = self.store.load()
        except Exception as exc:
            raise PeerUnavailable("peer_configuration_unavailable") from exc
        if configuration is None:
            raise PeerRejected("peer_not_configured")
        if pair_id is not None and not hmac.compare_digest(configuration["pair_id"], pair_id):
            raise PeerRejected("stale_pairing_generation")
        return configuration

    def _request(self, configuration, method, path, body, content_type, timeout):
        connection = self.connection_factory(
            configuration["peer_node"]["address"],
            self.port,
            timeout=timeout,
            source_address=(configuration["local_node"]["address"], 0),
        )
        try:
            headers = {
                "Authorization": f"Bearer {configuration['secret']}",
                "Accept": "application/json",
                "Connection": "close",
            }
            if body is not None:
                headers["Content-Type"] = content_type
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            payload_bytes = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload_bytes) > MAX_RESPONSE_BYTES:
                raise PeerUnavailable("invalid_peer_response")
            if response.status != 200:
                if response.status >= 500 or response.status in {408, 429} or 300 <= response.status < 400:
                    raise PeerUnavailable("peer_temporarily_unavailable")
                code = "peer_rejected"
                try:
                    error = json.loads(payload_bytes.decode("utf-8")).get("error")
                    if isinstance(error, str) and _SAFE_ERROR.fullmatch(error):
                        code = error
                except (UnicodeError, ValueError, AttributeError):
                    pass
                raise PeerRejected(code)
            if response.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise PeerUnavailable("invalid_peer_response")
            try:
                payload = json.loads(payload_bytes.decode("utf-8"))
            except (UnicodeError, ValueError) as exc:
                raise PeerUnavailable("invalid_peer_response") from exc
            if not isinstance(payload, dict):
                raise PeerUnavailable("invalid_peer_response")
            return payload
        except (PeerUnavailable, PeerRejected):
            raise
        except (OSError, http.client.HTTPException, TimeoutError) as exc:
            raise PeerUnavailable("peer_unreachable") from exc
        finally:
            try:
                connection.close()
            except OSError:
                pass

    def send_voice(
        self,
        *,
        pair_id,
        message_id,
        recipient_device,
        reply_to,
        created_at,
        duration,
        audio_path,
    ):
        configuration = self._configuration(pair_id)
        if not hmac.compare_digest(configuration["peer_device"], recipient_device):
            raise PeerRejected("wrong_recipient")
        audio = _read_audio(audio_path)
        metadata = message_metadata(
            pair_id=configuration["pair_id"],
            origin_device=configuration["local_device"],
            recipient_device=recipient_device,
            message_id=message_id,
            reply_to=reply_to,
            created_at=created_at,
            duration=duration,
            audio=audio,
        )
        try:
            body = encode_message(metadata, audio)
            response = self._request(
                configuration,
                "POST",
                "/v1/messages",
                body,
                MESSAGE_CONTENT_TYPE,
                VOICE_TIMEOUT_SECONDS,
            )
            return validate_acceptance(response, metadata)
        except ProtocolError as exc:
            raise PeerRejected("invalid_peer_response") from exc

    def send_played(self, receipt):
        receipt = validate_receipt(receipt)
        configuration = self._configuration(receipt["pair_id"])
        if not hmac.compare_digest(receipt["origin_device"], configuration["local_device"]):
            raise PeerRejected("wrong_origin")
        if not hmac.compare_digest(receipt["recipient_device"], configuration["peer_device"]):
            raise PeerRejected("wrong_recipient")
        try:
            response = self._request(
                configuration,
                "POST",
                "/v1/receipts/played",
                encode_receipt(receipt),
                "application/json",
                RECEIPT_TIMEOUT_SECONDS,
            )
            return validate_receipt_acceptance(response, receipt)
        except ProtocolError as exc:
            raise PeerRejected("invalid_peer_response") from exc

    def health(self, *, pair_id=None):
        configuration = self._configuration(pair_id)
        payload = self._request(
            configuration, "GET", "/v1/health", None, None, HEALTH_TIMEOUT_SECONDS
        )
        expected = {
            "version": PROTOCOL_VERSION,
            "status": "ok",
            "pair_id": configuration["pair_id"],
        }
        if payload != expected:
            raise PeerUnavailable("invalid_peer_response")
        return payload
