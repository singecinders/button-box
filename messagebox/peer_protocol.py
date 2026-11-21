"""Versioned, bounded wire objects for the two-box voice protocol."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import struct

from messagebox.peer_config import PeerConfigError, tailscale_address


PROTOCOL_VERSION = 1
MESSAGE_CONTENT_TYPE = "application/vnd.messagebox.message+octet-stream"
MAX_METADATA_BYTES = 16 * 1024
MAX_AUDIO_BYTES = 2 * 1024 * 1024
MAX_MESSAGE_BYTES = 4 + MAX_METADATA_BYTES + MAX_AUDIO_BYTES
MAX_RECEIPT_BYTES = 4096
MAX_RESPONSE_BYTES = 4096
MAX_DURATION_SECONDS = 120.0
_ID = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_MESSAGE_KEYS = {
    "version",
    "pair_id",
    "origin_device",
    "recipient_device",
    "message_id",
    "reply_to",
    "created_at",
    "media_type",
    "duration",
    "size",
    "sha256",
}
_RECEIPT_KEYS = {
    "version",
    "pair_id",
    "origin_device",
    "recipient_device",
    "message_id",
    "played_at",
}


class ProtocolError(ValueError):
    """A permanent, safe-to-report protocol rejection."""

    def __init__(self, code="invalid_request"):
        super().__init__(code)
        self.code = code


def _id(value, field):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ProtocolError(f"invalid_{field}")
    return value


def _time(value, field):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ProtocolError(f"invalid_{field}")
    return value


def _common(document, keys, time_field):
    if not isinstance(document, dict) or set(document) != keys:
        raise ProtocolError("invalid_schema")
    if document["version"] != PROTOCOL_VERSION or type(document["version"]) is not int:
        raise ProtocolError("unsupported_version")
    for field in ("pair_id", "origin_device", "recipient_device", "message_id"):
        _id(document[field], field)
    if document["origin_device"] == document["recipient_device"]:
        raise ProtocolError("invalid_recipient_device")
    _time(document[time_field], time_field)


def validate_message_metadata(document):
    _common(document, _MESSAGE_KEYS, "created_at")
    reply_to = document["reply_to"]
    if reply_to is not None:
        _id(reply_to, "reply_to")
        if reply_to == document["message_id"]:
            raise ProtocolError("invalid_reply_to")
    if document["media_type"] != "ogg-opus":
        raise ProtocolError("unsupported_media")
    duration = document["duration"]
    if (
        type(duration) not in (int, float)
        or not math.isfinite(duration)
        or not 0 < duration <= MAX_DURATION_SECONDS
    ):
        raise ProtocolError("invalid_duration")
    if type(document["size"]) is not int or not 1 <= document["size"] <= MAX_AUDIO_BYTES:
        raise ProtocolError("invalid_size")
    if not isinstance(document["sha256"], str) or not _SHA256.fullmatch(document["sha256"]):
        raise ProtocolError("invalid_sha256")
    return dict(document)


def message_metadata(
    *,
    pair_id,
    origin_device,
    recipient_device,
    message_id,
    reply_to,
    created_at,
    duration,
    audio,
):
    if not isinstance(audio, bytes) or not audio:
        raise ProtocolError("invalid_size")
    return validate_message_metadata(
        {
            "version": PROTOCOL_VERSION,
            "pair_id": pair_id,
            "origin_device": origin_device,
            "recipient_device": recipient_device,
            "message_id": message_id,
            "reply_to": reply_to,
            "created_at": created_at,
            "media_type": "ogg-opus",
            "duration": duration,
            "size": len(audio),
            "sha256": hashlib.sha256(audio).hexdigest(),
        }
    )


def encode_message(metadata, audio):
    metadata = validate_message_metadata(metadata)
    if not isinstance(audio, bytes) or len(audio) != metadata["size"]:
        raise ProtocolError("invalid_size")
    if not hmac.compare_digest(hashlib.sha256(audio).hexdigest(), metadata["sha256"]):
        raise ProtocolError("digest_mismatch")
    encoded = json.dumps(
        metadata, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(encoded) > MAX_METADATA_BYTES:
        raise ProtocolError("metadata_too_large")
    return struct.pack(">I", len(encoded)) + encoded + audio


def decode_message(body):
    if not isinstance(body, bytes) or not 4 <= len(body) <= MAX_MESSAGE_BYTES:
        raise ProtocolError("invalid_size")
    metadata_size = struct.unpack(">I", body[:4])[0]
    if not 2 <= metadata_size <= MAX_METADATA_BYTES:
        raise ProtocolError("metadata_too_large")
    end = 4 + metadata_size
    if end >= len(body):
        raise ProtocolError("invalid_size")
    try:
        metadata = json.loads(body[4:end].decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ProtocolError("invalid_metadata") from exc
    metadata = validate_message_metadata(metadata)
    audio = body[end:]
    if len(audio) != metadata["size"]:
        raise ProtocolError("invalid_size")
    if not hmac.compare_digest(hashlib.sha256(audio).hexdigest(), metadata["sha256"]):
        raise ProtocolError("digest_mismatch")
    return metadata, audio


def validate_envelope(document, configuration):
    """Bind a validated envelope to the sole pair and its exact direction."""
    try:
        expected_pair = configuration["pair_id"]
        expected_origin = configuration["peer_device"]
        expected_recipient = configuration["local_device"]
    except (KeyError, TypeError) as exc:
        raise ProtocolError("peer_unavailable") from exc
    if not hmac.compare_digest(document["pair_id"], expected_pair):
        raise ProtocolError("wrong_pair")
    if not hmac.compare_digest(document["origin_device"], expected_origin):
        raise ProtocolError("wrong_origin")
    if not hmac.compare_digest(document["recipient_device"], expected_recipient):
        raise ProtocolError("wrong_recipient")


def validate_remote_address(remote_address, configuration):
    try:
        supplied = tailscale_address(remote_address)
        expected = configuration["peer_node"]["address"]
    except (PeerConfigError, KeyError, TypeError) as exc:
        raise ProtocolError("wrong_source") from exc
    if supplied != expected:
        raise ProtocolError("wrong_source")
    return supplied


def valid_authorization(configuration, supplied):
    if not isinstance(supplied, str):
        return False
    scheme, separator, credential = supplied.partition(" ")
    if scheme != "Bearer" or not separator or not credential or credential != credential.strip():
        return False
    try:
        expected = configuration["secret"]
    except (KeyError, TypeError):
        return False
    return hmac.compare_digest(credential, expected)


def validate_receipt(document):
    _common(document, _RECEIPT_KEYS, "played_at")
    return dict(document)


def encode_receipt(document):
    document = validate_receipt(document)
    encoded = json.dumps(
        document, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(encoded) > MAX_RECEIPT_BYTES:
        raise ProtocolError("receipt_too_large")
    return encoded


def decode_receipt(body):
    if not isinstance(body, bytes) or not body or len(body) > MAX_RECEIPT_BYTES:
        raise ProtocolError("invalid_size")
    try:
        document = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ProtocolError("invalid_receipt") from exc
    return validate_receipt(document)


def acceptance(metadata):
    metadata = validate_message_metadata(metadata)
    return {
        "version": PROTOCOL_VERSION,
        "status": "accepted",
        "pair_id": metadata["pair_id"],
        "message_id": metadata["message_id"],
        "sha256": metadata["sha256"],
    }


def validate_acceptance(document, metadata):
    metadata = validate_message_metadata(metadata)
    if not isinstance(document, dict) or document != acceptance(metadata):
        raise ProtocolError("invalid_acknowledgement")
    return document


def receipt_acceptance(receipt):
    receipt = validate_receipt(receipt)
    return {
        "version": PROTOCOL_VERSION,
        "status": "accepted",
        "pair_id": receipt["pair_id"],
        "message_id": receipt["message_id"],
    }


def validate_receipt_acceptance(document, receipt):
    receipt = validate_receipt(receipt)
    if not isinstance(document, dict) or document != receipt_acceptance(receipt):
        raise ProtocolError("invalid_acknowledgement")
    return document
