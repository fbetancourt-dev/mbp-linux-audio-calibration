#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_DIR="$HOME/.config/mbp-audio-backup-$(date +%Y%m%d_%H%M%S)"

echo "Creating backup in $BACKUP_DIR..."
mkdir -p "$BACKUP_DIR"
[ -d "$HOME/.config/pipewire" ] && cp -a "$HOME/.config/pipewire" "$BACKUP_DIR/"
[ -d "$HOME/.config/wireplumber" ] && cp -a "$HOME/.config/wireplumber" "$BACKUP_DIR/"

mkdir -p "$HOME/.config/pipewire/pipewire.conf.d" "$HOME/.config/wireplumber/main.lua.d"
cp "$REPO_DIR/configs/pipewire/10-min-quantum.conf" "$HOME/.config/pipewire/pipewire.conf.d/"
cp "$REPO_DIR/configs/pipewire/20-mbp-speaker-eq.conf" "$HOME/.config/pipewire/pipewire.conf.d/"
cp "$REPO_DIR/configs/wireplumber/51-alsa-headroom.lua" "$HOME/.config/wireplumber/main.lua.d/"

echo "Masking fluidsynth.service to prevent forced QUANT=64 XRUNs..."
systemctl --user mask --now fluidsynth.service || true

echo "Installing udev and modprobe rules (requires sudo)..."
sudo cp "$REPO_DIR/configs/udev/90-hda-intel-pm.rules" /etc/udev/rules.d/
sudo cp "$REPO_DIR/configs/modprobe/audio_disable_powersave.conf" /etc/modprobe.d/
sudo udevadm control --reload-rules
sudo udevadm trigger --action=change /sys/bus/pci/devices/0000:00:1b.0 || true

echo "Restarting PipeWire and WirePlumber..."
systemctl --user restart pipewire pipewire-pulse wireplumber
echo "Done. Select 'MacBook Pro Speakers (Bass Calibrated EQ)' as your output sink."
