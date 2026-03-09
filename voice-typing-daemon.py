#!/usr/bin/env python3
"""Voice Typing Daemon — system-wide hotkey to dictate into any window.

Works on both X11 and Wayland using evdev for key capture.
Requires user to be in 'input' group: sudo usermod -aG input $USER

Press hotkey combo to toggle recording.
Desktop notifications show recording status.
Transcription is typed into the active window via clipboard paste.

Usage:
    voice-typing-daemon.py [--model MODEL] [--language LANG] [--device DEVICE] [--hotkey COMBO]

Hotkey examples:
    --hotkey ctrl+space        (default)
    --hotkey ctrl+shift+v
    --hotkey super+v
    --hotkey f9
"""

import argparse
import os
import subprocess
import tempfile
import threading
import time
import wave

import evdev
from evdev import ecodes
import pyaudio

MODELS = {
    'tiny': '~1 GB',
    'base': '~1 GB',
    'small': '~2 GB',
    'medium': '~5 GB',
    'large-v3': '~6 GB',
}

RATE = 16000
CHANNELS = 1
CHUNK = 1024
FORMAT = pyaudio.paInt16

# Key name → evdev ecodes
KEY_MAP = {
    # Modifiers
    'ctrl': {ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL},
    'shift': {ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT},
    'alt': {ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT},
    'super': {ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA},
    # Function keys
    'f1': {ecodes.KEY_F1}, 'f2': {ecodes.KEY_F2}, 'f3': {ecodes.KEY_F3},
    'f4': {ecodes.KEY_F4}, 'f5': {ecodes.KEY_F5}, 'f6': {ecodes.KEY_F6},
    'f7': {ecodes.KEY_F7}, 'f8': {ecodes.KEY_F8}, 'f9': {ecodes.KEY_F9},
    'f10': {ecodes.KEY_F10}, 'f11': {ecodes.KEY_F11}, 'f12': {ecodes.KEY_F12},
    # Special keys
    'space': {ecodes.KEY_SPACE},
    'tab': {ecodes.KEY_TAB},
    'enter': {ecodes.KEY_ENTER},
    'scroll_lock': {ecodes.KEY_SCROLLLOCK},
    'pause': {ecodes.KEY_PAUSE},
    # Letters
    'a': {ecodes.KEY_A}, 'b': {ecodes.KEY_B}, 'c': {ecodes.KEY_C},
    'd': {ecodes.KEY_D}, 'e': {ecodes.KEY_E}, 'f': {ecodes.KEY_F},
    'g': {ecodes.KEY_G}, 'h': {ecodes.KEY_H}, 'i': {ecodes.KEY_I},
    'j': {ecodes.KEY_J}, 'k': {ecodes.KEY_K}, 'l': {ecodes.KEY_L},
    'm': {ecodes.KEY_M}, 'n': {ecodes.KEY_N}, 'o': {ecodes.KEY_O},
    'p': {ecodes.KEY_P}, 'q': {ecodes.KEY_Q}, 'r': {ecodes.KEY_R},
    's': {ecodes.KEY_S}, 't': {ecodes.KEY_T}, 'u': {ecodes.KEY_U},
    'v': {ecodes.KEY_V}, 'w': {ecodes.KEY_W}, 'x': {ecodes.KEY_X},
    'y': {ecodes.KEY_Y}, 'z': {ecodes.KEY_Z},
}

MODIFIER_NAMES = {'ctrl', 'shift', 'alt', 'super'}


def parse_hotkey(hotkey_str: str):
    """Parse hotkey string into (modifier groups list, trigger key codes set)."""
    parts = [p.strip().lower() for p in hotkey_str.split('+')]
    modifiers = []
    trigger = None

    for i, part in enumerate(parts):
        if part not in KEY_MAP:
            raise ValueError(f'Unknown key: "{part}"')
        if part in MODIFIER_NAMES and i < len(parts) - 1:
            modifiers.append(KEY_MAP[part])
        else:
            trigger = KEY_MAP[part]

    if trigger is None:
        raise ValueError(f'Hotkey must have a trigger key: {hotkey_str}')

    return modifiers, trigger


