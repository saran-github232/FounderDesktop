"""Live microphone capture with RMS wave levels, Voice Activity Detection (VAD), and native TTS reply.

Uses PySide6.QtMultimedia (already bundled) for zero-dependency microphone streaming
and native Windows SAPI.SpVoice (via pywin32) for instant local spoken replies.
Audio is held strictly in memory (WAV bytes) and never written to disk.
"""

from __future__ import annotations

import io
import math
import struct
import sys
import threading
import time
import wave

from PySide6.QtCore import QByteArray, QIODevice, QObject, QTimer, Signal

try:
    from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
except Exception:  # pragma: no cover
    QAudioFormat = None  # type: ignore[assignment]
    QAudioSource = None  # type: ignore[assignment]
    QMediaDevices = None  # type: ignore[assignment]


def compute_pcm16_rms(chunk: bytes) -> float:
    """Compute normalized RMS amplitude in [0.0, 1.0] for signed 16-bit little-endian PCM."""
    count = len(chunk) // 2
    if count <= 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", chunk[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    rms = math.sqrt(mean_sq) / 32768.0
    return max(0.0, min(1.0, rms))


def pcm16_to_wav_bytes(pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Wrap raw 16-bit PCM bytes into an in-memory WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class VoiceRecorder(QObject):
    """Captures microphone audio in memory, emits live wave amplitude, and auto-stops on silence (VAD)."""

    level_changed = Signal(float)  # normalized [0.0, 1.0] amplitude for live wave bars
    recording_started = Signal()
    speech_detected = Signal()
    recording_finished = Signal(bytes)  # WAV bytes ready for Gemini
    error_occurred = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        sample_rate: int = 16000,
        speech_threshold: float = 0.022,
        silence_seconds: float = 1.25,
        min_speech_seconds: float = 0.30,
        max_record_seconds: float = 20.0,
    ) -> None:
        super().__init__(parent)
        self.sample_rate = sample_rate
        self.speech_threshold = speech_threshold
        self.silence_seconds = silence_seconds
        self.min_speech_seconds = min_speech_seconds
        self.max_record_seconds = max_record_seconds

        self._audio_source: QAudioSource | None = None
        self._io_device: QIODevice | None = None
        self._buffer = bytearray()
        self._recording = False
        self._speech_seen = False
        self._started_at = 0.0
        self._first_speech_at = 0.0
        self._last_voice_at = 0.0

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(40)
        self._poll_timer.timeout.connect(self._read_chunk)

    @property
    def is_recording(self) -> bool:
        return self._recording

    @staticmethod
    def has_microphone() -> bool:
        if QMediaDevices is None:
            return False
        try:
            return len(QMediaDevices.audioInputs()) > 0
        except Exception:
            return False

    def start(self) -> bool:
        if self._recording:
            return True
        if QAudioSource is None or QAudioFormat is None or QMediaDevices is None:
            self.error_occurred.emit("QtMultimedia microphone backend unavailable.")
            return False
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            self.error_occurred.emit("No microphone detected.")
            return False

        fmt = QAudioFormat()
        fmt.setSampleRate(self.sample_rate)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(fmt):
            fmt = device.preferredFormat()
            self.sample_rate = fmt.sampleRate()

        try:
            self._buffer = bytearray()
            self._speech_seen = False
            now = time.monotonic()
            self._started_at = now
            self._first_speech_at = 0.0
            self._last_voice_at = now

            self._audio_source = QAudioSource(device, fmt, self)
            self._io_device = self._audio_source.start()
            if self._io_device is None:
                self.error_occurred.emit("Could not open microphone stream.")
                return False
            self._recording = True
            self._poll_timer.start()
            self.recording_started.emit()
            return True
        except Exception as exc:
            self.error_occurred.emit(f"Microphone error: {exc}")
            self.cancel()
            return False

    def _read_chunk(self) -> None:
        if not self._recording or self._io_device is None:
            return
        try:
            raw: QByteArray = self._io_device.readAll()
        except Exception:
            return
        data = bytes(raw)
        if data:
            self._buffer.extend(data)
            rms = compute_pcm16_rms(data)
            # Boost visual curve so normal speech gives crisp, lively waves
            visual = min(1.0, rms * 9.5)
            self.level_changed.emit(visual)

            now = time.monotonic()
            if rms >= self.speech_threshold:
                if not self._speech_seen:
                    self._speech_seen = True
                    self._first_speech_at = now
                    self.speech_detected.emit()
                self._last_voice_at = now
        else:
            self.level_changed.emit(0.0)

        now = time.monotonic()
        elapsed = now - self._started_at
        if elapsed >= self.max_record_seconds:
            self.stop_and_emit()
            return
        if (
            self._speech_seen
            and (now - self._first_speech_at) >= self.min_speech_seconds
            and (now - self._last_voice_at) >= self.silence_seconds
        ):
            # User finished speaking — auto-submit!
            self.stop_and_emit()

    def stop_and_emit(self) -> bytes:
        """Stop capturing and emit in-memory WAV bytes (empty if nothing recorded)."""
        if not self._recording:
            return b""
        self._poll_timer.stop()
        self._recording = False
        try:
            if self._io_device is not None:
                tail = bytes(self._io_device.readAll())
                if tail:
                    self._buffer.extend(tail)
        except Exception:
            pass
        try:
            if self._audio_source is not None:
                self._audio_source.stop()
                self._audio_source.deleteLater()
        except Exception:
            pass
        self._audio_source = None
        self._io_device = None
        self.level_changed.emit(0.0)

        if not self._buffer:
            return b""
        wav = pcm16_to_wav_bytes(bytes(self._buffer), sample_rate=self.sample_rate, channels=1)
        self._buffer = bytearray()
        self.recording_finished.emit(wav)
        return wav

    def cancel(self) -> None:
        self._poll_timer.stop()
        self._recording = False
        self._buffer = bytearray()
        try:
            if self._audio_source is not None:
                self._audio_source.stop()
                self._audio_source.deleteLater()
        except Exception:
            pass
        self._audio_source = None
        self._io_device = None
        self.level_changed.emit(0.0)


