#!/bin/sh
# Install only Button Box's dedicated peer-chain, leaving other firewall tables intact.
set -eu

/usr/sbin/nft list table inet messagebox_peer >/dev/null 2>&1 || \
  /usr/sbin/nft add table inet messagebox_peer
/usr/sbin/nft -f /etc/nftables.d/messagebox-peer.nft
