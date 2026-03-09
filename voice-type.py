#!/usr/bin/env python3
"""Voice typing tool — dictate into any active window via faster-whisper + xdotool.

Usage:
    voice-type.py [--model MODEL] [--language LANG] [--device DEVICE]

Models (sorted by quality):
    tiny, base, small, medium, large-v3 (default)

Examples:
    voice-type.py                          # large-v3, Czech, GPU
    voice-type.py --model small            # lighter model
    voice-type.py --model medium --device cpu
    voice-type.py --language en            # English

Controls:
    Enter  = stop recording & transcribe & type into active window
    Ctrl+C = quit
"""

import argparse
import os
import signal
import subprocess
import sys
import tempfile
import threading
import wave

import pyaudio

# Available models with approximate VRAM usage
MODELS = {
    'tiny': '~1 GB VRAM',
    'base': '~1 GB VRAM',
    'small': '~2 GB VRAM',
    'medium': '~5 GB VRAM',
    'large-v3': '~6 GB VRAM',
}

# Audio recording parameters
RATE = 16000
CHANNELS = 1
CHUNK = 1024
FORMAT = pyaudio.paInt16


class VoiceTyper:
    def __init__(self, model_name: str, language: str, device: str):
        self.model_name = model_name
        self.language = language
        self.device = device
        self.model = None
        self.recording = False
        self.audio_frames = []

    def load_model(self):
        """Load the whisper model (downloads on first use)."""
        from faster_whisper import WhisperModel

        compute_type = 'float16' if self.device == 'cuda' else 'int8'
        print(f'Loading model "{self.model_name}" on {self.device} ({compute_type})...')
        self.model = WhisperModel(
            self.model_name,
            device=self.device,
            compute_type=compute_type,
        )
        print('Model loaded.\n')

    def record_audio(self) -> str:
        """Record audio from microphone until Enter is pressed. Returns path to wav file."""
        pa = pyaudio.PyAudio()
        self.audio_frames = []
        self.recording = True

        stream = pa.open(
            format=FORMAT,
            channels=CHANNELS,
            rate=RATE,
            input=True,
            frames_per_buffer=CHUNK,
        )

        # Record in background thread
        def _record():
            while self.recording:
                try:
                    data = stream.read(CHUNK, exception_on_overflow=False)
                    self.audio_frames.append(data)
                except OSError:
                    pass

        record_thread = threading.Thread(target=_record, daemon=True)
        record_thread.start()

        print('\033[92m● Recording...\033[0m Press Enter to stop.', flush=True)
        try:
            input()
        except EOFError:
            pass

        self.recording = False
        record_thread.join(timeout=1.0)

        stream.stop_stream()
        stream.close()
        pa.terminate()

        if not self.audio_frames:
            return None

        # Save to temp wav file
        tmp = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)
        with wave.open(tmp.name, 'wb') as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(pa.get_sample_size(FORMAT))
            wf.setframerate(RATE)
            wf.writeframes(b''.join(self.audio_frames))

        duration = len(self.audio_frames) * CHUNK / RATE
        print(f'Recorded {duration:.1f}s audio.')
        return tmp.name

    def transcribe(self, audio_path: str) -> str:
        """Transcribe audio file and return text."""
        print('Transcribing...', flush=True)
        segments, info = self.model.transcribe(
            audio_path,
            language=self.language,
            beam_size=5,
            vad_filter=True,
            vad_parameters=dict(
                min_silence_duration_ms=500,
            ),
        )
        text = ' '.join(segment.text.strip() for segment in segments)
        return text.strip()

    def type_text(self, text: str):
        """Type text into the active window using xdotool."""
        if not text:
            print('(empty transcription)')
            return

        print(f'\033[94m→ {text}\033[0m')

        # Small delay to let user switch to target window
        subprocess.run(
            ['xdotool', 'type', '--clearmodifiers', '--delay', '12', '--', text],
            check=True,
        )

    def run(self):
        """Main loop: record → transcribe → type."""
        self.load_model()

        print('=' * 50)
        print(f'Voice Typing ready!')
        print(f'  Model:    {self.model_name} ({MODELS.get(self.model_name, "?")})')
        print(f'  Language: {self.language}')
        print(f'  Device:   {self.device}')
        print(f'  Output:   types into active window (2s delay after transcription)')
        print('=' * 50)
        print()
        print('Workflow: Press Enter to START recording, Enter again to STOP.')
        print('          After transcription, switch to target window within 2s.')
        print('          Ctrl+C to quit.\n')

        while True:
            try:
                input('\033[93mPress Enter to start recording...\033[0m')
            except (EOFError, KeyboardInterrupt):
                print('\nBye!')
                break

            audio_path = self.record_audio()
            if audio_path is None:
                print('No audio recorded.')
                continue

            try:
                text = self.transcribe(audio_path)
            finally:
                os.unlink(audio_path)

            if text:
                print(f'\033[93mSwitch to target window now... (2s)\033[0m', flush=True)
                import time
                time.sleep(2)
                self.type_text(text)
            else:
                print('(no speech detected)')

            print()


def main():
    parser = argparse.ArgumentParser(
        description='Voice typing — dictate into any window',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='Models: ' + ', '.join(f'{k} ({v})' for k, v in MODELS.items()),
    )
    parser.add_argument(
        '--model', '-m',
        default='large-v3',
        choices=MODELS.keys(),
        help='Whisper model to use (default: large-v3)',
    )
    parser.add_argument(
        '--language', '-l',
        default='cs',
        help='Language code (default: cs = Czech)',
    )
    parser.add_argument(
        '--device', '-d',
        default='cuda',
        choices=['cuda', 'cpu'],
        help='Device to run on (default: cuda)',
    )
    args = parser.parse_args()

    typer = VoiceTyper(args.model, args.language, args.device)
    typer.run()


if __name__ == '__main__':
    main()
