"""Dictation for pager Messages (pager_system R133): record from the microphone, write out the words locally.

The recorder is the Voice panel's (`voice_mic_recorder`) and the model is its pinned local faster-whisper
(`voice_stt`): no download, no audio leaves the computer. No Tk here; the window owns the button and the timers.
"""

from __future__ import annotations

import array
import io
import os
import threading
import wave
from typing import Callable

from hive_planner.launcher.voice_mic_recorder import WavMicRecorder

MAX_SECONDS = 120  # a forgotten recording stops by itself
MIN_SECONDS = 0.3  # a double click, not speech
SILENT_PEAK = 100  # of 32767: a dead or muted microphone, well under a quiet one's speech
THREADS = 8  # measured: about a quarter faster than the library's default; more gains nothing
EARLY_EVERY_S = 0.25  # how often a recording is looked at for a pause
PAUSE_S = 0.4  # quiet this long after speech: write out what was said, before the person stops
SAME_SPEECH_S = 0.3  # the detector's end of speech may move this much between two looks at the same words
LOOK_BACK_S = 10  # the detector searches this much of the end of a recording for the last words

_model = None  # loading takes seconds, so one adapter serves every dictation
_model_lock = threading.Lock()


class DictationError(Exception):
    """A sentence for the person: why nothing was written out."""


NOT_SET_UP = ("Dictation needs the voice extra and its speech model on this computer. "
              "Set up the Voice panel first.")


def not_ready() -> str:
    """Why dictation cannot work here, or '' when it can. Cheap enough for a click (nothing is hashed or
    loaded), so the person is told before they speak, not after."""
    from hive_planner.voice_stt import _local_snapshot

    if _model is not None:
        return ""
    folder = _local_snapshot()
    return "" if folder is not None and (folder / "model.bin").is_file() else NOT_SET_UP  # not half downloaded


def loaded() -> bool:
    return _model is not None


def _load() -> None:
    if not_ready():
        return
    try:
        _adapter()
        speech_end(_silence())  # loads the speech detector too
    except Exception:  # the click that needs it says what is wrong
        pass


def warm() -> None:
    """Load the model off the window's thread, before anyone speaks: loading it after the first recording
    added seconds to the wait for the words."""
    threading.Thread(target=_load, daemon=True).start()


def _silence() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(bytes(3200))
    return out.getvalue()


def _adapter():
    global _model
    from hive_planner.voice_stt import FasterWhisperAdapter, SttError, resolve_pinned_model_dir

    with _model_lock:
        if _model is None:
            folder = resolve_pinned_model_dir()
            if folder is None:
                raise DictationError(NOT_SET_UP)
            try:
                # two workers: the last pass never waits behind an early one that is still running
                _model = FasterWhisperAdapter(folder, cpu_threads=min(THREADS, os.cpu_count() or 1),
                                              num_workers=2)
            except SttError as exc:
                raise DictationError(f"The speech model did not load ({exc}).") from exc
        return _model


def check_audio(wav: bytes) -> None:
    """Refuse a recording with nothing in it: the model invents words for silence."""
    with wave.open(io.BytesIO(wav), "rb") as reader:
        rate = reader.getframerate()
        samples = array.array("h", reader.readframes(reader.getnframes()))
    if len(samples) < rate * MIN_SECONDS:
        raise DictationError("That was too short. Click the microphone, speak, then click it again.")
    if max(map(abs, samples)) < SILENT_PEAK:
        raise DictationError("The microphone heard nothing. Check it is not muted, and which one the Voice panel uses.")


def has_speech(wav: bytes) -> bool:
    """Whether anyone spoke, by faster-whisper's own voice detector: on hiss alone the model writes "You".
    True when the detector is not there, so that the model's own answer (or error) is what the person sees."""
    try:
        import numpy
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except ImportError:
        return True
    with wave.open(io.BytesIO(wav), "rb") as reader:
        frames = reader.readframes(reader.getnframes())
    samples = numpy.frombuffer(frames, dtype=numpy.int16).astype(numpy.float32) / 32768  # 16 kHz, the recorder's
    try:
        return bool(get_speech_timestamps(samples, VadOptions()))
    except Exception:  # its data file is missing (a packaged build), or it will not load: dictation still works
        return True


