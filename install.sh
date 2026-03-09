#!/bin/bash
# Voice Typing — installation script for Ubuntu/Debian
set -e

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== Voice Typing Installer ==="
echo ""

# System dependencies
echo "Installing system dependencies..."
sudo apt-get update -qq
sudo apt-get install -y \
    python3-venv python3-dev \
    portaudio19-dev \
    libgirepository1.0-dev gir1.2-ayatanaappindicator3-0.1 \
    wl-clipboard xclip xdotool \
    libnotify-bin

# Create venv with system site packages (needed for PyGObject/GTK)
if [ ! -d "venv" ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv --system-site-packages venv
fi

echo "Installing Python dependencies..."
venv/bin/pip install --upgrade pip
venv/bin/pip install -r requirements.txt

# Add user to input group (needed for global hotkey via evdev)
if ! groups "$USER" | grep -q '\binput\b'; then
    echo "Adding $USER to 'input' group (needed for global hotkey)..."
    sudo usermod -aG input "$USER"
    echo "NOTE: Log out and back in for group change to take effect."
fi

# Make scripts executable
chmod +x vt vtd vtt voice-type.py voice-typing-daemon.py voice-typing-tray.py

echo ""
echo "=== Installation complete ==="
echo ""
echo "Usage:"
echo "  ./vt   — interactive voice typing (terminal)"
echo "  ./vtd  — daemon with global hotkey (background)"
echo "  ./vtt  — tray app with global hotkey (recommended)"
echo ""
echo "Options: --model {tiny,base,small,medium,large-v3} --language {cs,en,de,sk,auto} --hotkey ctrl+space"
echo ""
echo "To autostart on login, copy the desktop file:"
echo "  mkdir -p ~/.config/autostart"
echo "  cp voice-typing.desktop ~/.config/autostart/"
echo "  (edit the Exec path inside to match your install location)"
