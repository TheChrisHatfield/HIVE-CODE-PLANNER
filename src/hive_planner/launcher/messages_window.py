"""Messages (pager_system R111): the pager's traffic as a text-message chat for the person at the launcher.

A list of conversations on the left, the chat on the right: your messages (the operator's) in blue bubbles on
the right, everyone else's in grey on the left with the sender's name on the first of a run and a hex avatar on
the last, a time line where 15 minutes pass, and Delivered / Read under your newest message. The data comes
from hive_planner.pager_chat; this module only draws it and hands typed text to pager_chat.send."""

from __future__ import annotations

import datetime as dt
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from typing import Callable

from hive_planner.launcher import dictation, voice_art
from hive_planner.launcher.pager_panel import hexagon_points, initials, ring_positions
from hive_planner.launcher.theme import (
    COLORS,
    FONT,
    FONT_BOLD,
    FONT_SECTION,
    FONT_SUBTITLE,
    apply_app_icon,
    bind_mousewheel,
    secondary_button,
    touch_dragging,
    touch_mode,
)

# The launcher's own palette (theme.COLORS), so Messages looks like the rest of Hive Planner.
MINE = COLORS["primary"]  # your bubbles, the send button, the selected row
THEIRS = COLORS["secondary"]  # everyone else's bubbles
ON_MINE = COLORS["card"]
AVATAR = COLORS["muted"]
SIDEBAR = COLORS["bg"]
SURFACE = COLORS["card"]
LINE = COLORS["border"]
INK = COLORS["fg"]
SUBTLE = COLORS["muted"]
FONT_BUBBLE = FONT
FONT_NAME = FONT_SUBTITLE
FONT_META = ("Segoe UI", 8, "bold")
FONT_ROW_TITLE = FONT_BOLD
FONT_HEADER = FONT_SECTION
FONT_BIG = FONT_SECTION
BUBBLE_R = 16
PAD_X, PAD_Y = 12, 7
RUN_GAP, GROUP_GAP = 3, 12
SEPARATE_AFTER = dt.timedelta(minutes=15)
REFRESH_MS = 2500
CHIP_ROWS = 3  # member chips shown before the row scrolls
CHAT_PAGE = 120  # messages drawn per page; older ones wait behind a tap on "Show earlier"
GROUP_ROW = 30  # a heading in the chat list (R141)
RESIZE_SETTLE_MS = 120  # a window drag's last <Configure> is followed by this pause before the chat re-wraps
REVEAL_MS = 60  # a new window stays unseen this long, while it is laid out and drawn
WARM_MS = 400  # the speech model loads once the window is up, not while it is being built
METER_MS = 80  # one step of the microphone's animation
METER_BARS = 12


def meter_step(level: float, floor: float, peak: float) -> tuple[float, float, float]:
    """(bar height 0 to 1, noise floor, peak) for one microphone level. Measured against the room's own hiss
    and your recent loudest, so silence lies flat and a quiet microphone still swings."""
    floor = min(level, floor * 1.05 + 0.001)  # falls at once, creeps up
    peak = max(level, peak * 0.97, floor * 4, 0.05)
    quiet = floor * 1.6
    return max(0.0, level - quiet) / (peak - quiet), floor, peak


# --- pure helpers -----------------------------------------------------------------------------------------


SHORT_WINDOW = 480  # window height under which the header and chips give their room to the chat


