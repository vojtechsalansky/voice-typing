# Voice Typing

System-wide voice dictation tool for Linux (X11 & Wayland). Press a hotkey, speak, and the transcribed text is typed into the active window.

Uses [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (CTranslate2) for fast local speech-to-text with GPU acceleration.

## Features

- **Global hotkey** (default `Ctrl+Space`) works in any application
- **System tray** indicator with model/language switching
- **Wayland & X11** support (clipboard paste via `wl-copy`/`xclip` + evdev UInput)
- **Multiple Whisper models**: tiny, base, small, medium, large-v3
- **Multi-language**: Czech, English, German, Slovak, auto-detect
- **GPU/CPU**: CUDA float16 or CPU int8, switchable at runtime
- **Pause/resume**: unload model to free GPU memory

## Requirements

- Ubuntu 22.04+ / Debian 12+
- Python 3.10+
- NVIDIA GPU with CUDA (recommended) or CPU-only mode
- User must be in the `input` group (for global hotkey)

## Installation

```bash
git clone https://github.com/salonvoj/voice-typing.git
cd voice-typing
chmod +x install.sh
./install.sh
```

The install script will:
1. Install system dependencies (`portaudio`, `libgirepository`, `ayatana-appindicator`, `wl-clipboard`, etc.)
2. Create a Python venv with system site packages
3. Install Python dependencies (`faster-whisper`, `PyAudio`, `evdev`)
4. Add your user to the `input` group (log out/in required)

## Usage

### Tray application (recommended)

```bash
./vtt
```

Shows a system tray icon. Right-click for model/language/device settings. `Ctrl+Space` to toggle recording.

### Daemon (headless)

```bash
./vtd --model large-v3 --language cs --hotkey ctrl+space
```

### Interactive (terminal)

```bash
./vt --model large-v3 --language cs
```

Press Enter to start/stop recording. Transcribed text is typed into the active window after a 2s delay.

### Options

| Option | Default | Values |
|--------|---------|--------|
| `--model` | `large-v3` | `tiny`, `base`, `small`, `medium`, `large-v3` |
| `--language` | `cs` | `cs`, `en`, `de`, `sk`, `auto` |
| `--device` | `cuda` | `cuda`, `cpu` |
| `--hotkey` | `ctrl+space` | any combo, e.g. `f9`, `super+v`, `ctrl+shift+v` |

### Autostart

Copy the desktop file and edit the path:

```bash
mkdir -p ~/.config/autostart
cp voice-typing.desktop ~/.config/autostart/
sed -i "s|INSTALL_DIR|$(pwd)|" ~/.config/autostart/voice-typing.desktop
```

## Architecture

| File | Description |
|------|-------------|
| `voice-type.py` | Interactive terminal version |
| `voice-typing-daemon.py` | Headless daemon with hotkey |
| `voice-typing-tray.py` | GTK tray app with hotkey + menu |
| `vt`, `vtd`, `vtt` | Launcher scripts (activate venv) |
| `icons/` | SVG tray icons (idle/recording/transcribing) |

## License

MIT
