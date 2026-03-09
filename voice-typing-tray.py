#!/usr/bin/env python3
"""Voice Typing — system tray application with global hotkey.

Shows a tray icon that changes color based on state:
  Gray  = idle (ready)
  Red   = recording
  Orange = transcribing

Right-click menu: model selection, language, quit.
Hotkey (default Ctrl+Space) toggles recording from anywhere.
"""

import argparse
import os
import signal
import subprocess
import tempfile
import threading
import time
import wave

import evdev
from evdev import ecodes
import gi
gi.require_version('Gtk', '3.0')
gi.require_version('AyatanaAppIndicator3', '0.1')
from gi.repository import AyatanaAppIndicator3 as AppIndicator3
from gi.repository import GLib, Gtk
import pyaudio

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(SCRIPT_DIR, 'icons')

MODELS = {
    'tiny': '~1 GB',
    'base': '~1 GB',
    'small': '~2 GB',
    'medium': '~5 GB',
    'large-v3': '~6 GB',
}

# Models allowed on CPU (larger ones are too slow)
CPU_ALLOWED_MODELS = {'tiny', 'base', 'small'}

LANGUAGES = {
    'auto': 'Auto-detect',
    'cs': 'Czech',
    'en': 'English',
    'de': 'German',
    'sk': 'Slovak',
}

RATE = 16000
CHANNELS = 1
CHUNK = 1024
FORMAT = pyaudio.paInt16

