"""Durable outbox transitions around the authenticated P2P client boundary."""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

from messagebox.peer_client import PeerRejected, PeerUnavailable
from messagebox.runtime_paths import RUNTIME_DIR


CONVERSION_TIMEOUT_SECONDS = 120


def opus_command(source, destination):
    return [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-loglevel",
        "error",
        "-i",
        os.fspath(source),
        "-c:a",
        "libopus",
        "-b:a",
        "32k",
        "-ar",
        "48000",
        "-ac",
        "1",
        os.fspath(destination),
    ]


def convert_to_opus(source, destination, *, run=subprocess.run):
    try:
        result = run(
            opus_command(source, destination),
            capture_output=True,
            text=True,
            timeout=CONVERSION_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


class PeerJobSender:
    def __init__(
        self,
        outbox,
        client,
        receipts,
        *,
        temporary_dir=RUNTIME_DIR / "guided-reply-tmp",
        converter=convert_to_opus,
        success_cue=None,
        acceptance_event=None,
    ):
        self.outbox = outbox
        self.client = client
        self.receipts = receipts
        self.temporary_dir = Path(temporary_dir)
        self.converter = converter
        self.success_cue = success_cue or (lambda: None)
        self.acceptance_event = acceptance_event or (lambda job: None)

    def _failed(self, job):
        self.outbox.set_state(job, "failed", increment_attempts=True)
        return "failed"

    def _retry(self, job):
        self.outbox.set_state(job, "pending")
        return "retry"

    def _validate_and_track(self, job):
        """Validate direction and correlate before any external side effect."""
        configuration = self.client.store.load()
        if configuration is None or configuration["pair_id"] != job.pair_id:
            raise PeerRejected("stale_pairing_generation")
        if configuration["local_device"] != job.origin_device:
            raise PeerRejected("wrong_origin")
        if configuration["peer_device"] != job.recipient:
            raise PeerRejected("wrong_recipient")
        if not self.receipts.track_sent(
            configuration,
            job.message_id,
            flow=job.flow_kind,
            sent_at=job.created_at,
        ) and not self.receipts.is_tracked(configuration, job.message_id):
            raise OSError("receipt correlation unavailable")

    def send(self, job):
        """Return sent/retry/failed; never expose transport output or reroute."""
        try:
            self._validate_and_track(job)
        except PeerRejected:
            return self._failed(job)
        except (OSError, ValueError, TypeError, KeyError):
            return "retry"

        self.temporary_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        ogg = self.temporary_dir / f"peer-{uuid.uuid4().hex}.ogg"
        try:
            if not self.converter(job.audio_path, ogg):
                return self._failed(job)
        except (OSError, ValueError, TypeError):
            return self._failed(job)
        try:
            try:
                job = self.outbox.set_state(job, "sending", increment_attempts=True)
            except OSError:
                return "retry"
            self.client.send_voice(
                pair_id=job.pair_id,
                message_id=job.message_id,
                recipient_device=job.recipient,
                reply_to=job.reply_to,
                created_at=job.created_at,
                duration=job.duration,
                audio_path=ogg,
            )
        except PeerUnavailable:
            return self._retry(job)
        except (PeerRejected, AttributeError, TypeError, ValueError):
            return self._failed(job)
        finally:
            ogg.unlink(missing_ok=True)

        try:
            self.acceptance_event(job)
        except (OSError, ValueError, TypeError):
            return self._retry(job)
        try:
            self.outbox.complete(job)
        except OSError:
            if job.path.exists():
                return self._retry(job)
        try:
            self.success_cue()
        except Exception:
            pass
        return "sent"


def _receipt_retry(outbox, job):
    try:
        outbox.set_pending(job)
    except OSError:
        # Normalize a crash between writing 'sending' and moving the job. Never
        # turn a local storage failure into a permanent remote rejection.
        outbox.recover_startup()
    return "retry"


def send_receipt_job(outbox, job, client):
    """Deliver one durable played receipt with the same retry semantics."""
    try:
        job = outbox.set_sending(job)
    except OSError:
        return _receipt_retry(outbox, job)
    except (ValueError, TypeError):
        outbox.set_failed(job)
        return "failed"
    try:
        client.send_played(job.receipt)
    except PeerUnavailable:
        return _receipt_retry(outbox, job)
    except PeerRejected:
        outbox.set_failed(job)
        return "failed"
    except OSError:
        return _receipt_retry(outbox, job)
    except (ValueError, TypeError):
        outbox.set_failed(job)
        return "failed"
    try:
        outbox.complete(job)
    except (OSError, ValueError):
        if not (outbox.sent / job.path.name).exists():
            return _receipt_retry(outbox, job)
    return "sent"