def transcribe(wav: bytes) -> str:
    """The words in a recording. Takes seconds the first time: call it off the window's thread."""
    from hive_planner.voice_stt import SttError

    check_audio(wav)
    if not has_speech(wav):
        raise DictationError("No words were heard.")
    try:
        text = _adapter().transcribe(wav)
    except SttError as exc:
        raise DictationError(f"The words could not be written out ({exc}).") from exc
    if not text:
        raise DictationError("No words were heard.")
    return text


def speech_end(wav: bytes) -> tuple[int | None, int]:
    """(the sample where the last speech ends, or None when none is heard or the detector cannot run; the
    number of samples). Only the last LOOK_BACK_S are searched: a look costs the same however long the
    recording is."""
    with wave.open(io.BytesIO(wav), "rb") as reader:
        frames = reader.readframes(reader.getnframes())
    total = len(frames) // 2
    skipped = max(0, total - 16000 * LOOK_BACK_S)
    try:
        import numpy
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        samples = numpy.frombuffer(frames, dtype=numpy.int16, offset=skipped * 2).astype(numpy.float32) / 32768
        found = get_speech_timestamps(samples, VadOptions(min_silence_duration_ms=300, speech_pad_ms=100))
    except Exception:  # no detector: nothing is written early, and the whole recording is written at the end
        return None, total
    return (skipped + found[-1]["end"] if found else None), total


class EarlyWriter:
    """Writes out a recording in its pauses, while the person is still at the microphone, so that the words are
    usually ready when they stop. `text` holds the latest words heard; `finish` gives the words of the whole
    recording, without writing it out again when nothing was said after the last pause."""

    def __init__(self, peek: Callable[[], bytes], write: Callable[[bytes], str] | None = None,
                 every: float = EARLY_EVERY_S) -> None:
        self.text = ""
        self._peek, self._write = peek, write or transcribe
        self._done: tuple[int, int] | None = None  # (end of speech, samples) that `text` covers
        self._busy: tuple[int, int] | None = None  # the same for the pass running now
        self._tried = 0  # end of speech of the last pass started: a failed one is not run again on it
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(every,), daemon=True)
        self._thread.start()

    def _run(self, every: float) -> None:
        while not self._stop.wait(every):
            try:
                wav = self._peek()
                end, total = speech_end(wav)
                new = end is not None and end > self._tried + 16000 * SAME_SPEECH_S
                if not new or total - end < 16000 * PAUSE_S or self._stop.is_set():
                    continue
                self._busy, self._tried = (end, total), end
                text = self._write(wav)
                self.text, self._done = text, self._busy
            except Exception:  # an early look is only a head start: `finish` reports what really fails
                pass
            finally:
                self._busy = None

    def cancel(self) -> None:
        self._stop.set()

    def finish(self, wav: bytes) -> str:
        self._stop.set()
        end, _ = speech_end(wav)

        def covers(span: tuple[int, int] | None) -> bool:
            return end is not None and span is not None and end <= min(span[0] + 16000 * SAME_SPEECH_S, span[1])

        if covers(self._busy) or covers(self._done):
            self._thread.join()
            if covers(self._done) and self.text:
                return self.text
        return self._write(wav)


class Job:
    """One recording being written out on its own thread. `done` turns true with `text` or `error` set."""

    def __init__(self, wav: bytes, write: Callable[[bytes], str] | None = None) -> None:
        self.text = self.error = ""
        self.done = False
        self._thread = threading.Thread(target=self._run, args=(wav, write or transcribe), daemon=True)
        self._thread.start()

    def _run(self, wav: bytes, write: Callable[[bytes], str]) -> None:
        try:
            self.text = write(wav)
        except DictationError as exc:
            self.error = str(exc)
        except Exception as exc:  # whatever else goes wrong, the button must not stay busy for good
            self.error = f"The words could not be written out ({exc})."
        self.done = True


def new_recorder(device_getter: Callable[[], str | None] | None) -> WavMicRecorder:
    return WavMicRecorder(device_getter)
