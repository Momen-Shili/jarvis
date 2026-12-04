"""Voice: push-to-talk speech-to-text (faster-whisper, local) and text-to-speech.

STT needs the optional extra: ``uv sync --extra voice`` (faster-whisper,
sounddevice, numpy). faster-whisper downloads the chosen Whisper model the first
time it is used; nothing is downloaded while voice is disabled (the default).

The control center owns the push-to-talk hotkey: key down -> ``voice_start``,
key up -> ``voice_stop`` (returns the transcript, which becomes the task).

TTS: macOS ``say``; Windows SAPI through PowerShell's System.Speech.
"""

from __future__ import annotations

import logging
import subprocess
import threading
from typing import Any

from .platform import IS_WINDOWS

log = logging.getLogger("jarvis.voice")

SAMPLE_RATE = 16000


class VoiceUnavailable(RuntimeError):
    pass


def ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def tts_command(text: str, voice: str = "") -> list[str]:
    text = " ".join(text.split())[:600]
    if IS_WINDOWS:
        script = ("Add-Type -AssemblyName System.Speech; "
                  "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; ")
        if voice:
            script += f"$s.SelectVoice({ps_quote(voice)}); "
        script += f"$s.Speak({ps_quote(text)})"
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
    cmd = ["say"]
    if voice:
        cmd += ["-v", voice]
    return cmd + [text]


_speaker: subprocess.Popen | None = None


def speak(text: str, voice: str = "") -> None:
    """Speak asynchronously; a new utterance interrupts the previous one."""
    global _speaker
    if not text.strip():
        return
    stop_speaking()
    kw: dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if IS_WINDOWS:
        kw["creationflags"] = 0x08000000
    try:
        _speaker = subprocess.Popen(tts_command(text, voice), **kw)
    except OSError as e:
        log.warning("TTS failed: %s", e)


def stop_speaking() -> None:
    global _speaker
    if _speaker and _speaker.poll() is None:
        _speaker.terminate()
    _speaker = None


class Recorder:
    """Push-to-talk microphone capture + faster-whisper transcription."""

    def __init__(self, model_size: str = "base", language: str = "") -> None:
        self.model_size = model_size
        self.language = language or None
        self._model = None
        self._chunks: list[Any] = []
        self._stream = None
        self._lock = threading.Lock()

    def _deps(self):
        try:
            import numpy as np
            import sounddevice as sd
        except ImportError as e:
            raise VoiceUnavailable("voice needs the optional extra: cd agent && uv sync --extra voice") from e
        return np, sd

    def start(self) -> None:
        np, sd = self._deps()
        with self._lock:
            if self._stream is not None:
                return
            self._chunks = []

            def cb(indata, frames, t, status):
                self._chunks.append(indata.copy())

            self._stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=cb)
            self._stream.start()

    def stop(self) -> str:
        np, _ = self._deps()
        with self._lock:
            if self._stream is None:
                return ""
            self._stream.stop()
            self._stream.close()
            self._stream = None
            chunks, self._chunks = self._chunks, []
        if not chunks:
            return ""
        audio = np.concatenate(chunks)[:, 0]
        if len(audio) < SAMPLE_RATE * 0.3:
            return ""
        return self.transcribe(audio)

    def transcribe(self, audio) -> str:
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise VoiceUnavailable("voice needs the optional extra: cd agent && uv sync --extra voice") from e
            self._model = WhisperModel(self.model_size, device="auto", compute_type="int8")
        segments, _info = self._model.transcribe(audio, language=self.language, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()
