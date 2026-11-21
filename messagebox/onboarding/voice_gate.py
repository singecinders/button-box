"""Narrow root gate for the onboarding voice-preview target."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from messagebox.onboarding.paths import ONBOARDING_ENABLED_PATH
from messagebox.onboarding.peer_setup import PeerSetup, VOICE_REQUEST_FILE
from messagebox.peer_config import PEER_FILE, PeerStore


VOICE_TARGET = "messagebox-onboarding-voice.target"


def requested(path=None):
    path = Path(path or VOICE_REQUEST_FILE)
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
        raise RuntimeError("voice request is unsafe")
    document = json.loads(path.read_text(encoding="utf-8"))
    if document != {"version": 1, "enabled": True}:
        raise RuntimeError("voice request is invalid")
    return True


def main(*, run=subprocess.run, peer_store=None, peer_setup=None):
    if os.geteuid() != 0:
        raise RuntimeError("voice gate requires root")
    if not Path(ONBOARDING_ENABLED_PATH).is_file():
        run(["systemctl", "stop", VOICE_TARGET], check=True)
        return 0
    request_path = Path(VOICE_REQUEST_FILE)
    if not request_path.exists():
        run(["systemctl", "stop", VOICE_TARGET], check=True)
        return 0
    try:
        if not requested(request_path):
            raise RuntimeError("voice request is invalid")
        configuration = (peer_store or PeerStore(PEER_FILE)).load()
        if configuration is None:
            raise RuntimeError("voice gate requires a configured peer")
        voice_state = (peer_setup or PeerSetup()).public_state_for(configuration)
        if voice_state.get("status") not in {"testing", "complete"}:
            raise RuntimeError("voice gate requires proof for the current peer")
        run(["systemctl", "start", VOICE_TARGET], check=True)
        return 0
    except Exception:
        run(["systemctl", "stop", VOICE_TARGET], check=False)
        raise


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"voice gate: {exc}", file=sys.stderr)
        raise SystemExit(1)
