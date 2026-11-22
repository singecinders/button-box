"""Request and execute the narrow onboarding-to-runtime handoff."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from messagebox.onboarding.paths import (
    MODE_RECONCILE_PENDING_PATH,
    MODE_TRANSITION_LOCK_PATH,
    ONBOARDING_COMPLETION_REQUEST_PATH,
    ONBOARDING_ENABLED_PATH,
)
from messagebox.onboarding.mode import (
    Mode,
    queue_reconcile,
    read_mode,
    remove_setup_marker,
    transition_lock,
    write_setup_marker,
)
from messagebox.onboarding.peer_setup import PeerSetup
from messagebox.peer_config import PeerStore


RUNTIME_TARGET = "messagebox.target"
RUNTIME_UNITS = (
    "messagebox-button.service",
    "messagebox-peer.service",
    "messagebox-dash.service",
)
LEGACY_UNITS = (
    "messagebox-sync.service",
    "messagebox-poller.service",
    "messagebox-nfc.service",
    "messagebox-onboarding-nfc.service",
    "messagebox-whatsapp-pairing.service",
)


def _unit_is_missing(result):
    if (result.stdout or "").strip().casefold() == "not-found":
        return True
    error = (result.stderr or "").casefold()
    return "unit" in error and any(
        message in error
        for message in ("not found", "could not be found", "does not exist", "no such file")
    )


def _retire_legacy_units(run):
    for unit in LEGACY_UNITS:
        enabled = run(
            ["systemctl", "is-enabled", unit],
            check=False,
            capture_output=True,
            text=True,
        )
        if enabled.returncode == 0:
            run(["systemctl", "disable", "--now", unit], check=True)
            continue
        status = (enabled.stdout or "").strip()
        if _unit_is_missing(enabled):
            continue
        if status in {"disabled", "static", "indirect", "generated", "transient"}:
            run(["systemctl", "stop", unit], check=True)
            run(["systemctl", "disable", unit], check=True)
            continue
        raise RuntimeError("legacy service state is unavailable")


def _atomic_json(path, document):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temporary = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            json.dump(document, handle, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def request_completion(path=ONBOARDING_COMPLETION_REQUEST_PATH):
    _atomic_json(path, {"version": 1, "complete": True})


def _valid_request(path=ONBOARDING_COMPLETION_REQUEST_PATH):
    path = Path(path)
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
        raise RuntimeError("completion request is unsafe")
    if json.loads(path.read_text(encoding="utf-8")) != {"version": 1, "complete": True}:
        raise RuntimeError("completion request is invalid")


def _restore_onboarding(enabled_path, *, run):
    write_setup_marker(enabled_path)
    run(["systemctl", "daemon-reload"], check=False)
    run(["systemctl", "stop", RUNTIME_TARGET], check=False)
    run(["systemctl", "start", "comitup.service"], check=False)


def complete(
    *,
    request_path=ONBOARDING_COMPLETION_REQUEST_PATH,
    enabled_path=ONBOARDING_ENABLED_PATH,
    peer_store=None,
    peer_setup=None,
    run=subprocess.run,
    sleep=time.sleep,
    response_grace=3.0,
    lock_path=MODE_TRANSITION_LOCK_PATH,
    pending_path=MODE_RECONCILE_PENDING_PATH,
    marker_uid=0,
    lock_uid=None,
):
    if os.geteuid() != 0:
        raise RuntimeError("completion gate requires root")
    peer_store = peer_store or PeerStore()
    peer_setup = peer_setup or PeerSetup()
    with transition_lock(lock_path, trusted_uid=lock_uid), peer_store.read_lock():
        _valid_request(request_path)
        enabled_path = Path(enabled_path)
        if read_mode(enabled_path, trusted_uid=marker_uid) is not Mode.SETUP:
            raise RuntimeError("onboarding gate is unavailable")
        configuration = peer_store.load()
        if configuration is None:
            raise RuntimeError("peer pairing is incomplete")
        voice_state = peer_setup.public_state_for(configuration)
        if not isinstance(voice_state, dict) or voice_state.get("status") != "complete":
            raise RuntimeError("peer voice test is incomplete")
        sleep(response_grace)
        # The shared read lock blocks unpair/replacement through final startup.
        voice_state = peer_setup.public_state_for(configuration)
        if voice_state.get("status") != "complete":
            raise RuntimeError("peer voice test changed during completion")
        queue_reconcile(run=run, pending_path=pending_path, reason="completion")
        removed_gate = False
        try:
            _retire_legacy_units(run)
            run(["systemctl", "enable", *RUNTIME_UNITS], check=True)
            run(
                ["systemctl", "stop", "messagebox-onboarding-voice.target"],
                check=True,
            )
            remove_setup_marker(enabled_path)
            removed_gate = True
            run(["systemctl", "daemon-reload"], check=True)
            run(["systemctl", "stop", "comitup.service"], check=True)
            # Comitup's mDNS records disappear on exit. Let Avahi republish the
            # hostname before the dashboard takes over, including its IPv4 record.
            run(["systemctl", "restart", "avahi-daemon.service"], check=True)
            run(["systemctl", "start", RUNTIME_TARGET], check=True)
            Path(request_path).unlink(missing_ok=True)
        except (OSError, subprocess.SubprocessError):
            if removed_gate:
                _restore_onboarding(enabled_path, run=run)
            raise


def main():
    complete()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print(f"completion gate: {exc}", file=os.sys.stderr)
        raise SystemExit(1)