class LocalVoiceSpeaker:
    """Non-blocking local TTS reply using native OS speech (zero extra cloud providers)."""

    def __init__(self) -> None:
        self.enabled = True
        self._lock = threading.Lock()
        self._speaking = False

    def speak(self, text: str, *, language: str = "en") -> None:
        clean = (text or "").strip()
        if not self.enabled or not clean:
            return

        has_telugu = any("\u0C00" <= ch <= "\u0C7F" for ch in clean)

        def _run() -> None:
            with self._lock:
                self._speaking = True
                try:
                    if sys.platform == "win32":
                        import pythoncom  # type: ignore[import-not-found]
                        import win32com.client  # type: ignore[import-not-found]

                        pythoncom.CoInitialize()
                        try:
                            speaker = win32com.client.Dispatch("SAPI.SpVoice")
                            if has_telugu or language == "te":
                                # Use a Telugu SAPI voice if installed; avoid garbled English readout
                                voices = speaker.GetVoices()
                                te_voice = None
                                for i in range(voices.Count):
                                    desc = voices.Item(i).GetDescription().lower()
                                    if "telugu" in desc or "te-in" in desc or "hema" in desc:
                                        te_voice = voices.Item(i)
                                        break
                                if te_voice is None:
                                    return
                                speaker.Voice = te_voice
                            speaker.Rate = 1
                            speaker.Speak(clean)
                        finally:
                            pythoncom.CoUninitialize()
                    elif sys.platform == "darwin":
                        import subprocess

                        subprocess.run(["say", clean], check=False)
                except Exception:
                    pass
                finally:
                    self._speaking = False

        threading.Thread(target=_run, name="FounderDesktop-TTS", daemon=True).start()
