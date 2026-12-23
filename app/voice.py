"""Live continuous microphone capture with RMS wave levels, speech-gated VAD, and native TTS reply.

Uses PySide6.QtMultimedia (already bundled) for zero-dependency microphone streaming
and native Windows SAPI.SpVoice (via pywin32) for instant local spoken replies.
Audio is held strictly in memory (WAV bytes) and never written to disk.

In continuous mode (default when mic is toggled ON), emitting a completed utterance
automatically resets the buffer and keeps listening for the next command until the user
explicitly turns the microphone OFF or triggers Emergency Stop.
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
    """Captures microphone audio in memory, emits live wave amplitude, and streams utterances continuously."""

    level_changed = Signal(float)  # normalized [0.0, 1.0] amplitude for live wave bars
    recording_started = Signal()
    speech_detected = Signal()
    utterance_ready = Signal(bytes)  # WAV bytes for one completed command while mic stays ON
    recording_finished = Signal(bytes)  # WAV bytes when mic explicitly stops (kept for backward compat)
    error_occurred = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        sample_rate: int = 16000,
        speech_threshold: float = 0.018,
        silence_seconds: float = 1.05,
        min_speech_seconds: float = 0.25,
        max_utterance_seconds: float = 15.0,
        continuous: bool = True,
    ) -> None:
        super().__init__(parent)
        self.sample_rate = sample_rate
        self.speech_threshold = speech_threshold
        self.silence_seconds = silence_seconds
        self.min_speech_seconds = min_speech_seconds
        self.max_utterance_seconds = max_utterance_seconds
        self.continuous = continuous

        self._audio_source: QAudioSource | None = None
        self._io_device: QIODevice | None = None
        self._cached_device = None
        self._cached_format = None
        self._buffer = bytearray()
        self._pre_roll = bytearray()  # ~250ms ring buffer so first syllable isn't clipped
        self._recording = False
        self._speech_seen = False
        self._started_at = 0.0
        self._first_speech_at = 0.0
        self._last_voice_at = 0.0
        self._mute_until = 0.0  # Brief gate while local TTS plays to prevent self-triggering

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(40)
        self._poll_timer.timeout.connect(self._read_chunk)

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def has_speech_buffered(self) -> bool:
        return self._speech_seen and len(self._buffer) > 0

    def mute_for(self, seconds: float) -> None:
        """Briefly ignore microphone RMS while local TTS speaks so the agent won't hear itself."""
        self._mute_until = max(self._mute_until, time.monotonic() + max(0.0, seconds))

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
        if self._cached_device is None or self._cached_device.isNull() or self._cached_format is None:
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
            self._cached_device = device
            self._cached_format = fmt
        else:
            device = self._cached_device
            fmt = self._cached_format

        try:
            self._reset_utterance_state()
            self._pre_roll = bytearray()
            self._audio_source = QAudioSource(device, fmt, self)
            self._io_device = self._audio_source.start()
            if self._io_device is None:
                # Reset cached device in case default mic changed/disconnected
                self._cached_device = None
                self._cached_format = None
                self.error_occurred.emit("Could not open microphone stream.")
                return False
            self._recording = True
            self._poll_timer.start()
            self.recording_started.emit()
            return True
        except Exception as exc:
            self._cached_device = None
            self._cached_format = None
            self.error_occurred.emit(f"Microphone error: {exc}")
            self.cancel()
            return False

    def _reset_utterance_state(self) -> None:
        now = time.monotonic()
        self._buffer = bytearray()
        self._speech_seen = False
        self._started_at = now
        self._first_speech_at = 0.0
        self._last_voice_at = now

    def _max_preroll_bytes(self) -> int:
        # ~250ms of 16-bit mono PCM
        return max(4000, int(self.sample_rate * 2 * 0.25))

    def _flush_utterance(self, *, keep_listening: bool) -> bytes:
        """Emit the current spoken utterance as WAV bytes. Only emits if speech was actually detected."""
        had_speech = self._speech_seen and len(self._buffer) > 0
        raw_pcm = bytes(self._buffer) if had_speech else b""
        self._reset_utterance_state()
        if not raw_pcm:
            return b""
        wav = pcm16_to_wav_bytes(raw_pcm, sample_rate=self.sample_rate, channels=1)
        if keep_listening:
            self.utterance_ready.emit(wav)
        else:
            self.recording_finished.emit(wav)
        return wav

    def _read_chunk(self) -> None:
        if not self._recording or self._io_device is None:
            return
        try:
            raw: QByteArray = self._io_device.readAll()
        except Exception:
            return
        data = bytes(raw)
        now = time.monotonic()

        # While local TTS is playing, drop incoming audio silently so agent never triggers on its own voice
        if now < self._mute_until:
            self.level_changed.emit(0.05)
            return

        if data:
            rms = compute_pcm16_rms(data)
            visual = min(1.0, rms * 10.0)
            self.level_changed.emit(visual)

            if not self._speech_seen:
                self._pre_roll.extend(data)
                limit = self._max_preroll_bytes()
                if len(self._pre_roll) > limit:
                    del self._pre_roll[: len(self._pre_roll) - limit]

            if rms >= self.speech_threshold:
                if not self._speech_seen:
                    self._speech_seen = True
                    self._first_speech_at = now
                    # Prepend pre-roll so the first syllable is preserved cleanly
                    self._buffer = bytearray(self._pre_roll)
                    self._pre_roll = bytearray()
                    self.speech_detected.emit()
                self._buffer.extend(data)
                self._last_voice_at = now
            elif self._speech_seen:
                # Keep trailing silence until utterance ends
                self._buffer.extend(data)
        else:
            self.level_changed.emit(0.0)

        if not self._speech_seen:
            return

        # Completed utterance detection (user paused after speaking)
        speech_elapsed = now - self._first_speech_at
        if speech_elapsed >= self.max_utterance_seconds:
            if self.continuous:
                self._flush_utterance(keep_listening=True)
            else:
                self.stop_and_emit()
            return

        if speech_elapsed >= self.min_speech_seconds and (now - self._last_voice_at) >= self.silence_seconds:
            if self.continuous:
                # Continuous mode: emit this command and KEEP listening for the next one!
                self._flush_utterance(keep_listening=True)
            else:
                self.stop_and_emit()

    def flush_now(self) -> bytes:
        """Manually submit any buffered speech right now while keeping continuous mic ON."""
        if not self._recording:
            return b""
        return self._flush_utterance(keep_listening=True)

    def stop_and_emit(self) -> bytes:
        """Stop microphone explicitly and emit any final spoken utterance (if speech was heard)."""
        if not self._recording:
            return b""
        self._poll_timer.stop()
        self._recording = False
        try:
            if self._io_device is not None:
                tail = bytes(self._io_device.readAll())
                if tail and self._speech_seen:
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
        return self._flush_utterance(keep_listening=False)

    def cancel(self) -> None:
        self._poll_timer.stop()
        self._recording = False
        self._buffer = bytearray()
        self._pre_roll = bytearray()
        self._speech_seen = False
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
