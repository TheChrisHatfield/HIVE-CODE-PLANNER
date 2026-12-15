"""pager_system R133-R135: dictation in Messages, initials in cluster hexes, smooth buttons."""

from __future__ import annotations

import io
import threading
import time
import tkinter as tk
import wave
from pathlib import Path

import pytest

from hive_planner import pager, pager_chat
from hive_planner.launcher import dictation, voice_art
from hive_planner.launcher import messages_window as mw
from hive_planner.launcher import pager_panel as pp


def _wav(seconds: float, level: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(int(level).to_bytes(2, "little", signed=True) * int(16000 * seconds))
    return out.getvalue()


class FakeRecorder:
    device_notice = None

    def __init__(self) -> None:
        self.open = False
        self.fail = False

    def start(self) -> None:
        if self.fail:
            raise OSError("no microphone")
        self.open = True

    def stop(self) -> bytes:
        self.open = False
        return _wav(1.0, 2000)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / pager.CONFIG_NAME).write_text(
        "[slots.haiku-planner]\n[slots.strata-voice]\n[clusters.core]\nmembers = ['haiku-planner', 'strata-voice']\n",
        encoding="utf-8")
    pager_chat.send(tmp_path, "new:haiku-planner", "hi")
    pager_chat.send(tmp_path, "new:strata-voice", "hello")
    return tmp_path


@pytest.fixture
def window(repo: Path, monkeypatch):
    recorder = FakeRecorder()
    monkeypatch.setattr(dictation, "new_recorder", lambda device_of: recorder)
    monkeypatch.setattr(dictation, "not_ready", lambda: "")  # no speech model is needed to test the window
    monkeypatch.setattr(dictation, "transcribe", lambda wav: "spoken words")
    app = tk.Tk()
    errors: list = []
    app.report_callback_exception = lambda *a: errors.append(a[1])
    win = mw.MessagesWindow(app, lambda: repo)
    win.select("dm:haiku-planner|operator")
    win.win.update()
    win.recorder = recorder
    yield win
    app.destroy()
    assert errors == []


def _settle(win) -> None:
    deadline = time.time() + 5
    while win._writing and time.time() < deadline:
        win.win.update()
        time.sleep(0.02)
    assert not win._writing


def _mic_click(win) -> None:
    assert win.pill.find_withtag("mic")
    win.on_mic()


def test_dictated_words_go_into_the_draft_and_are_not_sent(window, repo: Path):
    before = len(pager_chat.all_messages(repo, pager.load_config(repo)))
    window._draft.set("note:")
    window.entry.icursor("end")
    _mic_click(window)
    assert window.recorder.open and "Listening" in window.voice_label.cget("text")
    _mic_click(window)
    assert not window.recorder.open
    _settle(window)
    assert window._draft.get() == "note: spoken words"
    assert len(pager_chat.all_messages(repo, pager.load_config(repo))) == before


def test_words_stay_with_the_chat_they_were_spoken_in(window):
    _mic_click(window)
    window.select("dm:operator|strata-voice")
    assert not window.recorder.open  # switching chats stops the microphone
    _settle(window)
    assert window._draft.get() == ""
    window.select("dm:haiku-planner|operator")
    assert window._draft.get() == "spoken words"


def test_send_while_speaking_stops_and_does_not_send(window, repo: Path):
    before = len(pager_chat.all_messages(repo, pager.load_config(repo)))
    window._draft.set("half typed")
    _mic_click(window)
    window.on_send()
    assert not window.recorder.open
    window.on_send()  # still writing out: nothing goes yet
    assert len(pager_chat.all_messages(repo, pager.load_config(repo))) == before
    _settle(window)


def test_escape_discards_and_closing_releases_the_microphone(window):
    _mic_click(window)
    window._discard_recording()
    assert not window.recorder.open and not window._writing and window._draft.get() == ""
    _mic_click(window)
    window.win.destroy()
    assert not window.recorder.open


def test_a_missing_model_is_said_before_the_person_speaks(window, monkeypatch):
    monkeypatch.setattr(dictation, "not_ready", lambda: dictation.NOT_SET_UP)
    _mic_click(window)
    assert not window.recorder.open and window._error.get() == dictation.NOT_SET_UP


def test_a_microphone_that_will_not_open_is_said(window):
    window.recorder.fail = True
    _mic_click(window)
    assert window._recording is None and "no microphone" in window._error.get()