def find_keyboards():
    """Find all keyboard input devices."""
    keyboards = []
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        caps = dev.capabilities(verbose=False)
        if ecodes.EV_KEY in caps:
            keys = caps[ecodes.EV_KEY]
            if ecodes.KEY_A in keys and ecodes.KEY_SPACE in keys:
                keyboards.append(dev)
                print(f'  Found keyboard: {dev.name} ({dev.path})')
    return keyboards


def notify(title: str, body: str = '', urgency: str = 'normal', timeout_ms: int = 3000,
           icon: str = ''):
    """Send a desktop notification."""
    cmd = [
        'notify-send',
        '--app-name=Voice Typing',
        f'--urgency={urgency}',
        f'--expire-time={timeout_ms}',
        '--hint=string:x-canonical-private-synchronous:voice-typing',
    ]
    if icon:
        cmd.extend(['--icon', icon])
    cmd.append(title)
    if body:
        cmd.append(body)
    try:
        subprocess.run(cmd, timeout=5)
    except Exception:
        pass


def paste_text(text: str):
    """Paste text into the active window via clipboard.

    ydotool type doesn't handle Unicode/diacritics (works at keycode level).
    Clipboard + simulated Ctrl+V is the only reliable method on Wayland for
    non-ASCII text (Czech, etc.).
    """
    session = os.environ.get('XDG_SESSION_TYPE', 'x11')

    # Save current clipboard (best effort)
    old_clipboard = None
    try:
        if session == 'wayland':
            r = subprocess.run(
                ['wl-paste', '--no-newline'],
                capture_output=True, text=True, timeout=2,
            )
            if r.returncode == 0:
                old_clipboard = r.stdout
    except Exception:
        pass

    # Copy transcribed text to clipboard
    try:
        if session == 'wayland':
            proc = subprocess.Popen(['wl-copy'], stdin=subprocess.PIPE)
            proc.communicate(input=text.encode('utf-8'), timeout=5)
        else:
            proc = subprocess.Popen(
                ['xclip', '-selection', 'clipboard'],
                stdin=subprocess.PIPE,
            )
            proc.communicate(input=text.encode('utf-8'), timeout=5)
    except Exception as e:
        print(f'Failed to copy to clipboard: {e}')
        return

    # Wait for clipboard to be ready
    time.sleep(0.2)

    # Detect if active window is a terminal (needs Ctrl+Shift+V instead of Ctrl+V)
    is_terminal = False
    try:
        result = subprocess.run(
            ['xdotool', 'getactivewindow', 'getwindowname'],
            capture_output=True, text=True, timeout=2,
        )
        wname = result.stdout.strip().lower()
        terminal_names = [
            'terminal', 'konsole', 'kitty', 'alacritty', 'wezterm',
            'foot', 'tilix', 'terminator', 'gnome-terminal', 'xterm',
            'claude', 'bash', 'zsh', 'fish', 'tmux',
        ]
        is_terminal = any(t in wname for t in terminal_names)
        if is_terminal:
            print(f'Detected terminal window: "{result.stdout.strip()}"')
    except Exception:
        pass

    # Simulate a single paste keystroke via evdev UInput
    try:
        import evdev as evdev_mod
        # Create UInput without repeat capability to prevent double-paste
        ui = evdev_mod.UInput(
            events={ecodes.EV_KEY: [ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTSHIFT, ecodes.KEY_V]},
        )
        time.sleep(0.05)  # let uinput device register

        if is_terminal:
            # Ctrl+Shift+V for terminals
            ui.write(ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 1)
            ui.write(ecodes.EV_KEY, ecodes.KEY_LEFTSHIFT, 1)
            ui.syn()
            time.sleep(0.05)
            ui.write(ecodes.EV_KEY, ecodes.KEY_V, 1)
            ui.syn()
            time.sleep(0.05)
            ui.write(ecodes.EV_KEY, ecodes.KEY_V, 0)
            ui.syn()
            time.sleep(0.05)
            ui.write(ecodes.EV_KEY, ecodes.KEY_LEFTSHIFT, 0)
            ui.write(ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 0)
            ui.syn()
        else:
            # Ctrl+V for normal apps
            ui.write(ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 1)
            ui.syn()
            time.sleep(0.05)
            ui.write(ecodes.EV_KEY, ecodes.KEY_V, 1)
            ui.syn()
            time.sleep(0.05)
            ui.write(ecodes.EV_KEY, ecodes.KEY_V, 0)
            ui.syn()
            time.sleep(0.05)
            ui.write(ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 0)
            ui.syn()

        time.sleep(0.05)
        ui.close()

        paste_combo = 'Ctrl+Shift+V' if is_terminal else 'Ctrl+V'
        print(f'Pasted via clipboard + evdev UInput {paste_combo}.')
    except Exception as e:
        print(f'evdev UInput paste failed: {e}, trying ydotool fallback...')
        try:
            if is_terminal:
                subprocess.run(
                    ['ydotool', 'key', '29:1', '42:1', '47:1', '47:0', '42:0', '29:0'],
                    timeout=5,
                )
            else:
                subprocess.run(
                    ['ydotool', 'key', '29:1', '47:1', '47:0', '29:0'],
                    timeout=5,
                )
            print('Pasted via clipboard + ydotool.')
        except Exception as e2:
            print(f'All paste methods failed: {e2}')
            return

    # Restore old clipboard after delay
    if old_clipboard is not None:
        def _restore():
            time.sleep(3)
            try:
                if session == 'wayland':
                    proc = subprocess.Popen(['wl-copy'], stdin=subprocess.PIPE)
                    proc.communicate(input=old_clipboard.encode('utf-8'), timeout=5)
            except Exception:
                pass
        threading.Thread(target=_restore, daemon=True).start()