# Key maps (same as daemon)
KEY_MAP = {
    'ctrl': {ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL},
    'shift': {ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT},
    'alt': {ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT},
    'super': {ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA},
    'f1': {ecodes.KEY_F1}, 'f2': {ecodes.KEY_F2}, 'f3': {ecodes.KEY_F3},
    'f4': {ecodes.KEY_F4}, 'f5': {ecodes.KEY_F5}, 'f6': {ecodes.KEY_F6},
    'f7': {ecodes.KEY_F7}, 'f8': {ecodes.KEY_F8}, 'f9': {ecodes.KEY_F9},
    'f10': {ecodes.KEY_F10}, 'f11': {ecodes.KEY_F11}, 'f12': {ecodes.KEY_F12},
    'space': {ecodes.KEY_SPACE}, 'tab': {ecodes.KEY_TAB}, 'enter': {ecodes.KEY_ENTER},
    'scroll_lock': {ecodes.KEY_SCROLLLOCK}, 'pause': {ecodes.KEY_PAUSE},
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


def parse_hotkey(hotkey_str):
    parts = [p.strip().lower() for p in hotkey_str.split('+')]
    modifiers, trigger = [], None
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
    keyboards = []
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        caps = dev.capabilities(verbose=False)
        if ecodes.EV_KEY in caps:
            keys = caps[ecodes.EV_KEY]
            if ecodes.KEY_A in keys and ecodes.KEY_SPACE in keys:
                keyboards.append(dev)
    return keyboards


def notify(title, body='', urgency='normal', timeout_ms=3000, icon=''):
    cmd = [
        'notify-send', '--app-name=Voice Typing',
        f'--urgency={urgency}', f'--expire-time={timeout_ms}',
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


def paste_text(text):
    """Paste text into the active window via clipboard + simulated Ctrl(+Shift)+V."""
    session = os.environ.get('XDG_SESSION_TYPE', 'x11')

    # Save clipboard
    old_clipboard = None
    try:
        if session == 'wayland':
            r = subprocess.run(['wl-paste', '--no-newline'],
                               capture_output=True, text=True, timeout=2)
            if r.returncode == 0:
                old_clipboard = r.stdout
    except Exception:
        pass

    # Set clipboard and wait for it to be ready
    try:
        if session == 'wayland':
            proc = subprocess.Popen(['wl-copy'], stdin=subprocess.PIPE)
            proc.communicate(input=text.encode('utf-8'), timeout=5)
        else:
            proc = subprocess.Popen(['xclip', '-selection', 'clipboard'],
                                    stdin=subprocess.PIPE)
            proc.communicate(input=text.encode('utf-8'), timeout=5)
    except Exception as e:
        print(f'Clipboard copy failed: {e}')
        return

    # Verify clipboard is set
    time.sleep(0.3)

    # Simulate Ctrl+Shift+V via evdev UInput with FULL keyboard device
    # (minimal 3-key UInput is not recognized as keyboard by GNOME Wayland)
    try:
        import evdev as evdev_mod
        ui = evdev_mod.UInput(
            {ecodes.EV_KEY: list(range(1, 249))},
            name='voice-typing-keyboard',
        )
        time.sleep(0.3)  # let compositor register the device

        # Always use Ctrl+Shift+V (works in both terminals and most apps)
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
        time.sleep(0.1)
        ui.close()
        print('Pasted via clipboard + full UInput Ctrl+Shift+V.')
    except Exception as e:
        print(f'UInput paste failed: {e}')
        return

    # Restore clipboard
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


class VoiceTypingApp:
    def __init__(self, model_name, language, device, hotkey_str):
        self.model_name = model_name
        self.language = language
        self.device = device
        self.hotkey_str = hotkey_str
        self.hotkey_modifiers, self.hotkey_trigger = parse_hotkey(hotkey_str)

        self.model = None
        self.indicator = None
        self.recording = False
        self.transcribing = False
        self.paused = False
        self.audio_frames = []
        self.pa = None
        self.stream = None
        self.record_thread = None
        self._lock = threading.Lock()
        self._pressed_keys = set()

    def load_model(self) -> bool:
        """Load model. Returns True on success, False on failure."""
        from faster_whisper import WhisperModel
        compute_type = 'float16' if self.device == 'cuda' else 'int8'
        print(f'Loading "{self.model_name}" on {self.device} ({compute_type})...')
        try:
            self.model = WhisperModel(self.model_name, device=self.device,
                                      compute_type=compute_type)
            print('Model loaded.')
            return True
        except Exception as e:
            self.model = None
            print(f'ERROR loading model: {e}')
            return False

    def unload_model(self):
        """Unload model and free GPU memory."""
        if self.model is not None:
            del self.model
            self.model = None
            # Force CUDA memory release
            try:
                import ctranslate2
                import gc
                gc.collect()
                # CTranslate2 releases CUDA memory when model is deleted
            except Exception:
                pass
            print('Model unloaded, GPU memory freed.')

    STATE_ICONS = {
        'idle': 'audio-input-microphone',
        'recording': 'media-record',
        'transcribing': 'content-loading-symbolic',
        'paused': 'media-playback-pause',
        'error': 'dialog-error',
    }

    STATE_LABELS = {
        'idle': '',
        'recording': 'REC',
        'transcribing': '...',
        'paused': 'OFF',
        'error': 'ERR',
    }

    def set_icon(self, state):
        """Update tray icon and label."""
        icon = self.STATE_ICONS.get(state, 'audio-input-microphone')
        label = self.STATE_LABELS.get(state, '')

        def _update():
            self.indicator.set_icon_full(icon, f'Voice Typing: {state}')
            self.indicator.set_label(label, '')
        GLib.idle_add(_update)

    def _check_hotkey(self, key_code):
        if key_code not in self.hotkey_trigger:
            return False
        for mod_group in self.hotkey_modifiers:
            if not (mod_group & self._pressed_keys):
                return False
        return True

    def start_recording(self):
        self.audio_frames = []
        self.pa = pyaudio.PyAudio()
        self.stream = self.pa.open(format=FORMAT, channels=CHANNELS, rate=RATE,
                                   input=True, frames_per_buffer=CHUNK)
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

    def stop_recording(self):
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
        print(f'Recorded {duration:.1f}s')
        return tmp.name

    def transcribe(self, audio_path):
        kwargs = dict(beam_size=5, vad_filter=True,
                      vad_parameters=dict(min_silence_duration_ms=500))
        if self.language != 'auto':
            kwargs['language'] = self.language
        segments, info = self.model.transcribe(audio_path, **kwargs)
        text = ' '.join(seg.text.strip() for seg in segments)
        if self.language == 'auto':
            print(f'Detected: {info.language} ({info.language_probability:.0%})')
        return text.strip()

    def on_hotkey(self):
        """Toggle recording on/off."""
        with self._lock:
            if self.paused or self.transcribing or self.model is None:
                return
            if not self.recording:
                self.start_recording()
                self.set_icon('recording')
                print('Recording...')
            else:
                self.transcribing = True
                self.set_icon('transcribing')
                print('Transcribing...')
                audio_path = self.stop_recording()
                if audio_path is None:
                    self.set_icon('idle')
                    self.transcribing = False
                    return
                threading.Thread(target=self._transcribe_and_paste,
                                 args=(audio_path,), daemon=True).start()

    def _transcribe_and_paste(self, audio_path):
        try:
            text = self.transcribe(audio_path)
        finally:
            os.unlink(audio_path)

        if not text:
            self.set_icon('idle')
            self.transcribing = False
            print('No speech detected.')
            return

        print(f'→ {text}')

        # Wait for hotkey keys to be released before pasting
        all_hotkey_codes = set()
        for mod_group in self.hotkey_modifiers:
            all_hotkey_codes.update(mod_group)
        all_hotkey_codes.update(self.hotkey_trigger)
        for _ in range(40):
            if not (self._pressed_keys & all_hotkey_codes):
                break
            time.sleep(0.05)
        time.sleep(0.2)

        paste_text(text)
        self.set_icon('idle')
        self.transcribing = False

    def _listen_keyboards(self):
        import selectors
        keyboards = find_keyboards()
        if not keyboards:
            print('ERROR: No keyboards found! Add user to input group.')
            GLib.idle_add(Gtk.main_quit)
            return

        print(f'Listening on {len(keyboards)} keyboard(s)')
        sel = selectors.DefaultSelector()
        for kb in keyboards:
            sel.register(kb, selectors.EVENT_READ)

        while True:
            for selector_key, _ in sel.select():
                dev = selector_key.fileobj
                try:
                    for event in dev.read():
                        if event.type != ecodes.EV_KEY:
                            continue
                        key_event = evdev.categorize(event)
                        if key_event.keystate == evdev.KeyEvent.key_down:
                            self._pressed_keys.add(event.code)
                            if self._check_hotkey(event.code):
                                threading.Thread(target=self.on_hotkey,
                                                 daemon=True).start()
                        elif key_event.keystate == evdev.KeyEvent.key_up:
                            self._pressed_keys.discard(event.code)
                except OSError:
                    sel.unregister(dev)

    def _build_menu(self):
        menu = Gtk.Menu()

        # Status line
        device_label = f'{self.device.upper()}'
        if self.paused:
            device_label = 'PAUSED (GPU free)'
        elif self.model is None and not self.paused:
            device_label = 'ERROR — model not loaded'
        status_item = Gtk.MenuItem(
            label=f'{self.model_name}  |  {self.language}  |  {device_label}',
        )
        status_item.set_sensitive(False)
        menu.append(status_item)

        # Hotkey info
        hotkey_item = Gtk.MenuItem(label=f'Hotkey: {self.hotkey_str}')
        hotkey_item.set_sensitive(False)
        menu.append(hotkey_item)

        menu.append(Gtk.SeparatorMenuItem())

        # --- Pause / Resume ---
        if self.paused:
            resume_cuda = Gtk.MenuItem(label='▶ Resume (CUDA)')
            resume_cuda.connect('activate', self._on_resume, 'cuda')
            menu.append(resume_cuda)

            resume_cpu = Gtk.MenuItem(label='▶ Resume (CPU)')
            resume_cpu.connect('activate', self._on_resume, 'cpu')
            menu.append(resume_cpu)
        else:
            pause_item = Gtk.MenuItem(label='⏸ Pause (free GPU)')
            pause_item.connect('activate', self._on_pause)
            menu.append(pause_item)

            # Switch device (without pausing)
            if self.device == 'cuda':
                switch_item = Gtk.MenuItem(label='↻ Switch to CPU')
                switch_item.connect('activate', self._on_switch_device, 'cpu')
            else:
                switch_item = Gtk.MenuItem(label='↻ Switch to CUDA')
                switch_item.connect('activate', self._on_switch_device, 'cuda')
            menu.append(switch_item)

        menu.append(Gtk.SeparatorMenuItem())

        # Model submenu
        model_submenu = Gtk.Menu()
        model_item = Gtk.MenuItem(label='Model')
        model_item.set_submenu(model_submenu)
        for name, vram in MODELS.items():
            prefix = '● ' if name == self.model_name else '  '
            suffix = ''
            can_use = True
            if self.device == 'cpu' and name not in CPU_ALLOWED_MODELS:
                suffix = ' [GPU only]'
                can_use = False
            item = Gtk.MenuItem(label=f'{prefix}{name} ({vram}){suffix}')
            item.connect('activate', self._on_model_change, name)
            if self.paused or not can_use:
                item.set_sensitive(False)
            model_submenu.append(item)
        menu.append(model_item)

        # Language submenu
        lang_submenu = Gtk.Menu()
        lang_item = Gtk.MenuItem(label='Language')
        lang_item.set_submenu(lang_submenu)
        for code, label in LANGUAGES.items():
            prefix = '● ' if code == self.language else '  '
            item = Gtk.MenuItem(label=f'{prefix}{label} ({code})')
            item.connect('activate', self._on_lang_change, code)
            lang_submenu.append(item)
        menu.append(lang_item)

        menu.append(Gtk.SeparatorMenuItem())

        # Quit
        quit_item = Gtk.MenuItem(label='Quit')
        quit_item.connect('activate', self._on_quit)
        menu.append(quit_item)

        menu.show_all()
        return menu

    def _on_pause(self, widget):
        """Unload model and free GPU memory."""
        print('Pausing — unloading model...')
        self.paused = True
        self.set_icon('paused')

        def _do():
            self.unload_model()
            GLib.idle_add(self._refresh_menu)
        threading.Thread(target=_do, daemon=True).start()

    def _load_and_update(self):
        """Load model and update icon based on success/failure."""
        if self.load_model():
            self.set_icon('idle')
        else:
            self.set_icon('error')
        GLib.idle_add(self._refresh_menu)

    def _on_resume(self, widget, device):
        """Reload model on specified device."""
        if device == 'cpu' and self.model_name not in CPU_ALLOWED_MODELS:
            self.model_name = 'small'
            print(f'Model downgraded to small for CPU.')
        print(f'Resuming on {device}...')
        self.device = device
        self.paused = False
        self.set_icon('transcribing')

        threading.Thread(target=self._load_and_update, daemon=True).start()

    def _on_switch_device(self, widget, device):
        """Switch between CPU and CUDA without pausing."""
        if device == self.device:
            return
        if device == 'cpu' and self.model_name not in CPU_ALLOWED_MODELS:
            self.model_name = 'small'
            print(f'Model downgraded to small for CPU.')
        print(f'Switching to {device}...')
        self.device = device
        self.set_icon('transcribing')

        def _do():
            self.unload_model()
            self._load_and_update()
        threading.Thread(target=_do, daemon=True).start()

    def _on_model_change(self, widget, model_name):
        if model_name == self.model_name:
            return
        if self.device == 'cpu' and model_name not in CPU_ALLOWED_MODELS:
            print(f'Model {model_name} not allowed on CPU.')
            return
        print(f'Switching model to {model_name}...')
        self.model_name = model_name
        self.set_icon('transcribing')

        def _do():
            self.unload_model()
            self._load_and_update()
        threading.Thread(target=_do, daemon=True).start()

    def _on_lang_change(self, widget, lang_code):
        self.language = lang_code
        print(f'Language set to: {lang_code}')
        GLib.idle_add(self._refresh_menu)

    def _refresh_menu(self):
        self.indicator.set_menu(self._build_menu())

    def _on_quit(self, widget):
        print('Quitting.')
        Gtk.main_quit()

    def run(self):
        # Create tray indicator using standard system icons
        self.indicator = AppIndicator3.Indicator.new(
            'voice-typing',
            'audio-input-microphone',
            AppIndicator3.IndicatorCategory.APPLICATION_STATUS,
        )
        self.indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
        self.indicator.set_menu(self._build_menu())
        self.indicator.set_title('Voice Typing')
        self.indicator.set_label('', '')

        self.set_icon('transcribing')
        print('Tray icon created. Loading model in background...')

        # Load model + start keyboard listener in background
        def _init():
            if self.load_model():
                self.set_icon('idle')
            else:
                self.set_icon('error')
            GLib.idle_add(self._refresh_menu)
            self._listen_keyboards()

        threading.Thread(target=_init, daemon=True).start()

        print(f'Voice Typing tray app starting. Hotkey: {self.hotkey_str}')
        Gtk.main()


def main():
    # Handle Ctrl+C gracefully
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    parser = argparse.ArgumentParser(description='Voice Typing — tray application')
    parser.add_argument('--model', '-m', default='large-v3', choices=MODELS.keys())
    parser.add_argument('--language', '-l', default='cs')
    parser.add_argument('--device', '-d', default='cuda', choices=['cuda', 'cpu'])
    parser.add_argument('--hotkey', '-k', default='ctrl+space')
    args = parser.parse_args()

    app = VoiceTypingApp(args.model, args.language, args.device, args.hotkey)
    app.run()


if __name__ == '__main__':
    main()