def test_a_failed_write_out_is_said_and_frees_the_button(window, monkeypatch):
    def broken(wav):
        raise dictation.DictationError("No words were heard.")

    monkeypatch.setattr(dictation, "transcribe", broken)
    _mic_click(window)
    _mic_click(window)
    _settle(window)
    assert window._error.get() == "No words were heard." and window._mic_state() == "mic"


def test_silence_and_double_clicks_are_refused():
    with pytest.raises(dictation.DictationError, match="heard nothing"):
        dictation.check_audio(_wav(1.0, 3))
    with pytest.raises(dictation.DictationError, match="too short"):
        dictation.check_audio(_wav(0.1, 2000))
    dictation.check_audio(_wav(1.0, 600))  # a quiet microphone still counts


def test_cluster_seats_show_initials_and_the_overflow():
    assert mw.cluster_seats(["haiku-planner", "strata-voice", "main"]) == ["HP", "SV", "MA"]
    assert mw.cluster_seats([f"a{i}-x" for i in range(9)])[-1] == "+4"


def test_both_views_put_initials_in_the_hexes(repo: Path):
    app = tk.Tk()
    try:
        canvas = tk.Canvas(app)
        mw.draw_avatar(canvas, 40, 40, 20, "core", "cluster", members=["haiku-planner", "strata-voice"])
        texts = [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]
        assert texts == ["HP", "SV"]
        canvas.delete("all")
        cluster = next(c for c in pp.snapshot(repo)["clusters"] if c["name"] == "core")
        pp.draw_cluster(canvas, 100, 100, cluster)
        texts = [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]
        assert {"HP", "SV"} <= set(texts) and "haiku-p…" not in texts
    finally:
        app.destroy()
    assert pp.member_note({"agents": [{"slot": "a", "display": "a", "active": False}]}, "a") == "a: not active"


@pytest.mark.skipif(not voice_art.AVAILABLE, reason="needs Pillow")
def test_the_buttons_are_drawn_smooth():
    for kind in ("send", "mic", "mic_on", "mic_busy"):
        image = voice_art.chat_button_image(kind, 26)
        alpha = {image.getpixel((x, y))[3] for x in range(26) for y in range(26)}
        assert image.size == (26, 26) and len(alpha) > 2  # soft edge pixels, not only on or off


def test_hiss_alone_is_not_written_out_as_a_word(monkeypatch):
    monkeypatch.setattr(dictation, "has_speech", lambda data: False)
    monkeypatch.setattr(dictation, "_adapter", lambda: pytest.fail("the model was asked to write out silence"))
    with pytest.raises(dictation.DictationError, match="No words"):
        dictation.transcribe(_wav(1.0, 600))


def test_a_speech_detector_that_cannot_run_does_not_block_dictation(monkeypatch):
    vad = pytest.importorskip("faster_whisper.vad")

    def broken(*args, **kwargs):
        raise RuntimeError("data file missing")

    monkeypatch.setattr(vad, "get_speech_timestamps", broken)
    assert dictation.has_speech(_wav(1.0, 600)) is True


def test_a_long_dictation_scrolls_to_its_end(window, monkeypatch):
    monkeypatch.setattr(dictation, "transcribe", lambda data: "word " * 80 + "end")
    window.win.deiconify()
    window.win.master.deiconify()
    window.win.update()
    _mic_click(window)
    _mic_click(window)
    _settle(window)
    window.win.update()
    assert window.entry.xview()[1] > 0.99


def test_redrawing_the_buttons_drops_the_hand_cursor(window):
    window.pill.configure(cursor="hand2")  # the pointer was on a button when the click redrew it
    window._draw_pill()
    assert str(window.pill.cget("cursor")) == ""


def test_a_half_downloaded_model_is_not_ready(tmp_path: Path, monkeypatch):
    import hive_planner.voice_stt as stt

    monkeypatch.setattr(dictation, "_model", None)
    monkeypatch.setattr(stt, "_local_snapshot", lambda: tmp_path)
    assert dictation.not_ready() == dictation.NOT_SET_UP
    (tmp_path / "model.bin").write_bytes(b"x")
    assert dictation.not_ready() == ""