class VoiceTypingDaemon:
    def __init__(self, model_name: str, language: str, device: str, hotkey_str: str):
        self.model_name = model_name
        self.language = language
        self.device = device
        self.hotkey_str = hotkey_str
        self.hotkey_modifiers, self.hotkey_trigger = parse_hotkey(hotkey_str)

        self.model = None
        self.recording = False
        self.transcribing = False
        self.audio_frames = []
        self.pa = None
        self.stream = None
        self.record_thread = None
        self._lock = threading.Lock()
        self._pressed_keys = set()

    def load_model(self):
        from faster_whisper import WhisperModel
        compute_type = 'float16' if self.device == 'cuda' else 'int8'
        print(f'Loading model "{self.model_name}" on {self.device} ({compute_type})...')
        self.model = WhisperModel(
            self.model_name,
            device=self.device,
            compute_type=compute_type,
        )
        print('Model loaded.')

    def _check_hotkey(self, key_code) -> bool:
        if key_code not in self.hotkey_trigger:
            return False
        for mod_group in self.hotkey_modifiers:
            if not (mod_group & self._pressed_keys):
                return False
        return True

    def start_recording(self):
        self.audio_frames = []
        self.pa = pyaudio.PyAudio()
        self.stream = self.pa.open(
            format=FORMAT,
            channels=CHANNELS,
            rate=RATE,
            input=True,
            frames_per_buffer=CHUNK,
        )
        self.recording = True

        def _record():
            while self.recording:
                try:
                    data = self.stream.read(CHUNK, exception_on_overflow=False)
                    self.audio_frames.append(data)
                except OSError:
                    pass

        self.record_thread = threading.Thread(target=_record, daemon=True)
        self.record_thread.start()

    def stop_recording(self) -> str:
        self.recording = False
        if self.record_thread:
            self.record_thread.join(timeout=2)

        if self.stream:
            self.stream.stop_stream()
            self.stream.close()
        if self.pa:
            sample_width = self.pa.get_sample_size(FORMAT)
            self.pa.terminate()

        if not self.audio_frames:
            return None

        tmp = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)
        with wave.open(tmp.name, 'wb') as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(sample_width)
            wf.setframerate(RATE)
            wf.writeframes(b''.join(self.audio_frames))

        duration = len(self.audio_frames) * CHUNK / RATE
        print(f'Recorded {duration:.1f}s audio.')
        return tmp.name

    def transcribe(self, audio_path: str) -> str:
        kwargs = dict(
            beam_size=5,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=500),
        )
        if self.language != 'auto':
            kwargs['language'] = self.language
        segments, info = self.model.transcribe(audio_path, **kwargs)
        text = ' '.join(seg.text.strip() for seg in segments)
        if self.language == 'auto':
            print(f'Detected language: {info.language} ({info.language_probability:.0%})')
        return text.strip()

    def on_hotkey_toggle(self):
        with self._lock:
            if self.transcribing:
                return

            if not self.recording:
                self.start_recording()
                notify(
                    '🔴 RECORDING',
                    f'Speak now. Press {self.hotkey_str} to stop.',
                    'critical', 0, 'audio-input-microphone',
                )
                print('Recording started.')
            else:
                self.transcribing = True
                notify('⏳ Transcribing...', '', 'low', 5000)
                print('Recording stopped. Transcribing...')

                audio_path = self.stop_recording()
                if audio_path is None:
                    notify('Voice Typing', 'No audio captured', 'low', 2000)
                    self.transcribing = False
                    return

                threading.Thread(
                    target=self._transcribe_and_type,
                    args=(audio_path,),
                    daemon=True,
                ).start()

    def _transcribe_and_type(self, audio_path: str):
        try:
            text = self.transcribe(audio_path)
        finally:
            os.unlink(audio_path)

        if not text:
            notify('Voice Typing', 'No speech detected', 'low', 2000)
            print('No speech detected.')
            self.transcribing = False
            return

        print(f'Transcribed: {text}')
        notify('✅ Done', text[:100], 'low', 2000)

        # Paste into active window via clipboard
        paste_text(text)

        self.transcribing = False

    def _listen_keyboards(self, keyboards):
        import selectors
        sel = selectors.DefaultSelector()
        for kb in keyboards:
            sel.register(kb, selectors.EVENT_READ)

        print(f'Listening for {self.hotkey_str} on {len(keyboards)} keyboard(s)...\n')

        try:
            while True:
                for selector_key, _mask in sel.select():
                    dev = selector_key.fileobj
                    try:
                        for event in dev.read():
                            if event.type != ecodes.EV_KEY:
                                continue
                            key_event = evdev.categorize(event)
                            if key_event.keystate == evdev.KeyEvent.key_down:
                                self._pressed_keys.add(event.code)
                                if self._check_hotkey(event.code):
                                    threading.Thread(
                                        target=self.on_hotkey_toggle, daemon=True,
                                    ).start()
                            elif key_event.keystate == evdev.KeyEvent.key_up:
                                self._pressed_keys.discard(event.code)
                    except OSError:
                        # Device disconnected
                        sel.unregister(dev)
                        print(f'Device disconnected: {dev.name}')
        except KeyboardInterrupt:
            print('\nShutting down.')
        finally:
            sel.close()

    def run(self):
        self.load_model()

        print()
        print('Scanning for keyboards...')
        keyboards = find_keyboards()
        if not keyboards:
            print('\nERROR: No keyboards found!')
            print('Make sure you are in the "input" group:')
            print('  sudo usermod -aG input $USER')
            print('  (then log out and back in)')
            return

        print()
        print('=' * 55)
        print('  Voice Typing Daemon running!')
        print(f'  Hotkey:   {self.hotkey_str}')
        print(f'  Model:    {self.model_name} ({MODELS.get(self.model_name, "?")})')
        print(f'  Language: {self.language}')
        print(f'  Device:   {self.device}')
        print('=' * 55)

        notify(
            'Voice Typing ready',
            f'Press {self.hotkey_str} to start dictating\n'
            f'Model: {self.model_name} on {self.device}',
            'normal', 5000,
        )

        self._listen_keyboards(keyboards)


def main():
    parser = argparse.ArgumentParser(
        description='Voice Typing Daemon — system-wide hotkey dictation',
        epilog='Hotkey examples: ctrl+space, ctrl+shift+v, super+v, f9, scroll_lock',
    )
    parser.add_argument(
        '--model', '-m', default='large-v3', choices=MODELS.keys(),
        help='Whisper model (default: large-v3)',
    )
    parser.add_argument(
        '--language', '-l', default='cs',
        help='Language code (default: cs)',
    )
    parser.add_argument(
        '--device', '-d', default='cuda', choices=['cuda', 'cpu'],
        help='Compute device (default: cuda)',
    )
    parser.add_argument(
        '--hotkey', '-k', default='ctrl+space',
        help='Hotkey combo to toggle recording (default: ctrl+space)',
    )
    args = parser.parse_args()

    daemon = VoiceTypingDaemon(args.model, args.language, args.device, args.hotkey)
    daemon.run()


if __name__ == '__main__':
    main()
