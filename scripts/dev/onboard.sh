#!/bin/sh
# Standalone developer workflow for configuring an installed prototype.
# Installed command: messagebox-dev-onboard
set -eu

ENV_FILE=/etc/messagebox/env
ENV_EXAMPLE=/etc/messagebox/env.example
MESSAGEBOXCTL=/usr/local/bin/messageboxctl
HARDWARE_TEST=/opt/messagebox/dev/hardware-test.sh

usage() {
  cat <<'EOF'
Usage: messagebox-dev-onboard

Standalone developer workflow. Verifies Tailscale enrollment, guides fixed-peer
pairing and the two-way voice proof, tests hardware, and optionally starts the
peer-to-peer services. This script does not configure Wi-Fi and is not a
continuation of the browser onboarding flow.
EOF
}

die() {
  echo "error: $1" >&2
  exit 1
}

confirm() {
  prompt=$1
  default=${2:-yes}
  while true; do
    if [ "$default" = "yes" ]; then
      printf '%s [Y/n] ' "$prompt"
    else
      printf '%s [y/N] ' "$prompt"
    fi
    IFS= read -r answer || exit 1
    case "$answer" in
      "") [ "$default" = "yes" ] && return 0 || return 1 ;;
      y|Y|yes|YES|Yes) return 0 ;;
      n|N|no|NO|No) return 1 ;;
      *) echo "Please answer yes or no." ;;
    esac
  done
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  "") ;;
  *) usage >&2; exit 2 ;;
esac

[ -t 0 ] && [ -t 1 ] || die "onboarding requires an interactive terminal"
[ "$(id -u)" -ne 0 ] || die "run as a sudo-capable administrator, not root"
sudo test -f "$ENV_EXAMPLE" || die "installation is incomplete; missing $ENV_EXAMPLE"
for path in "$MESSAGEBOXCTL" "$HARDWARE_TEST" /etc/systemd/system/messagebox-peer.service; do
  [ -e "$path" ] || die "installation is incomplete; missing $path"
done
if ! sudo test -f "$ENV_FILE"; then
  sudo install -o root -g messagebox -m 0640 "$ENV_EXAMPLE" "$ENV_FILE"
fi

# Ghostty's terminfo is not present on a default Raspberry Pi OS image.
case "${TERM:-}" in
  ""|xterm-ghostty) TERM=xterm-256color; export TERM ;;
esac

sudo "$MESSAGEBOXCTL" stop

printf '\n1. Verify Tailscale\n'
if ! tailscale status --self=true --peers=false >/dev/null 2>&1; then
  if confirm "Enroll this box in your private tailnet now?" yes; then
    sudo tailscale up --hostname="$(hostname)"
  else
    die "Tailscale enrollment is required before fixed-peer pairing"
  fi
fi
if ! tailscale status --self=true --peers=false >/dev/null 2>&1; then
  die "Tailscale is installed but this box is not enrolled"
fi
printf '%s\n' \
  'Tailscale is enrolled.' \
  'In the admin console, allow only the two intended boxes to reach TCP ports 8765 (messaging) and 8766 (pairing) on each other.' \
  'Do not grant those ports to support computers or other tailnet members. You may remove 8766 after pairing.'

printf '\n2. Pair the two boxes and prove two-way voice\n'
printf '%s\n' \
  'Open the Button Box dashboard in each household.' \
  'On one box choose Create a pairing offer. On the other, paste the one-time phrase.' \
  'Then record, play, and reply to a voice message as directed.' \
  'Do not proceed until the dashboard reports that both directions are proven.'
confirm "Is the fixed peer paired and the voice proof complete?" yes

sudo -u messagebox -H env PYTHONPATH=/opt/messagebox python3 - <<'PY'
from messagebox.onboarding.peer_setup import PeerSetup
from messagebox.peer_config import PeerStore

configuration = PeerStore().load()
if configuration is None:
    raise SystemExit("No fixed peer is configured")
if PeerSetup().public_state_for(configuration)["status"] != "complete":
    raise SystemExit("The fixed-peer voice proof is incomplete")
PY

printf '\n3. Test hardware\n'
HARDWARE_OVERRIDE=0
if confirm "Run the interactive hardware test now?" yes; then
  if ! sudo -u messagebox -H "$HARDWARE_TEST"; then
    printf '%s\n' '' 'One or more hardware checks failed.'
    if confirm "Continue and allow service startup despite failed hardware checks?" no; then
      HARDWARE_OVERRIDE=1
    else
      echo "Services were left stopped. Fix the hardware and rerun messagebox-dev-onboard."
      exit 0
    fi
  fi
fi

printf '\n4. Start Button Box\n'
if [ "$HARDWARE_OVERRIDE" -ne 1 ] &&
   ! confirm "Enable the peer services and start Button Box?" yes; then
  echo "Services were not enabled or started."
  exit 0
fi

sudo "$MESSAGEBOXCTL" enable button peer dashboard
sudo "$MESSAGEBOXCTL" start
sleep 2
FAILED_UNITS=""
for unit in messagebox-button.service messagebox-peer.service messagebox-dash.service; do
  if ! systemctl is-active --quiet "$unit"; then
    FAILED_UNITS="$FAILED_UNITS $unit"
  fi
done
if [ -n "$FAILED_UNITS" ]; then
  "$MESSAGEBOXCTL" status
  # shellcheck disable=SC2086
  sudo "$MESSAGEBOXCTL" disable button peer dashboard
  die "services failed to start:$FAILED_UNITS"
fi
"$MESSAGEBOXCTL" services
printf '%s\n' '' \
  'Fixed-peer messaging is active. Keep the two-node ACL and Tailscale key expiry settings under periodic review.'