def test_redrawing_the_card_drops_the_hand_cursor(repo: Path):
    from hive_planner.launcher.theme import apply_ttk_style

    app = tk.Tk()
    try:
        apply_ttk_style(app)
        panel = pp.PagerPanel(lambda: repo)
        panel.build_controls(app).pack()
        panel._apply(pp.snapshot(repo), force=True)
        for canvas in (panel.canvas, panel.agents_canvas):
            canvas.configure(cursor="hand2")  # the pointer was on a hex when the click redrew the card
        panel.draw()
        assert [str(c.cget("cursor")) for c in (panel.canvas, panel.agents_canvas)] == ["", ""]
    finally:
        app.destroy()


def test_the_strip_moves_while_it_listens_and_while_it_writes_out(window, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(dictation, "transcribe", lambda wav: release.wait(5) and "spoken words")
    monkeypatch.setattr(dictation, "loaded", lambda: True)
    window.recorder.level = lambda: 0.2
    _mic_click(window)
    window._animate_voice()
    assert window.voice_row.winfo_manager() and len(window.meter.find_withtag("bar")) == mw.METER_BARS
    heights = [window.meter.coords(i)[3] - window.meter.coords(i)[1] for i in window.meter.find_withtag("bar")]
    assert heights[-1] > heights[0]  # the newest bar follows the voice
    assert "Listening 0:0" in window.voice_label.cget("text")
    _mic_click(window)
    window.win.update()
    assert len(window.meter.find_withtag("dot")) == 3 and "Writing out" in window.voice_label.cget("text")
    release.set()
    _settle(window)
    assert not window.voice_row.winfo_manager()


def _ends(monkeypatch) -> dict:
    """A speech detector the test drives: where speech ends, in seconds, for audio of `total` seconds."""
    heard = {"end": 1.0, "total": 1.0}
    monkeypatch.setattr(dictation, "speech_end",
                        lambda wav: (int(heard["end"] * 16000), int(heard["total"] * 16000)))
    return heard


def _until(check) -> None:
    deadline = time.time() + 5
    while not check():
        assert time.time() < deadline
        time.sleep(0.01)


def test_words_written_in_a_pause_are_used_when_nothing_was_said_after(monkeypatch):
    heard = _ends(monkeypatch)
    asked: list = []
    early = dictation.EarlyWriter(lambda: b"so far", lambda wav: asked.append(wav) or "so far", every=0.01)
    time.sleep(0.05)
    assert asked == []  # still speaking: no pause yet
    heard["total"] = 1.6
    _until(lambda: early.text)
    assert early.finish(b"all") == "so far" and asked == [b"so far"]  # not written out twice


def test_words_said_after_the_last_pause_are_not_lost(monkeypatch):
    heard = _ends(monkeypatch)
    heard["total"] = 1.6
    early = dictation.EarlyWriter(lambda: b"first", lambda wav: wav.decode(), every=0.01)
    _until(lambda: early.text)
    early.cancel()
    heard["end"], heard["total"] = 3.0, 3.1
    assert early.finish(b"first and second") == "first and second"


def test_a_pause_whose_pass_fails_is_not_written_out_again_and_again(monkeypatch):
    heard = _ends(monkeypatch)
    heard["total"] = 1.6
    asked: list = []

    def nothing(wav: bytes) -> str:
        asked.append(wav)
        raise dictation.DictationError("No words were heard.")

    early = dictation.EarlyWriter(lambda: b"hum", nothing, every=0.01)
    _until(lambda: asked)
    time.sleep(0.1)
    early.cancel()
    assert len(asked) == 1


def test_the_detector_looks_only_at_the_end_of_a_long_recording(monkeypatch):
    vad = pytest.importorskip("faster_whisper.vad")
    searched: list = []

    def fake(samples, options):
        searched.append(len(samples))
        return [{"start": 0, "end": 800}]

    monkeypatch.setattr(vad, "get_speech_timestamps", fake)
    end, total = dictation.speech_end(_wav(60.0, 600))
    assert searched == [16000 * dictation.LOOK_BACK_S] and total == 16000 * 60
    assert end == total - searched[0] + 800  # where it is in the whole recording


def test_the_meter_lies_flat_in_hiss_and_swings_for_a_quiet_voice():
    floor, peak = 0.02, 0.05
    for level in (0.022, 0.025, 0.021, 0.024) * 10:  # a microphone's own noise
        height, floor, peak = mw.meter_step(level, floor, peak)
        assert height < 0.1
    height, floor, peak = mw.meter_step(0.08, floor, peak)  # quiet speech
    assert height > 0.5
    height, floor, peak = mw.meter_step(0.001, floor, peak)
    assert height == 0.0