def local_time(ts: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(ts).astimezone() if ts else None
    except ValueError:
        return None


def _clock(when: dt.datetime) -> str:
    return when.strftime("%I:%M %p").lstrip("0")


def separator_text(when: dt.datetime, now: dt.datetime | None = None) -> str:
    """The centred time line: Today 3:41 PM, Yesterday 9:10 AM, Monday 8:02 AM, or Dec 7, 2026 at 3:41 PM."""
    now = now or dt.datetime.now().astimezone()
    days = (now.date() - when.date()).days
    if days == 0:
        return f"Today {_clock(when)}"
    if days == 1:
        return f"Yesterday {_clock(when)}"
    if 1 < days < 7:
        return f"{when.strftime('%A')} {_clock(when)}"
    return f"{when.strftime('%b')} {when.day}, {when.year} at {_clock(when)}"


def list_time(when: dt.datetime | None, now: dt.datetime | None = None) -> str:
    """The time on a conversation row: 3:41 PM today, Yesterday, a weekday, or 12/7/26."""
    if when is None:
        return ""
    now = now or dt.datetime.now().astimezone()
    days = (now.date() - when.date()).days
    if days == 0:
        return _clock(when)
    if days == 1:
        return "Yesterday"
    if 1 < days < 7:
        return when.strftime("%A")
    return f"{when.month}/{when.day}/{when.strftime('%y')}"


def layout_runs(rows: list[dict]) -> list[dict]:
    """Per message: whether a time line goes above it, whether it starts or ends a run from one sender."""
    # Who wrote it is the slot and its Nest: `main@voice` and this repo's own `main` are two agents, and another
    # repo's person is not you, so neither may join the other's run (and lose its name and avatar).
    who = [(m["from"], m.get("from_nest"), bool(m.get("mine"))) for m in rows]
    whens = [local_time(m.get("ts")) for m in rows]  # each time parsed once (long chats: hundreds of rows)
    marks = []
    for i, m in enumerate(rows):
        when = whens[i]
        prev = rows[i - 1] if i else None
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        prev_when = whens[i - 1] if prev else None
        next_when = whens[i + 1] if nxt else None
        separated = prev is None or (when and prev_when and when - prev_when > SEPARATE_AFTER)
        next_separated = nxt is not None and when and next_when and next_when - when > SEPARATE_AFTER
        marks.append({"time_line": bool(separated) and when is not None,
                      "first": bool(separated) or who[i - 1] != who[i] or bool(prev.get("system")),
                      "last": nxt is None or who[i + 1] != who[i] or bool(next_separated)
                      or bool(nxt.get("system"))})
    return marks


def rounded_rect(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
    """Points for a smooth Canvas polygon with rounded corners (a message bubble)."""
    r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
    return [x1 + r, y1, x1 + r, y1, x2 - r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y1 + r, x2, y2 - r,
            x2, y2 - r, x2, y2, x2 - r, y2, x2 - r, y2, x1 + r, y2, x1 + r, y2, x1, y2, x1, y2 - r,
            x1, y2 - r, x1, y1 + r, x1, y1 + r, x1, y1]


# --- drawing ----------------------------------------------------------------------------------------------


def draw_avatar(canvas: tk.Canvas, x: float, y: float, r: float, name: str, kind: str,
                on_green: bool = False, tags: tuple = (), members: list[str] | None = None) -> None:
    """A hex avatar: a cluster as the Hive logo ring with a member's initials in each filled seat (R134; white
    on a selected green row), You and a Nest in the primary green, an agent in muted grey with initials."""
    if kind == "cluster":
        draw_cluster_avatar(canvas, x, y, r, members or [], on_green, tags)
        return
    fill = MINE if name == "You" or kind == "nest" else AVATAR
    ink = ON_MINE
    if on_green and fill == MINE:  # a green hex would vanish into the selected row: turned inside out
        fill, ink = ON_MINE, MINE
    canvas.create_polygon(hexagon_points(x, y, r), fill=fill, outline="", tags=tags)
    canvas.create_text(x, y, text=initials(name), fill=ink, font=("Segoe UI", max(7, int(r * 0.5)), "bold"),
                       tags=tags)


def cluster_seats(members: list[str]) -> list[str]:
    """What the six seats of a cluster icon hold: each member's initials, or five and the number of the rest."""
    if len(members) <= 6:
        return [initials(m) for m in members]
    return [initials(m) for m in members[:5]] + [f"+{len(members) - 5}"]


def draw_cluster_avatar(canvas: tk.Canvas, x: float, y: float, r: float, members: list[str], on_green: bool,
                        tags: tuple) -> None:
    """The logo ring, about 1.5 r each way so that two letters fit a seat. An empty cluster is the plain logo."""
    seats = cluster_seats(members)
    hex_r = r * 0.52
    fill, ink = (ON_MINE, MINE) if on_green else (MINE, ON_MINE)
    for i, (hx, hy) in enumerate(ring_positions(6, x, y, hex_r)):
        taken = i < len(seats)
        solid = taken or not seats
        canvas.create_polygon(hexagon_points(hx, hy, hex_r * 0.97), fill=fill if solid else "",
                              outline="" if solid else fill if on_green else LINE, tags=tags)
        if taken:  # a pixel size: the hex does not grow with display scaling, so neither may its letters
            canvas.create_text(hx, hy, text=seats[i], fill=ink, font=("Segoe UI", -max(8, int(hex_r * 0.85)), "bold"),
                               tags=tags)


def _member_names(chat: dict) -> list[str]:
    names = chat.get("names") or {}
    return [names.get(m, m) for m in chat.get("members") or []]


def draw_bubble(canvas: tk.Canvas, edge: float, y: float, text: str, mine: bool, max_w: float,
                tail: bool) -> tuple[float, float, float]:
    """One bubble whose outer side touches `edge` (right edge for yours, left edge for theirs).
    Returns (x1, x2, bottom)."""
    fg = ON_MINE if mine else INK
    item = canvas.create_text(0, 0, text=text, font=FONT_BUBBLE, fill=fg, anchor="nw", width=max_w - 2 * PAD_X)
    x1, y1, x2, y2 = canvas.bbox(item)
    w, h = x2 - x1, y2 - y1
    if mine:
        bx2, bx1 = edge, edge - w - 2 * PAD_X
    else:
        bx1, bx2 = edge, edge + w + 2 * PAD_X
    by1, by2 = y, y + h + 2 * PAD_Y
    canvas.coords(item, bx1 + PAD_X, by1 + PAD_Y)
    fill = MINE if mine else THEIRS
    shape = canvas.create_polygon(rounded_rect(bx1, by1, bx2, by2, BUBBLE_R), smooth=True, fill=fill, outline="")
    if tail:  # the little curl at the bottom corner on the last bubble of a run
        if mine:
            pts = [bx2 - 10, by2 - 14, bx2 - 2, by2 - 6, bx2 + 5, by2, bx2 - 9, by2 - 1, bx2 - 16, by2 - 3]
        else:
            pts = [bx1 + 10, by2 - 14, bx1 + 2, by2 - 6, bx1 - 5, by2, bx1 + 9, by2 - 1, bx1 + 16, by2 - 3]
        canvas.tag_lower(canvas.create_polygon(pts, smooth=True, fill=fill, outline=""), item)
    canvas.tag_lower(shape, item)
    return bx1, bx2, by2


def draw_chat(canvas: tk.Canvas, chat: dict, width: int, now: dt.datetime | None = None,
              limit: int | None = None) -> int:
    """The conversation onto `canvas` (only the newest `limit` messages when given, under a tappable
    "earlier" line); returns the height used. Each message is several canvas items, so a long chat drawn
    whole cost a quarter second on every tap and resize."""
    canvas.delete("all")
    rows = chat["messages"]
    hidden = max(0, len(rows) - limit) if limit else 0
    # a Nest chat is a group too: any of that repo's agents may write, so each message says who (R114)
    group = chat["kind"] in ("cluster", "nest") or len({m["from"] for m in rows if not m["mine"]}) > 1
    max_w = max(160, min(420, int(width * 0.66)))
    avatar_r = 18 if touch_mode() else 14  # R112: a finger-sized avatar to tap (R113)
    left = 14 + ((2 * avatar_r + 6) if group else 0)
    y = 14.0
    if not rows:
        hello = "No messages yet." if chat.get("readonly") else "No messages yet. Say hello below."
        canvas.create_text(width / 2, 60, text=hello, font=FONT_NAME, fill=SUBTLE)
        return 120
    if hidden:
        canvas.create_text(width / 2, y, text=f"Show earlier messages ({hidden})", font=FONT_NAME,
                           fill=COLORS["primary"], anchor="n", tags=("earlier",))
        y += 22
        rows = rows[hidden:]
    for m, mark in zip(rows, layout_runs(rows)):
        when = local_time(m.get("ts"))
        if mark["time_line"]:
            y += 6
            canvas.create_text(width / 2, y, text=separator_text(when, now), font=FONT_META, fill=SUBTLE,
                               anchor="n")
            y += 22
        elif mark["first"]:
            y += GROUP_GAP - RUN_GAP
        if m.get("system"):
            item = canvas.create_text(width / 2, y, text=m["body"], font=FONT_NAME, fill=SUBTLE, anchor="n",
                                      width=max_w)
            y = canvas.bbox(item)[3] + 10
            continue
        member_tags = ("member", f"slot:{m['from']}") if not m.get("from_nest") else ()
        if not m["mine"] and mark["first"] and group:
            canvas.create_text(left + 10, y, text=m["sender"], font=FONT_NAME, fill=SUBTLE, anchor="nw",
                               tags=member_tags)
            y += 15
        edge = width - 14 if m["mine"] else left
        _, _, bottom = draw_bubble(canvas, edge, y, m["body"], m["mine"], max_w, mark["last"])
        if not m["mine"] and group and mark["last"]:
            draw_avatar(canvas, 14 + avatar_r, bottom - avatar_r, avatar_r, m["sender"], "agent",
                        tags=member_tags)
        y = bottom + RUN_GAP
        if m["mine"] and m.get("show_receipt"):
            colour = COLORS["error"] if m["receipt"].startswith("Not ") else SUBTLE  # not delivered, not awake
            item = canvas.create_text(width - 18, y + 1, text=m["receipt"], font=FONT_META, fill=colour,
                                      anchor="ne", width=width - 36, justify="right")
            y = max(y + 16, canvas.bbox(item)[3] + 3)
    return int(y + 16)


# --- the window -------------------------------------------------------------------------------------------


class MessagesWindow:
    """One Messages window per launcher; `root_of` gives the active project folder (or None)."""

    def __init__(self, master: tk.Misc, root_of: Callable[[], Path | None],
                 device_of: Callable[[], str | None] | None = None) -> None:
        self.root_of = root_of
        self._recorder = dictation.new_recorder(device_of)  # R133
        self._early: dictation.EarlyWriter | None = None  # writes out the pauses of the open recording
        self._levels = [0.0] * METER_BARS  # the newest bar heights (0 to 1), for the meter
        self._floor, self._peak = 0.02, 0.05  # what the meter takes for silence and for loud
        self._voice_since = 0.0  # when the recording, or the writing out, began
        self._meter_job: str | None = None
        self._meter_step = 0
        self._recording: tuple[str, str] | None = None  # the chat being dictated into, while the mic is open
        self._record_job: str | None = None  # the timer that stops a forgotten recording
        self._writing: list[tuple[tuple[str, str], dictation.Job]] = []  # (chat, words on the way)
        self._photos: dict[tuple[str, int], object] = {}  # button art, kept alive while shown
        self.win = tk.Toplevel(master)
        # Unseen until it is built and drawn: setting the icon shows the window at once (Windows), which
        # flashed an empty one that then filled in.
        self.win.attributes("-alpha", 0.0)
        self.win._root().after(REVEAL_MS, self._reveal)
        self.win._root().after(WARM_MS, dictation.warm)
        self.win.title("Pager Messages")
        self.win.geometry("940x640")
        self.win.minsize(640, 420)
        self.win.configure(bg=SURFACE)
        apply_app_icon(self.win)
        self.convs: list[dict] = []
        self.groups: dict = {"custom": [], "moves": {}, "names": {}, "folded": {}}  # R141: how the list is arranged
        self._list_rows: list[tuple[int, int, str, dict]] = []  # (top, bottom, "group" or "chat", it)
        self.current: str | None = None
        self.chat: dict | None = None
        self.chat_limit = CHAT_PAGE  # how many of the newest messages the open chat draws
        self.team: str | None = None  # R113: the cluster a private chat was opened from; its chips stay up
        self.team_info: dict | None = None  # the cluster the chips show now, or None for no chips
        self._sig: tuple | None = None
        self._new_target = tk.StringVar(value="")
        self._draft = tk.StringVar(value="")
        self._drafts: dict[tuple[str, str], str] = {}  # unsent text, per (project, chat)
        self._draft_for: tuple[str, str] | None = None  # the chat the compose box belongs to now
        self._shown: tuple | None = None  # (which chat and member, how many messages) at the last draw
        self._error = tk.StringVar(value="")
        self._read_failed = False
        self._drawn_width = -1  # the chat canvas width the bubbles were last wrapped for
        self._drawn_height = 0  # and the height of what was drawn there
        self._resize_job: str | None = None
        self._short = False  # a short window gives the chat room: one row of chips, no member line
        self._build()
        self.win.bind("<Configure>", self._on_window_resize)
        self.win.bind("<Destroy>", self._on_destroy)
        self.win.bind("<Escape>", lambda e: self._discard_recording())
        self.win.update_idletasks()  # real widths for the first draw, so nothing re-wraps once it shows
        self.reload(force=True)
        self.win._root().after(REFRESH_MS, self._tick)  # on the root: see pager_panel._later

    def _reveal(self) -> None:
        if self.win.winfo_exists():
            self.win.attributes("-alpha", 1.0)

    # -- layout -------------------------------------------------------------------------------------------

    def _build(self) -> None:
        side = tk.Frame(self.win, bg=SIDEBAR, width=290)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        top = tk.Frame(side, bg=SIDEBAR)
        top.pack(fill="x", padx=14, pady=(14, 6))
        tk.Label(top, text="Messages", font=FONT_BIG, bg=SIDEBAR, fg=INK).pack(side="left")
        new = secondary_button(top, "New message", self._toggle_new,
                               tooltip="Start a chat with an agent or a whole cluster.")
        new.pack_configure(side="right", padx=0)
        tools = tk.Frame(side, bg=SIDEBAR)
        tools.pack(fill="x", padx=14, pady=(0, 6))
        secondary_button(tools, "Clear all", self.on_clear_all,
                         tooltip="Empty this list and every chat. The pager's mailboxes keep the messages.")
        secondary_button(tools, "Remove agent", self.on_remove_agent,
                         tooltip="Take the agent of the open private chat off the pager.")
        self.new_row = tk.Frame(side, bg=SIDEBAR)
        tk.Label(self.new_row, text="To:", bg=SIDEBAR, fg=SUBTLE, font=FONT_BUBBLE).pack(side="left")
        self.new_combo = ttk.Combobox(self.new_row, textvariable=self._new_target, state="readonly", width=18)
        self.new_combo.pack(side="left", padx=6)
        self.new_combo.bind("<<ComboboxSelected>>", lambda e: self._start_new())
        self.list_canvas = tk.Canvas(side, bg=SIDEBAR, highlightthickness=0, bd=0)
        self.list_canvas.pack(fill="both", expand=True)
        self.list_canvas.bind("<ButtonRelease-1>", self._on_list_click)  # a tap, not the end of a drag
        self.list_canvas.bind("<Button-3>", self._on_list_menu)
        self.list_canvas.bind("<Configure>", lambda e: self._draw_list())
        self._wheel(self.list_canvas)

        tk.Frame(self.win, bg=LINE, width=1).pack(side="left", fill="y")
        main = tk.Frame(self.win, bg=SURFACE)
        main.pack(side="left", fill="both", expand=True)
        self.header = tk.Canvas(main, bg=SURFACE, height=86, highlightthickness=0, bd=0)
        self.header.pack(fill="x")
        self.header.bind("<Configure>", lambda e: self._draw_header())
        self.chips = tk.Canvas(main, bg=SURFACE, height=36, highlightthickness=0, bd=0)
        self.chips.tag_bind("chip", "<ButtonRelease-1>", self._on_chip)
        self._wheel(self.chips)  # a big cluster's chips scroll past CHIP_ROWS rows
        self.chips.bind("<Configure>", lambda e: self._draw_chips() if self.chat else None)
        self._chips_line = tk.Frame(main, bg=LINE, height=1)
        self._chips_line.pack(fill="x")
        # packed before the chat, so a short window shrinks the chat and never cuts off the compose box
        self.compose = tk.Frame(main, bg=SURFACE)
        self.compose.pack(side="bottom", fill="x", padx=12, pady=(4, 10))
        # the notices above the box wrap to its width: cut off, "you are writing to the whole cluster" is lost
        self.compose.bind("<Configure>", lambda e: [w.configure(wraplength=max(160, e.width - 24))
                                                    for w in (self.readonly_label, self.error_label)])
        self.compose.bind("<Configure>", lambda e: self.voice_label.configure(
            wraplength=max(120, e.width - METER_BARS * 6 - 50)), add="+")
        body = tk.Frame(main, bg=SURFACE)
        body.pack(fill="both", expand=True)
        self.chat_canvas = tk.Canvas(body, bg=SURFACE, highlightthickness=0, bd=0)
        bar = ttk.Scrollbar(body, orient="vertical", command=self.chat_canvas.yview)
        self.chat_canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.chat_canvas.pack(side="left", fill="both", expand=True)
        self.chat_canvas.bind("<Configure>", self._on_chat_resize)
        self.chat_canvas.tag_bind("member", "<ButtonRelease-1>", self._on_member_tap)
        self.chat_canvas.tag_bind("earlier", "<ButtonRelease-1>", self._on_earlier)
        self._wheel(self.chat_canvas)

        self.readonly_label = tk.Label(self.compose, text="", bg=SURFACE, fg=SUBTLE, font=FONT_NAME)
        self.pill = tk.Canvas(self.compose, height=38, bg=SURFACE, highlightthickness=0, bd=0)
        self.entry = tk.Entry(self.pill, textvariable=self._draft, relief="flat", bd=0, font=FONT_BUBBLE,
                              bg=SURFACE, fg=INK, insertbackground=INK, highlightthickness=0)
        self.entry.bind("<Return>", lambda e: self.on_send())
        self.entry.bind("<KP_Enter>", lambda e: self.on_send())  # the keypad's Enter sends too
        self.pill.bind("<Configure>", lambda e: self._draw_pill())
        self.pill.tag_bind("send", "<ButtonRelease-1>", lambda e: None if touch_dragging() else self.on_send())
        self.pill.tag_bind("mic", "<ButtonRelease-1>", lambda e: None if touch_dragging() else self.on_mic())
        for tag in ("send", "mic"):
            self.pill.tag_bind(tag, "<Enter>", lambda e: self.pill.configure(cursor="hand2"))
            self.pill.tag_bind(tag, "<Leave>", lambda e: self.pill.configure(cursor=""))
        # the microphone's strip: a moving picture of what it is doing, and the words about it
        self.voice_row = tk.Frame(self.compose, bg=SURFACE)
        self.meter = tk.Canvas(self.voice_row, width=METER_BARS * 6 + 4, height=28, bg=SURFACE,
                               highlightthickness=0, bd=0)
        self.meter.pack(side="left", padx=(14, 8))
        self.voice_label = tk.Label(self.voice_row, text="", bg=SURFACE, fg=INK, font=FONT_NAME, anchor="w",
                                    justify="left")
        self.voice_label.pack(side="left", fill="x", expand=True)
        self.error_label = tk.Label(self.compose, textvariable=self._error, bg=SURFACE, fg=COLORS["error"],
                                    font=FONT_NAME, anchor="w")

    def _wheel(self, canvas: tk.Canvas) -> None:
        bind_mousewheel(canvas)  # the launcher's wheel, and its drag to scroll in touch mode (R112)

    def _draw_pill(self) -> None:
        c = self.pill
        c.delete("all")
        c.configure(cursor="")  # the hand's item is gone, and with it the <Leave>; a new item under it sets it again
        touch = touch_mode()
        h, send_r, field_h = (52, 21, 32) if touch else (38, 13, 24)  # a finger-sized send button in touch mode
        if int(c.cget("height")) != h:
            c.configure(height=h)
        w = max(c.winfo_width(), 200)
        c.create_polygon(rounded_rect(1, 2, w - 1, h - 2, 17), smooth=True, fill=SURFACE, outline=LINE)
        c.create_window(16, h / 2, window=self.entry, anchor="w", width=max(60, w - 4 * send_r - 48),
                        height=field_h)
        cx = w - send_r - 7
        self._round_button(cx, h / 2, send_r, "send", "send")
        self._round_button(cx - 2 * send_r - 8, h / 2, send_r, self._mic_state(), "mic")

    def _round_button(self, x: float, y: float, r: int, kind: str, tag: str) -> None:
        """A round button on the pill: smooth art, or canvas shapes when Pillow is missing."""
        c = self.pill
        if not voice_art.AVAILABLE:
            fill = {"send": MINE, "mic_on": COLORS["error"]}.get(kind, THEIRS)
            c.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline="", tags=(tag,))
            text = {"send": "↑", "mic": "Mic", "mic_on": "■", "mic_busy": "…"}[kind]
            c.create_text(x, y, text=text, fill=INK if fill == THEIRS else ON_MINE, font=("Segoe UI", 9, "bold"),
                          tags=(tag,))
            return
        photo = self._photos.get((kind, r))
        if photo is None:
            photo = self._photos[(kind, r)] = voice_art.to_photo(voice_art.chat_button_image(kind, 2 * r), c)
        # an unseen disc under the picture: the whole circle takes the tap, not just its drawn pixels
        c.create_oval(x - r, y - r, x + r, y + r, fill=SURFACE, outline="", tags=(tag,))
        c.create_image(x, y, image=photo, tags=(tag,))

    # -- dictation (R133) -----------------------------------------------------------------------------------

    def _mic_state(self) -> str:
        if self._recording is not None:
            return "mic_on"
        return "mic_busy" if any(chat == self._draft_for for chat, _ in self._writing) else "mic"

    def _show_voice(self) -> None:
        """The mic button and the line under the box say what the microphone is doing."""
        note = self._voice_note()
        self.voice_label.configure(text=note)
        if note and self.pill.winfo_manager():
            self.voice_row.pack(fill="x", pady=(4, 0), after=self.pill)
            self._draw_meter()
            if self._meter_job is None:
                self._meter_job = self.win._root().after(METER_MS, self._animate_voice)
        else:
            self.voice_row.pack_forget()
        self._draw_pill()

    def _voice_note(self) -> str:
        state = self._mic_state()
        if state == "mic":
            return ""
        seconds = int(time.monotonic() - self._voice_since)
        if state == "mic_on":
            heard = self._early.text if self._early else ""
            if len(heard) > 48:  # the newest words, short enough to leave a small window its chat
                heard = "…" + heard[-47:]
            first = f"Listening {seconds // 60}:{seconds % 60:02d} · ■ when done, Esc cancels"
            return first + (f"\nHeard: {heard}" if heard else "")
        if not dictation.loaded():
            return "Loading the speech model (first time only), then writing out what you said…"
        return "Writing out what you said…"

    def _draw_meter(self) -> None:
        """Level bars that follow your voice while it records; dots that run while it writes out."""
        c = self.meter
        c.delete("all")
        if self._recording is not None:
            for i, level in enumerate(self._levels):
                half = 2 + 11 * level
                x = 3 + i * 6
                c.create_line(x, 14 - half, x, 14 + half, width=3, capstyle="round", fill=COLORS["error"],
                              tags=("bar",))
            return
        for i in range(3):
            lit = (self._meter_step // 3) % 3 == i
            x, r = 24 + i * 14, 5 if lit else 3
            c.create_oval(x - r, 14 - r, x + r, 14 + r, outline="", fill=MINE if lit else LINE, tags=("dot",))

    def _animate_voice(self) -> None:
        self._meter_job = None
        if not self.win.winfo_exists() or self._mic_state() == "mic":
            return
        self._meter_step += 1
        level = getattr(self._recorder, "level", None)
        height = 0.0
        if level and self._recording is not None:
            height, self._floor, self._peak = meter_step(level(), self._floor, self._peak)
        self._levels = self._levels[1:] + [height]
        note = self._voice_note()
        if note != self.voice_label.cget("text"):
            self.voice_label.configure(text=note)
        self._draw_meter()
        self._meter_job = self.win._root().after(METER_MS, self._animate_voice)

    def on_mic(self) -> None:
        if self._recording is not None:
            self._stop_recording()
        elif self._draft_for is not None and self._mic_state() == "mic":
            self._error.set("")
            problem = dictation.not_ready()
            if problem:
                self._error.set(problem)
                return
            try:
                self._recorder.start()
            except OSError as exc:
                self._error.set(str(exc))
                return
            self._recording = self._draft_for
            self._voice_since = time.monotonic()
            self._levels = [0.0] * METER_BARS
            self._floor, self._peak = 0.02, 0.05
            peek = getattr(self._recorder, "peek", None)
            self._early = dictation.EarlyWriter(peek) if peek else None
            self._record_job = self.win._root().after(dictation.MAX_SECONDS * 1000, self._stop_recording)
            if self._recorder.device_notice:
                self._error.set(self._recorder.device_notice)
            self._show_voice()

    def _end_recording(self) -> tuple[tuple[str, str] | None, bytes]:
        """Close the microphone: (the chat it was open for, what it heard)."""
        chat, self._recording = self._recording, None
        if self._record_job is not None:
            self.win._root().after_cancel(self._record_job)
            self._record_job = None
        if chat is None:
            return None, b""
        try:
            return chat, self._recorder.stop()
        except Exception as exc:  # the device was unplugged mid-recording
            self._error.set(f"The recording was lost: {exc}")
            return None, b""

    def _stop_recording(self) -> None:
        chat, wav = self._end_recording()
        early, self._early = self._early, None
        if chat is not None:
            self._writing.append((chat, dictation.Job(wav, early.finish if early else None)))
            self._voice_since = time.monotonic()
            self.win._root().after(40, self._poll_dictation)
        elif early:
            early.cancel()
        if self.win.winfo_exists():
            self._show_voice()

    def _discard_recording(self) -> None:
        if self._recording is not None:
            self._end_recording()
            if self._early:
                self._early.cancel()
                self._early = None
            self._show_voice()

    def _poll_dictation(self) -> None:
        """Hand finished words to their own chat: the box if it is still open, else its saved draft."""
        if not self.win.winfo_exists():
            return
        finished = [(chat, job) for chat, job in self._writing if job.done]
        if not finished:
            if self._writing:
                self.win._root().after(40, self._poll_dictation)
            return
        self._writing = [item for item in self._writing if item not in finished]
        for chat, job in finished:
            if job.error:
                self._error.set(job.error)
            elif chat == self._draft_for:
                at = self.entry.index("insert")
                before, after = self._draft.get()[:at], self._draft.get()[at:]
                words = (" " if before and not before.endswith(" ") else "") + job.text
                words += " " if after and not after.startswith(" ") else ""
                self._draft.set(before + words + after)
                self.entry.icursor(at + len(words))
                self.entry.focus_set()
                self.entry.update_idletasks()
                self.entry.tk.call("tk::EntrySeeInsert", self.entry)  # scroll to the words, as typing does
            else:
                self._drafts[chat] = f"{self._drafts.get(chat, '')} {job.text}".strip()
        if self._writing:
            self.win._root().after(40, self._poll_dictation)
        self._show_voice()

    def _stop_recording_if_open(self) -> None:
        """No box to write into (a read-only chat, no project): the recording stops."""
        if self._recording is not None:
            self._stop_recording()

    def _on_destroy(self, event) -> None:
        if event.widget is self.win and self._recording is not None:
            self._recording = None
            if self._early:
                self._early.cancel()
            try:
                self._recorder.stop()  # release the microphone with the window
            except Exception:
                pass

    # -- data ---------------------------------------------------------------------------------------------

    def reload(self, force: bool = False) -> None:
        """Read the conversations again when a mailbox changed (or when forced)."""
        from hive_planner import pager, pager_chat, pager_chat_groups

        root = self.root_of()
        # the top bar names the project whose messages these are; it follows a switch of the active project
        self.win.title("Pager Messages" if root is None else f"Pager Messages: {Path(root).name or root}")
        if root is None:
            # forget what was read, so the project coming back is read again even though no mailbox changed
            self.convs, self.chat, self.current, self.team, self._sig = [], None, None, None, None
            self.team_info = None
            self.chat_limit = CHAT_PAGE
            self._read_failed = True  # the message below goes away with the next good read
            self._error.set("No project linked. Open Projects and set an active folder.")
            self._draw_list()
            self._draw_header()
            self._draw_chips()
            self._draw_chat()
            self._show_compose(None)
            return
        try:
            sig = (str(root), pager_chat.signature(root), touch_mode(),  # touch switched: redraw at its sizes
                   pager_chat_groups.stamp(root),  # regrouped in another window
                   int(time.time() // 600))  # a chat turns Quiet with time, with no mailbox changing
            if sig == self._sig and not force:
                return
            if self._sig is not None and self._sig[0] != sig[0]:
                self.current, self.team = None, None  # another project: its own chats, not the last one's
                self.chat_limit = CHAT_PAGE
            config = pager.load_config(root)
            msgs = pager_chat.all_messages(root, config)  # read once: the list and the open chat share it
            self.convs = pager_chat.conversations(root, msgs)
            self.groups = pager_chat_groups.load(root)
            names = [a for a in sorted(config["slots"]) if a not in pager.RESERVED]
            self.new_combo.configure(values=sorted(config["clusters"]) + names + _nest_targets(config))
            if self.current is None and self.convs:
                self.current = self.convs[0]["key"]
            self.chat = pager_chat.conversation(root, self.current, msgs) if self.current else None
            self.team_info = self._team_of(config)
            self._sig = sig  # only once read: a failed read is tried again on the next tick
        except (pager.PagerError, OSError) as exc:
            self._error.set(str(exc))
            self._read_failed = True
            return
        if self._read_failed:  # the read works again: its error no longer applies
            self._read_failed = False
            self._error.set("")
        if self.chat:
            # "new:<name>" becomes the chat's own key: if that agent leaves, its history still opens, read-only
            self.current = self.chat["key"]
            self._keep_draft((str(root), self.chat["key"]))
        self._draw_list()
        self._draw_header()
        self._draw_chat(keep_bottom=True)
        self._show_compose(self.chat)
        self._draw_pill()

    def _keep_draft(self, chat_id: tuple[str, str]) -> None:
        """Each chat keeps its own unsent text: switching chats must never carry words to someone else."""
        if chat_id == self._draft_for:
            return
        if self._recording is not None:
            self._stop_recording()  # its words stay with the chat they were spoken in
        if self._draft_for is not None:
            self._drafts[self._draft_for] = self._draft.get()
            self._draft.set(self._drafts.pop(chat_id, ""))
        self._draft_for = chat_id

    def _tick(self) -> None:
        if not self.win.winfo_exists():
            return
        # the next tick is booked first: one reload that fails unexpectedly must not freeze the window for good
        self.win._root().after(REFRESH_MS, self._tick)  # on the root: see pager_panel._later
        self.reload()

    def select(self, key: str, team: str | None = None) -> None:
        """Open one conversation. `team` keeps a cluster's chips over a private chat opened from them."""
        root = self.root_of()
        if self._sig is not None and root is not None and str(root) != self._sig[0]:
            # asked for just after a project switch: open it there, not the new project's first chat
            self._sig, self.current = None, None
        if key != self.current:
            self.chat_limit = CHAT_PAGE
        self.current, self.team = key, team
        self._error.set("")
        self.reload(force=True)  # draws the chat once; a second full draw here doubled the cost of every tap
        self.chat_canvas.yview_moveto(1.0)

    # -- conversation list --------------------------------------------------------------------------------

    def _draw_list(self) -> None:
        from hive_planner import pager_chat_groups

        c = self.list_canvas
        c.delete("all")
        width = max(c.winfo_width(), 260)
        y = 4
        now = dt.datetime.now().astimezone()
        current = self.chat["key"] if self.chat else self.current
        self._list_rows = []
        for group in pager_chat_groups.arrange(self.groups, self.convs):
            tall = 44 if touch_mode() else GROUP_ROW  # a finger-sized heading in touch mode
            self._draw_group(c, y + (tall - GROUP_ROW) // 2, width, group)
            self._list_rows.append((y, y + tall, "group", group))
            y += tall
            # a folded group still shows the chat that is open, so the person sees where they are
            for conv in group["chats"]:
                if group["folded"] and not (conv["key"] == current or (current or "").startswith(conv["key"] + ":")):
                    continue
                self._draw_row(c, y, width, conv, current, now)
                self._list_rows.append((y, y + 68, "chat", conv))
                y += 68
        if not self.convs:
            c.create_text(width / 2, 40, text="No conversations yet.\nStart one with New message.", font=FONT_NAME,
                          fill=SUBTLE, justify="center")
        # never shorter than the view: Tk lets a short scroll area be wheeled down, leaving a gap above the list
        c.configure(scrollregion=(0, 0, width, max(y + 8, c.winfo_height())))

    def _draw_group(self, c: tk.Canvas, y: int, width: int, group: dict) -> None:
        mark = "▸" if group["folded"] else "▾"
        stop = width - 16
        if group["folded"] and group["waiting"]:  # what is waiting inside must not be folded out of sight
            count = str(group["waiting"]) if group["waiting"] < 100 else "99+"
            c.create_oval(width - 36, y + 5, width - 16, y + 25, fill=MINE, outline="")
            c.create_text(width - 26, y + 15, text=count, font=FONT_META, fill=ON_MINE)
            stop = width - 42
        title = group["title"]
        label = c.create_text(16, y + 15, text=f"{mark}  {title} ({len(group['chats'])})", font=FONT_NAME,
                              fill=SUBTLE, anchor="w")
        while c.bbox(label)[2] > stop and len(title) > 1:
            title = title[:-1]
            c.itemconfigure(label, text=f"{mark}  {title.rstrip()}… ({len(group['chats'])})")

    def _draw_row(self, c: tk.Canvas, y: int, width: int, conv: dict, current: str | None,
                  now: dt.datetime) -> None:
        # a Nest chat opened at one of its clusters (nest:<peer>:<cluster>) is still that Nest's row
        chosen = conv["key"] == current or (current or "").startswith(conv["key"] + ":")
        if chosen:
            c.create_polygon(rounded_rect(8, y, width - 8, y + 64, 10), smooth=True, fill=MINE, outline="")
        ink, sub = (ON_MINE, ON_MINE) if chosen else (INK, SUBTLE)
        draw_avatar(c, 34, y + 32, 20, conv["title"], conv["kind"], on_green=chosen,
                    members=_member_names(conv))
        when = c.create_text(width - 16, y + 15, text=list_time(local_time(conv["last_ts"]), now),
                             font=FONT_NAME, fill=sub, anchor="ne")
        stop = c.bbox(when)[0] - 8 if c.itemcget(when, "text") else width - 16
        title = conv["title"]
        name = c.create_text(64, y + 14, text=title, font=FONT_ROW_TITLE, fill=ink, anchor="nw")
        while c.bbox(name)[2] > stop and len(title) > 1:  # a long name is shortened short of the time
            title = title[:-1]
            c.itemconfigure(name, text=title.rstrip() + "…")
        preview = conv["preview"] or conv["subtitle"]
        limit = max(10, int((width - 140) / 6.2))
        preview = preview if len(preview) <= limit else preview[: limit - 1] + "…"
        c.create_text(64, y + 35, text=preview.replace("\n", " "), font=FONT_NAME, fill=sub, anchor="nw")
        if conv["waiting"]:
            c.create_oval(width - 62, y + 34, width - 42, y + 54, fill=ON_MINE if chosen else MINE, outline="")
            count = str(conv["waiting"]) if conv["waiting"] < 100 else "99+"  # three digits overflow the badge
            c.create_text(width - 52, y + 44, text=count, font=FONT_META,
                          fill=MINE if chosen else ON_MINE)
        if conv["count"]:  # a cluster or Nest with nothing said has nothing to clear
            c.create_text(width - 24, y + 44, text="✕", font=FONT_NAME, fill=sub, tags=(f"clear:{conv['key']}",))
        c.create_rectangle(0, y, width, y + 64, outline="", fill="", tags=(f"row:{conv['key']}",))

    def _on_list_click(self, event) -> None:
        if touch_dragging():
            return  # the finger scrolled the list: no row is picked
        kind, item, offset = self._list_hit(event)
        if kind == "group":
            self._fold(item)
            return
        if kind is None:
            return
        width = max(self.list_canvas.winfo_width(), 260)
        if item["count"] and offset >= 30 and getattr(event, "x", 0) >= width - 38:  # the row's ✕
            self.on_clear(item)
        else:
            self.select(item["key"])

    def _list_hit(self, event) -> tuple[str | None, dict | None, float]:
        """What is under the pointer: a heading or a chat, and how far down its row."""
        y = self.list_canvas.canvasy(event.y)
        for top, bottom, kind, item in self._list_rows:
            if top <= y < bottom:
                return kind, item, y - top
        return None, None, 0

    def _on_list_menu(self, event) -> None:
        kind, item, _ = self._list_hit(event)
        if kind is None:
            return
        menu = tk.Menu(self.win, tearoff=0)
        if kind == "group":
            self._group_menu(menu, item)
        else:
            self._chat_menu(menu, item)
        menu.tk_popup(event.x_root, event.y_root)

    def _group_menu(self, menu: tk.Menu, group: dict) -> None:
        from hive_planner import pager_chat_groups

        menu.add_command(label="Unfold" if group["folded"] else "Fold", command=lambda: self._fold(group))
        menu.add_command(label="Rename group…", command=lambda: self.on_rename_group(group))
        if group["id"].startswith(pager_chat_groups.MINE):
            menu.add_command(label="Delete group",
                             command=lambda: self._arrange(pager_chat_groups.delete, group["id"]))

    def _chat_menu(self, menu: tk.Menu, conv: dict) -> None:
        from hive_planner import pager_chat_groups as groups

        into = tk.Menu(menu, tearoff=0)
        held = groups.group_of(self.groups, conv, dt.datetime.now(dt.timezone.utc))
        for group in groups.all_groups(self.groups):
            into.add_command(label=groups.title(self.groups, group), state="disabled" if group == held else "normal",
                             command=lambda g=group: self._arrange(groups.move, conv["key"], g))
        into.add_separator()
        into.add_command(label="New group…", command=lambda: self.on_new_group(conv))
        menu.add_cascade(label="Move to", menu=into)
        if conv["key"] in self.groups["moves"]:
            menu.add_command(label="Group it automatically",
                             command=lambda: self._arrange(groups.move, conv["key"], None))
        menu.add_separator()
        menu.add_command(label="Clear this chat", command=lambda: self.on_clear(conv),
                         state="normal" if conv["count"] else "disabled")
        agent = self._agent_of(conv["key"])
        if agent:
            menu.add_command(label=f"Remove {agent} from the pager", command=lambda: self.on_remove_agent(agent))

    # -- groups (R141) ------------------------------------------------------------------------------------

    def _fold(self, group: dict) -> None:
        from hive_planner import pager_chat_groups

        self._arrange(pager_chat_groups.fold, group["id"], not group["folded"])

    def _arrange(self, action: Callable[..., object], *args, shown: Path | None = None) -> None:
        """One change to how the list is grouped, for the project the window shows (`shown`: the one it showed
        when a question was asked)."""
        from hive_planner import pager, pager_chat_groups

        root = self.root_of()
        if root is None or self._sig is None or str(root) != self._sig[0] or shown not in (None, root):
            self.reload(force=True)
            return
        try:
            action(root, *args)
        except (pager.PagerError, OSError) as exc:
            self._error.set(str(exc))
            return
        self._error.set("")
        self.groups = pager_chat_groups.load(root)
        self._draw_list()

    def on_new_group(self, conv: dict) -> None:
        from hive_planner import pager_chat_groups

        root = self.root_of()
        name = simpledialog.askstring("New group", "Name of the group:", parent=self.win)
        if name and name.strip():
            self._arrange(pager_chat_groups.create, name, conv["key"], shown=root)

    def on_rename_group(self, group: dict) -> None:
        from hive_planner import pager_chat_groups

        root = self.root_of()
        name = simpledialog.askstring("Rename group", "Name of the group:", initialvalue=group["title"],
                                      parent=self.win)
        if name and name.strip():
            self._arrange(pager_chat_groups.rename, group["id"], name, shown=root)

    # -- clearing and removing (R126, R127) ---------------------------------------------------------------

    def _change(self, action: Callable[[Path], object], question: str, only: str | None = None) -> None:
        """Ask, then run one pager change for the project the window shows. `only` names the one chat it changes:
        with another chat open, that one stays open."""
        from hive_planner import pager

        root = self.root_of()
        if root is None or self._sig is None or str(root) != self._sig[0]:
            self.reload(force=True)
            return
        if not messagebox.askyesno("Pager", question, parent=self.win):
            return
        if self.root_of() != root:  # the project switched while the question was open
            self.reload(force=True)
            self._error.set("The active project changed, so nothing was done.")
            return
        try:
            action(root)
        except (pager.PagerError, OSError) as exc:
            self._error.set(str(exc))
            return
        if only is None or only == self.current:
            self.current, self.chat, self.team, self.team_info = None, None, None, None
        self.reload(force=True)
        if self.chat is None:  # nothing left to open: the header, chips and compose box are emptied too
            self._draw_header()
            self._draw_chips()
            self._draw_chat()
            self._show_compose(None)

    def on_clear(self, conv: dict) -> None:
        from hive_planner import pager_chat

        self._change(lambda root: pager_chat.clear(root, conv["key"]),
                     f"Clear the chat {conv['title']!r}? Its messages leave this window.", only=conv["key"])

    def on_clear_all(self) -> None:
        from hive_planner import pager_chat

        self._change(lambda root: pager_chat.clear(root), "Clear every chat? All messages leave this window.")

    @staticmethod
    def _agent_key(agent: str) -> str:
        from hive_planner import pager_chat

        return pager_chat.dm_key(agent)

    def _agent_of(self, key: str | None) -> str | None:
        """The agent of a private chat with you, while it is still on the pager."""
        from hive_planner import pager

        root = self.root_of()
        kind, _, rest = (key or "").partition(":")
        pair = rest.split("|")
        if root is None or kind != "dm" or pager.OPERATOR_SLOT not in pair:
            return None
        other = next((s for s in pair if s != pager.OPERATOR_SLOT), None)
        try:
            return other if other in pager.load_config(root)["slots"] else None
        except (pager.PagerError, OSError):
            return None

    def on_remove_agent(self, agent: str | None = None) -> None:
        from hive_planner import pager_onboard

        agent = agent or self._agent_of(self.current)
        if not agent:
            self._error.set("Open your private chat with an agent first, then press Remove agent.")
            return
        self._change(lambda root: pager_onboard.remove_slot(root, agent, operator_confirm=True, force=True),
                     f"Remove {agent!r} from the pager? It leaves every cluster and its unhandled messages are "
                     "cancelled.", only=self._agent_key(agent))

    def _toggle_new(self) -> None:
        if self.new_row.winfo_ismapped():
            self.new_row.pack_forget()
        else:
            self.new_row.pack(fill="x", padx=14, pady=(0, 6), before=self.list_canvas)

    def _start_new(self) -> None:
        target = self._new_target.get().strip()
        if not target:
            return
        self.new_row.pack_forget()
        if target.endswith(NEST_MARK):  # a Nest sharing a local name: only its Nest key reaches it
            self.select("nest:" + target[: -len(NEST_MARK)])
            self.entry.focus_set()
            return
        existing = [c["key"] for c in self.convs if c["key"] in (f"cluster:{target}", f"dm:{target}|operator",
                                                                  f"dm:operator|{target}")]
        self.select(existing[0] if existing else f"new:{target}")
        self.entry.focus_set()

    # -- chat ---------------------------------------------------------------------------------------------

    def _draw_header(self) -> None:
        c = self.header
        c.delete("all")
        if not self.chat:
            return
        width = max(c.winfo_width(), 300)
        drop = 14 if self.chat["kind"] == "cluster" else 0  # a cluster's ring is taller than one hex
        draw_avatar(c, width / 2, 30 + (2 if drop else 0), 20, self.chat["title"], self.chat["kind"],
                    members=_member_names(self.chat))
        c.create_text(width / 2, 58 + drop, text=self.chat["title"], font=FONT_HEADER, fill=INK)
        # a big cluster's member list wraps: anchored from its top, with the header grown to hold every line
        if self._short and self.chat["kind"] == "cluster" and self.chat["members"]:
            height = 74 + drop  # the chips below name the members already
        else:
            sub = c.create_text(width / 2, 67 + drop, text=self.chat["subtitle"], font=FONT_NAME, fill=SUBTLE,
                                width=width - 40, anchor="n", justify="center")
            height = max(86 + drop, int(c.bbox(sub)[3]) + 8)
        if int(c.cget("height")) != height:
            c.configure(height=height)
        self._draw_chips()

    # -- one member of a cluster (R113) --------------------------------------------------------------------

    def _team_of(self, config: dict) -> dict | None:
        """The cluster whose chips belong over the open chat: its own, or the one a private chat came from."""
        from hive_planner import pager_chat

        chat = self.chat
        if not chat:
            return None
        if chat["key"].startswith("cluster:"):
            return chat
        if not self.team or not chat["key"].startswith("dm:") or len(chat["members"]) != 1:
            return None
        team = pager_chat.describe(config, self.team)
        return {**team, "key": self.team} if chat["members"][0] in team["members"] else None

    def _draw_chips(self) -> None:
        """All, then one chip per member. All is the group chat; a name is your private chat with that member."""
        from hive_planner import pager

        c = self.chips
        c.delete("all")
        team = self.team_info
        members = [m for m in team["members"] if m != pager.OPERATOR_SLOT] if team else []
        if not members:
            c.pack_forget()
            return
        if not c.winfo_ismapped():
            c.pack(fill="x", before=self._chips_line)
        touch = touch_mode()
        chip_h, pad, gap = (44, 18, 8) if touch else (28, 12, 6)
        font = FONT if touch else FONT_NAME
        width = max(c.winfo_width(), 300)
        x, y = 12.0, 6.0
        names = team.get("names") or {}
        picked = "" if self.chat["key"] == team["key"] else self.chat["members"][0]
        for value, label in [("", "All")] + [(s, names.get(s, s)) for s in members]:
            probe = c.create_text(0, 0, text=label, font=font, anchor="nw")
            text_w = c.bbox(probe)[2] - c.bbox(probe)[0]
            c.delete(probe)
            chip_w = text_w + 2 * pad
            if x > 12 and x + chip_w > width - 12:
                x, y = 12.0, y + chip_h + gap
            fill, ink = (MINE, ON_MINE) if value == picked else (THEIRS, INK)
            tags = ("chip", f"chip:{value}") + (("chip-on",) if value == picked else ())
            c.create_polygon(rounded_rect(x, y, x + chip_w, y + chip_h, chip_h / 2), smooth=True, fill=fill,
                             outline=fill, tags=tags)
            c.create_text(x + chip_w / 2, y + chip_h / 2, text=label, font=font, fill=ink, tags=tags)
            x += chip_w + gap
        # at most CHIP_ROWS rows show; a big cluster's other chips scroll (wheel or drag), so the chat keeps room
        total = int(y + chip_h + 6)
        shown = min(total, int((1 if self._short else CHIP_ROWS) * (chip_h + gap) + 6))
        c.configure(height=shown, scrollregion=(0, 0, width, total))
        if total <= shown:
            c.yview_moveto(0)

    def _show_picked_chip(self) -> None:
        """Scroll the chip rows to the one that is lit."""
        box = self.chips.bbox("chip-on") if self.team_info else None
        if box:
            self.chips.yview_moveto((box[1] - 6) / float(self.chips.cget("scrollregion").split()[3]))

    def _on_chip(self, _event=None) -> None:
        if touch_dragging() or not self.team_info:
            return
        value = next((t[5:] for t in self.chips.gettags("current") if t.startswith("chip:")), None)
        if value:
            self.open_private(value)
        elif value == "":
            self.select(self.team_info["key"])
            self._show_picked_chip()

    def _on_earlier(self, _event=None) -> None:
        """Draw one more page of older messages, keeping the message that was at the top in view."""
        if touch_dragging():
            return
        c = self.chat_canvas
        before = float(c.cget("scrollregion").split()[3]) if c.cget("scrollregion") else 0.0
        self.chat_limit += CHAT_PAGE
        self._draw_chat(keep_bottom=False)
        after = float(c.cget("scrollregion").split()[3]) if c.cget("scrollregion") else 0.0
        if after > 0:
            c.yview_moveto(max(0.0, (after - before) / after))

    def _on_member_tap(self, _event=None) -> None:
        if touch_dragging():
            return
        slot = next((t[5:] for t in self.chat_canvas.gettags("current") if t.startswith("slot:")), None)
        if slot:
            self.open_private(slot)

    def open_private(self, slot: str | None) -> None:
        """Your private chat with one agent: the existing one, or a new one (R113)."""
        from hive_planner import pager, pager_chat

        if not slot or slot == pager.OPERATOR_SLOT:
            return
        key = pager_chat.dm_key(slot)
        if not any(c["key"] == key for c in self.convs):
            root = self.root_of()
            try:
                known = root is not None and slot in pager.load_config(root)["slots"]
            except (pager.PagerError, OSError):
                known = False
            if not known:  # an agent that has left: its old messages stay, but there is no one to write to
                self._error.set(f"{slot} is no longer on the pager.")
                return
            key = f"new:{slot}"
        team = self.team_info
        self.select(key, team["key"] if team and slot in team["members"] else None)
        self._show_picked_chip()
        self.entry.focus_set()

    def _on_window_resize(self, event) -> None:
        if event.widget is not self.win:
            return  # every child's resize reaches the window's binding too
        short = event.height < SHORT_WINDOW
        if short != self._short:
            self._short = short
            self._draw_header()

    def _on_chat_resize(self, event) -> None:
        """A long chat takes a while to lay out (hundreds of ms for hundreds of messages), and a window drag sends
        a <Configure> per step. Only a new width changes how bubbles wrap: a height change just resizes the
        scroll area, and a width change redraws once, after the drag pauses."""
        c = self.chat_canvas
        if event.width == self._drawn_width:
            if self._resize_job is not None:  # back to the width already drawn: nothing to re-wrap
                c._root().after_cancel(self._resize_job)
                self._resize_job = None
            region = c.cget("scrollregion").split()
            if len(region) == 4:
                # from what was drawn, not the last region: that one never came back down
                c.configure(scrollregion=(0, 0, region[2], max(self._drawn_height, event.height)))
            return
        if self._resize_job is not None:
            c._root().after_cancel(self._resize_job)
        self._resize_job = c._root().after(RESIZE_SETTLE_MS, self._redraw_after_resize)

    def _redraw_after_resize(self) -> None:
        self._resize_job = None
        if self.chat_canvas.winfo_exists():  # the window may have closed during the pause
            self._draw_chat(keep_bottom=True)

    def _draw_chat(self, keep_bottom: bool = True, to_bottom: bool = False) -> None:
        c = self.chat_canvas
        at_bottom = c.yview()[1] >= 0.999
        if not self.chat:
            c.delete("all")
            return
        width = max(c.winfo_width(), 320)
        self._drawn_width = c.winfo_width()
        view, count = self._draft_for, len(self.chat["messages"])
        if keep_bottom and not at_bottom and self._shown and self._shown[0] == view:
            # reading older messages while new ones arrive: draw that many more, so none drops off the top
            self.chat_limit += max(0, count - self._shown[1])
        self._shown = (view, count)
        height = draw_chat(c, self.chat, width, limit=self.chat_limit)
        self._drawn_height = height
        c.configure(scrollregion=(0, 0, width, max(height, c.winfo_height())))
        if to_bottom or (keep_bottom and at_bottom):
            c.yview_moveto(1.0)

    def _show_compose(self, chat: dict | None) -> None:
        for child in (self.readonly_label, self.pill, self.voice_row, self.error_label):
            child.pack_forget()
        if chat is None or chat["readonly"]:
            self._stop_recording_if_open()
        if chat is None:
            self.error_label.pack(fill="x")
            return
        if chat["readonly"]:
            self.readonly_label.configure(text=chat["readonly"])
            self.readonly_label.pack(pady=8)
        else:
            self.pill.pack(fill="x")
            self.error_label.pack(fill="x", padx=14)
            self._show_voice()

    def on_send(self) -> None:
        from hive_planner import pager, pager_chat

        root = self.root_of()
        if self._recording is not None:
            self._stop_recording()  # Send while speaking ends the recording; the words are checked before sending
            return
        if self._mic_state() == "mic_busy":
            return  # the line under the box says the words are on the way
        text = self._draft.get()
        if root is None or not self.chat or not text.strip():
            return
        if self._draft_for is not None and self._draft_for[0] != str(root):
            # the active project changed since this chat was drawn: the same chat name may exist there
            self.reload()
            self._error.set("The active project changed, so nothing was sent. Check the chat and send again.")
            return
        try:
            out = pager_chat.send(root, self.chat["key"], text)  # the chat on screen, which the text was typed in
        except (pager.PagerError, OSError) as exc:
            self._error.set(str(exc))
            return
        self._draft.set("")
        self.select(out["conv"], self.team)  # clears the old error, so the note on this send is set after it
        if out["skipped"]:
            self._error.set(f"Not delivered to: {', '.join(s['slot'] for s in out['skipped'])}")


NEST_MARK = " (Nest)"  # a name cannot hold a space, so no agent or cluster can end this way


def _nest_targets(config: dict) -> list[str]:
    """New message targets in linked Nests (R114): each Nest (its gateway), then each of its clusters."""
    from hive_planner import pager

    out = []
    for peer, row in sorted(config["nests"].items()):
        # a bare name means the local agent or cluster when there is one (R114), so the Nest is marked
        out.append(peer + NEST_MARK if peer in config["_names"] or peer in config["clusters"] else peer)
        try:
            remote = pager.load_config(Path(row["root"]))
        except (pager.PagerError, OSError):
            continue  # unreachable: its name still opens the chat, which says why it cannot be written to
        out += [f"{peer}:{name}" for name in sorted(remote["clusters"])]
    return out


def open_messages(app, key: str | None = None, root_of=None) -> MessagesWindow:
    """Open (or raise) the launcher's Messages window, optionally at one conversation. With `root_of`, the window
    is the one for that project folder (an added pager block, R123), kept apart from the active project's."""
    if root_of is None:
        window = getattr(app, "_messages_window", None)
    else:
        windows = getattr(app, "_folder_messages_windows", None)
        if windows is None:
            windows = app._folder_messages_windows = {}
        window = windows.get(str(root_of()))
    if window is None or not window.win.winfo_exists():
        def device_of() -> str | None:  # the microphone the Voice panel is set to
            try:
                return app.voice_controller.status()["input_device"]
            except Exception:  # no voice setup: the system's default microphone
                return None

        window = MessagesWindow(app.root, app._pager_root if root_of is None else root_of, device_of)
        if root_of is None:
            app._messages_window = window
        else:
            windows[str(root_of())] = window
    else:
        window.win.deiconify()
        window.win.lift()
    if key:
        window.select(key)
    return window
