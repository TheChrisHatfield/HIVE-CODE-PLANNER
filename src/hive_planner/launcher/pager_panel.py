"""hive-pager in the launcher (pager_system R110): clusters drawn as the Hive Planner logo, the Nest map,
the Controls card that adds agents to clusters, and the Settings card for the active project's pager.

The pure parts (snapshot, logo-ring geometry) carry no Tk state and are tested on their own; the panel only
draws what `snapshot` returns and calls the same pager functions the CLI and MCP use."""

from __future__ import annotations

import json
import math
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from hive_planner import pager_pulse
from hive_planner.launcher import responsive
from hive_planner.launcher import settings_layout as settings_ui
from hive_planner.launcher.pager_panel_org import OrgSection
from hive_planner.launcher.pager_panel_pulse import PulseSection
from hive_planner.launcher.theme import (
    COLORS,
    ENTRY_LOOK,
    FONT,
    FONT_BOLD,
    FONT_SECTION,
    attach_hover_tooltip,
    card,
    primary_button,
    secondary_button,
    touch_dragging,
    touch_mode,
)

# The logo (scripts/assets/build_icon.py): six pointy-top hexes of radius 0.145 on a ring of radius 0.27.
RING_RATIO = 0.27 / 0.145
HEX_R = 24  # one member hex on the Controls canvas
TOUCH_HEX_R = 28  # touch mode (launcher-shell-style R12): a hex at least 48 px across, a finger's width
AGENT_R, TOUCH_AGENT_R = 18, 25
LABEL_NAME = 28  # a longer cluster name is shortened in its drawing; the pickers show it whole
NEST_HEX_R = 30
NEST_RING = 128
REFRESH_MS = 5000
POLL_MS = 150
FONT_SMALL = ("Segoe UI", 8)
FONT_SMALL_BOLD = ("Segoe UI", 8, "bold")
PICKED_ACTIVE = "#047857"  # R131: a darker green than the active hex, and a paler one for an idle pick
PICKED_IDLE = "#a7f3d0"


# --- pure parts -------------------------------------------------------------------------------------------


def hexagon_points(cx: float, cy: float, radius: float) -> list[float]:
    """A pointy-top regular hexagon, flat for Canvas.create_polygon (the logo's own shape)."""
    flat: list[float] = []
    for i in range(6):
        angle = math.radians(60 * i - 30)
        flat += [cx + radius * math.cos(angle), cy + radius * math.sin(angle)]
    return flat


def ring_positions(count: int, cx: float, cy: float, hex_r: float) -> list[tuple[float, float]]:
    """Centres for `count` hexes around (cx, cy), as in the logo: the first six on its ring (top first,
    clockwise), then 12 on a second ring, 18 on a third, and so on."""
    spots: list[tuple[float, float]] = []
    ring = 1
    while len(spots) < count:
        radius = ring * RING_RATIO * hex_r
        for i in range(6 * ring):
            angle = math.radians(-90 + i * 60 / ring)
            spots.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
        ring += 1
    return spots[:count]


def initials(name: str) -> str:
    """The two letters a hex shows for an agent or a cluster (R134)."""
    parts = [p for p in name.replace("-", " ").replace("_", " ").replace("&", " ").split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return name[:2].upper()


def rings_for(count: int) -> int:
    """How many rings `count` hexes fill (at least one, so an empty cluster still looks like the logo)."""
    rings, room = 1, 6
    while room < count:
        rings += 1
        room += 6 * rings
    return rings


def cluster_extent(count: int, hex_r: float = HEX_R) -> float:
    """Half the width a cluster drawing needs: its outer ring plus one hex."""
    return rings_for(count) * RING_RATIO * hex_r + hex_r


def cluster_box(cluster: dict, r: float = HEX_R) -> tuple[float, float, float]:
    """(half width, top, bottom) of a cluster drawing around its centre, from the seats it really uses: a
    partly filled outer ring takes only its own height. A silo's outline encloses its whole outer ring."""
    if cluster.get("silo"):
        extent = cluster_extent(len(cluster["members"]), r) + 6
        return extent, -extent, extent
    seats = ring_positions(max(6, len(cluster["members"])), 0, 0, r)
    return (max(abs(x) for x, _ in seats) + r, min(y for _, y in seats) - r, max(y for _, y in seats) + r)


def even_positions(count: int, cx: float, cy: float, radius: float) -> list[tuple[float, float]]:
    """`count` points spread evenly round a circle (the Nest map): one or two side by side, so no line runs
    through a name beneath a hex; three or more starting at the top."""
    start = 0 if count <= 2 else -90
    return [(cx + radius * math.cos(math.radians(start + i * 360 / count)),
             cy + radius * math.sin(math.radians(start + i * 360 / count))) for i in range(count)]


def hex_r() -> float:
    """A member hex's radius in the mode in use: larger in touch mode so each hex is a finger-sized target."""
    return TOUCH_HEX_R if touch_mode() else HEX_R


def agent_r() -> float:
    return TOUCH_AGENT_R if touch_mode() else AGENT_R


def _later(widget: tk.Misc, ms: int, action: Callable[[], None]) -> None:
    """A timer kept on the application root. A widget's own timer stays queued after the widget is destroyed,
    but its callback is deleted and the name (made from a memory address) can be reused: the old timer then
    runs whatever new handler got that name. Each action checks that its widget still exists."""
    widget._root().after(ms, action)


def snapshot(root: Path) -> dict:
    """Everything the panel draws, read once: agents, clusters, this Nest and its peers, and the settings.
    A config that cannot be read comes back as {"error": ...} so the panel can say so instead of failing."""
    from hive_planner import (
        pager,
        pager_closed,
        pager_nests,
        pager_onboard,
        pager_presets,
    )

    try:
        config = pager.load_config(root)
        rows = pager_onboard.roster(root)
        nest = pager_nests.show(root)
        # without `busy`: the card does not show it, and it flips with every reply, which would redraw the card
        chats = [{k: v for k, v in c.items() if k != "busy"} for c in pager_onboard.open_chats(root)]
        chats += pager_onboard.other_ide_agents(root)  # not running chats, but listed so they can be removed
        presets = {"names": pager_presets.names(root), "loaded": pager_presets.loaded(root),
                   "selected": pager_presets.selected(root)}
    except (pager.PagerError, OSError) as exc:
        return {"error": str(exc), "root": str(root)}
    agents = {r["slot"]: {"slot": r["slot"], "id": r["id"], "display": r["display"], "bound": r["bound"],
                          "active": bool(r["running"] or r["listener"]), "unread": r["unread"]} for r in rows}
    for slot, agent in agents.items():  # R137: a closed chat that a page will run counts as active
        agent["closed"] = not agent["active"] and pager_closed.wakeable(root, config, slot)
        agent["wake_failed"] = agent["closed"] and pager_closed.last_failed(root, slot)
        agent["active"] = agent["active"] or (agent["closed"] and not agent["wake_failed"])
    clusters = []
    for name in sorted(config["clusters"]):
        body = config["clusters"][name]
        members = [{"name": slot, "kind": "slot", "active": agents.get(slot, {}).get("active", False),
                    "title": agents.get(slot, {}).get("display") or slot,
                    "gateway": slot == body["gateway"], "unread": agents.get(slot, {}).get("unread", 0)}
                   for slot in body["members"]]
        for child in body["children"]:
            inside = config["clusters"].get(child, {}).get("expanded", [])
            members.append({"name": child, "kind": "cluster", "gateway": False, "unread": 0,
                            "active": any(agents.get(s, {}).get("active") for s in inside)})
        clusters.append({"name": name, "mode": body["mode"], "silo": body["silo"], "gateway": body["gateway"],
                         "members": members, "active": sum(1 for s in body["expanded"]
                                                           if agents.get(s, {}).get("active")),
                         "size": len(body["expanded"])})
    peers = [{**p, "gap": pager_nests.handshake_gap(p)} for p in nest["peers"]]
    return {"root": str(root), "agents": list(agents.values()), "clusters": clusters, "chats": chats,
            "nest": {"name": nest["nest"], "enabled": nest["enabled"], "gateway": nest["gateway"],
                     "named": bool(config["nest"]["name"])},
            "peers": peers,
            "presets": presets,
            "settings": {"self_join": config["onboard"]["self_join"], "prune_auto": config["prune"]["auto"],
                         "closed_wake": config["closed_chats"]["wake"],
                         "daily_wake_budget": config["timing"]["daily_wake_budget"],
                         "full_access": pager_closed.full_access(root)}}


def chat_label(chat: dict) -> str:
    """One open chat in the picker: its title, its agent id (titles can repeat), and whether it has joined."""
    where = f"joined as {chat['slot']}" if chat["slot"] else "not joined"
    if chat.get("other_ide"):
        where = "another IDE"
    title = chat.get("title") or chat["name"] or "chat"
    return f"{_short(title, LABEL_NAME)}  ({chat['id']})  · {where}"


def signature(snap: dict) -> str:
    return json.dumps(snap, sort_keys=True, default=str)


# --- drawing ----------------------------------------------------------------------------------------------


def _short(text: str, limit: int = 8) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def draw_member(canvas: tk.Canvas, x: float, y: float, r: float, member: dict | None, owner: str,
                picked: bool = False) -> None:
    """One hex of a cluster ring: active green, idle muted, an empty seat as a faint outline."""
    if member is None:
        canvas.create_polygon(hexagon_points(x, y, r * 0.93), fill="", outline=COLORS["border"], dash=(3, 3))
        return
    active = member["active"]
    tags = ("pick", f"name:{member['name']}", f"owner:{owner}")
    fill = COLORS["primary"] if active else COLORS["secondary"]
    edge = COLORS["primary"] if active else COLORS["border"]
    if picked:
        fill, edge = (PICKED_ACTIVE, PICKED_ACTIVE) if active else (PICKED_IDLE, PICKED_ACTIVE)
    canvas.create_polygon(
        hexagon_points(x, y, r * 0.93),
        fill=fill,
        outline=COLORS["fg"] if member["gateway"] else edge,
        width=3 if member["gateway"] or picked else 1,
        tags=tags,
    )
    if member["kind"] == "cluster":  # a member cluster: a smaller ring inside the hex
        canvas.create_polygon(hexagon_points(x, y, r * 0.62), fill="", outline=COLORS["card"] if active
                              else COLORS["muted"], width=1, tags=tags)
    # R134: a seat in a cluster shows initials; the Agents row (no owner) is where a name is picked from
    text = initials(member.get("title") or member["name"]) if owner else _short(member["name"])
    canvas.create_text(x, y, text=text, font=FONT_SMALL_BOLD if active else FONT_SMALL,
                       fill=COLORS["card"] if active else COLORS["fg"], tags=tags)
    if member.get("unread"):
        canvas.create_oval(x + r * 0.45, y - r * 0.8, x + r * 0.45 + 9, y - r * 0.8 + 9,
                           fill=COLORS["warning"], outline=COLORS["card"], tags=tags)


def text_width(canvas: tk.Canvas, text: str, font) -> int:
    """How wide `text` draws on this screen: display scaling changes it, so it is measured, not guessed."""
    probe = canvas.create_text(0, 0, text=text, font=font)
    box = canvas.bbox(probe)
    canvas.delete(probe)
    return box[2] - box[0]


def state_words(agent: dict) -> str:
    if agent.get("wake_failed"):
        return "window closed, the last wake failed: reopen the chat"
    if agent.get("closed"):
        return "window closed, wakes when messaged"
    return "active" if agent["active"] else "not active"


def picked_note(snap: dict, pick: str, into: str) -> str:
    """R131: who is picked, in words: shade alone is not enough to read."""
    parts = []
    agent = next((a for a in snap.get("agents", []) if a["slot"] == pick), None)
    if agent:
        parts.append(f"{pick} ({state_words(agent)})")
    elif pick:
        parts.append(pick)
    if into:
        parts.append(f"cluster {into}")
    return "Selected: " + "  ·  ".join(parts) if parts else "Nothing selected. Click a hex to select it."


def member_note(snap: dict, name: str) -> str:
    """The full name behind a hex's initials, and whether that agent is active."""
    agent = next((a for a in snap.get("agents", []) if a["slot"] == name), None)
    if agent is None:
        return name
    title = agent.get("display") or name
    shown = name if title == name else f"{title} ({name})"
    return f"{shown}: {state_words(agent)}"


def cluster_label(cluster: dict) -> str:
    """The line under a cluster drawing: its name, whether it is sealed, and its mode."""
    silo = "  · silo" if cluster.get("silo") else ""
    return _short(cluster.get("name", ""), LABEL_NAME) + silo + f"  · {cluster.get('mode', 'all')}"


def draw_cluster(canvas: tk.Canvas, cx: float, cy: float, cluster: dict, r: float = HEX_R, pick: str = "",
                 into: str = "") -> None:
    """A cluster as the logo: member hexes around a centre that holds active/size, the name beneath."""
    members = cluster["members"]
    seats = max(6, len(members))
    extent = cluster_extent(len(members), r)
    if cluster["silo"]:  # sealed: a dark hexagon around the whole ring
        canvas.create_polygon(hexagon_points(cx, cy, extent + 6), fill="", outline=COLORS["fg"], width=2)
    for i, (x, y) in enumerate(ring_positions(seats, cx, cy, r)):
        member = members[i] if i < len(members) else None
        draw_member(canvas, x, y, r, member, cluster["name"], bool(member) and member["name"] == pick)
    chosen = cluster["name"] == into
    if chosen:  # R131: the picked cluster's centre
        canvas.create_polygon(hexagon_points(cx, cy, r * 0.93), fill=PICKED_IDLE, outline=PICKED_ACTIVE, width=2,
                              tags=("pick", f"cluster:{cluster['name']}"))
    canvas.create_text(cx, cy, text=f"{cluster['active']}/{cluster['size']}", font=FONT_BOLD,
                       fill=PICKED_ACTIVE if chosen else COLORS["primary"] if cluster["active"] else COLORS["muted"],
                       tags=("pick", f"cluster:{cluster['name']}"))
    label = cluster_label(cluster)
    canvas.create_text(cx, cy + cluster_box(cluster, r)[2] + 12, text=label, font=FONT_BOLD,
                       fill=PICKED_ACTIVE if chosen else COLORS["fg"],
                       tags=("pick", f"cluster:{cluster['name']}"))


def layout_clusters(clusters: list[dict], width: int, r: float = HEX_R,
                    label_width: Callable[[str], float] = lambda text: 0) -> tuple[list[tuple[float, float]], int]:
    """Flow the cluster drawings left to right, wrapping at `width`, each as wide as its ring or its name
    (`label_width` measures one). Returns their centres and the height."""
    spots: list[tuple[float, float]] = []
    x = y = 12.0
    row_h = 0.0
    for cluster in clusters:
        half, top, bottom = cluster_box(cluster, r)
        half = max(half, 48, label_width(cluster_label(cluster)) / 2 + 2)  # room for the name beneath
        box_w, box_h = 2 * half, bottom - top + 28
        if x > 12 and x + box_w > width:
            x, y, row_h = 12.0, y + row_h + 8, 0.0
        spots.append((x + half, y - top))
        x += box_w + 16
        row_h = max(row_h, box_h)
    return spots, int(y + row_h + 12)


def draw_agents(canvas: tk.Canvas, agents: list[dict], width: int, r: float = AGENT_R, pick: str = "") -> int:
    """Every agent on the pager as a row of hexes (wrapping), so one can be picked and added to a cluster."""
    # a name is often wider than a small hex: hexes stand as far apart as the widest name needs
    widest = max((text_width(canvas, _short(a["slot"]), FONT_SMALL_BOLD) for a in agents), default=0)
    step = max(math.sqrt(3) * r + 6, widest + 6)
    per_row = max(1, int((width - 24) // step))
    for i, agent in enumerate(agents):
        x = 12 + step / 2 + (i % per_row) * step
        y = 12 + r + (i // per_row) * (2 * r + 18)
        draw_member(canvas, x, y, r, {"name": agent["slot"], "kind": "slot", "active": agent["active"],
                                      "gateway": False, "unread": agent["unread"]}, "", agent["slot"] == pick)
    rows = (len(agents) + per_row - 1) // per_row
    return int(12 + rows * (2 * r + 18) + 4)


def draw_nests(canvas: tk.Canvas, snap: dict, width: int) -> int:
    """This Nest in the middle, each linked Nest around it as in the logo, joined by a solid green line when
    the handshake holds and a dashed grey line, with the reason, when it does not."""
    peers = snap["peers"]
    ring = (NEST_RING * 1.4 if len(peers) <= 2 else NEST_RING) if peers else 0
    # A narrow canvas shrinks the ring so every peer hex and its name stays inside it (never below two hexes).
    ring = min(ring, max(NEST_HEX_R * 2.2, width / 2 - NEST_HEX_R - 40)) if peers else 0
    cx = width / 2
    cy = (NEST_HEX_R + 16) if len(peers) <= 2 else ring + NEST_HEX_R + 16
    spots = even_positions(len(peers), cx, cy, ring) if peers else []
    for peer, (x, y) in zip(peers, spots):
        ok = peer["handshake"] and snap["nest"]["enabled"]
        canvas.create_line(cx, cy, x, y, fill=COLORS["primary"] if ok else COLORS["muted"],
                           width=3 if ok else 1, dash=() if ok else (4, 4))
    me_on = snap["nest"]["enabled"]
    canvas.create_polygon(hexagon_points(cx, cy, NEST_HEX_R), fill=COLORS["primary"] if me_on
                          else COLORS["secondary"], outline=COLORS["fg"], width=2)
    canvas.create_text(cx, cy, text="this", font=FONT_SMALL_BOLD, fill=COLORS["card"] if me_on else COLORS["fg"])
    name = canvas.create_text(cx, cy + NEST_HEX_R + 12, text=snap["nest"]["name"], font=FONT_BOLD,
                              fill=COLORS["fg"])
    for peer, (x, y) in zip(peers, spots):
        lit = peer["handshake"]
        tags = ("nestpick", f"peer:{peer['nest']}")  # a tap opens that Nest's chat in Messages (R114)
        canvas.create_polygon(hexagon_points(x, y, NEST_HEX_R * 0.85), fill=COLORS["primary"] if lit
                              else COLORS["secondary"], outline=COLORS["primary"] if lit else COLORS["border"],
                              width=2, tags=tags)
        canvas.create_text(x, y + NEST_HEX_R + 8, text=peer["nest"], font=FONT_BOLD, fill=COLORS["fg"], tags=tags)
        if not (lit and snap["nest"]["enabled"]):  # why, under its own name: on the lines they ran together
            canvas.create_text(x, y + NEST_HEX_R + 24, text=peer["gap"] or "switched off here", font=FONT_SMALL,
                               fill=COLORS["muted"], tags=tags)
    if not peers:
        # placed under the name as drawn: zoomed text is taller, and a fixed offset ran into it
        top = canvas.bbox(name)[3] + 4
        note = canvas.create_text(cx, top, anchor="n", text="No linked Nests. Link another repo in Settings.",
                                  font=FONT, fill=COLORS["muted"], width=max(120, width - 24), justify="center")
        return int(canvas.bbox(note)[3] + 8)
    lowest = max(max(y for _, y in spots), cy)
    return int(lowest + NEST_HEX_R + 40)


# --- the panel --------------------------------------------------------------------------------------------


class PagerPanel:
    """The pager cards for one launcher window. `root_of` gives the active project folder (or None)."""

    def __init__(self, root_of: Callable[[], Path | None],
                 open_messages: Callable[[str | None], object] | None = None) -> None:
        self.root_of = root_of
        self.all_roots: Callable[[], list[Path]] = list  # every linked project folder, set by the launcher
        self.open_messages = open_messages  # R111: the Messages window, at a cluster's chat when one is picked
        # the launcher's workspace list window: called with the button, opens or closes it
        self.toggle_workspaces: Callable[[tk.Misc | None], object] | None = None
        self._workspaces_button: tk.Misc | None = None
        self.pulse_runner = pager_pulse.Runner()  # R146: kept here, so a rebuilt tab does not lose a running ping
        self.snap: dict = {}
        self._sig = ""
        self._project: str | None = None  # the last project shown, remembered while none is linked
        self._width = 0
        self._busy = False
        self._pick_due = False
        self._again = ""  # "", "yes" or "force": another read was asked for while one was in flight
        self._result: dict | None = None
        self.controls_card: ttk.Frame | None = None
        self.settings_card: ttk.Frame | None = None
        self.canvas: tk.Canvas | None = None
        self.agents_canvas: tk.Canvas | None = None
        self.nest_canvas: tk.Canvas | None = None
        self.summary = tk.StringVar(value="")
        self.settings_note = tk.StringVar(value="")
        self.pick = tk.StringVar(value="")
        self.into = tk.StringVar(value="")
        self.new_name = tk.StringVar(value="")
        self.new_mode = tk.StringVar(value="all")
        self.new_silo = tk.BooleanVar(value=False)
        self.picked = tk.StringVar(value="")  # R131: the line naming what is picked
        self.preset_pick = tk.StringVar(value="")  # R139: preset cartridges
        self.preset_name = tk.StringVar(value="")
        self.preset_target = tk.StringVar(value="")
        self.preset_note = tk.StringVar(value="")
        self._preset_combo: ttk.Combobox | None = None
        self._target_combo: ttk.Combobox | None = None
        for var in (self.pick, self.into):  # a choice from a list or a click: both redraw the highlight
            var.trace_add("write", lambda *_: self._show_pick())  # once per panel, not once per rebuilt card
        self.chat_pick = tk.StringVar(value="")
        self.join_name = tk.StringVar(value="")
        self._chats: dict[str, dict] = {}  # picker label -> chat
        self._chat_combo: ttk.Combobox | None = None
        self.self_join = tk.StringVar(value="request")
        self.prune_auto = tk.StringVar(value="safe")
        self.nest_on = tk.BooleanVar(value=False)
        self.closed_wake = tk.BooleanVar(value=False)
        self.full_access = tk.BooleanVar(value=False)
        self.wake_unlimited = tk.BooleanVar(value=False)
        self.wake_limit = tk.StringVar(value="200")
        self.nest_name = tk.StringVar(value="")
        self.peer_name = tk.StringVar(value="")
        self.peer_folder = tk.StringVar(value="")
        self.peer_pick = tk.StringVar(value="")
        self._combos: list[ttk.Combobox] = []
        self._peer_combo: ttk.Combobox | None = None
        self._peers_label: tk.Label | None = None
        self._agent_buttons: list[ttk.Button] = []  # R136: greyed out until there is something to act on
        self._cluster_buttons: list[ttk.Button] = []
        self._member_buttons: list[ttk.Button] = []
        # R123: a block in Controls folds like a loop block. `add_block` and `remove_block` are set by whoever owns
        # the block: the first one has `+` and no `✕`, an added one has `✕`. (`on_add` and `on_remove` are the
        # cluster buttons.)
        self.title = "Pager — Clusters and Nests"
        self.title_tip = ""
        self.no_root_text = "No project linked. Open Projects and set an active folder."
        self.add_block: Callable[[], object] | None = None
        self.remove_block: Callable[[], object] | None = None
        self.collapsed = tk.BooleanVar(value=False)  # kept across a rebuilt tab, so a fold stays folded
        self._body: tk.Frame | None = None
        self._fold_button: tk.Misc | None = None

    # -- Controls ---------------------------------------------------------------------------------------

    def build_controls(self, parent: tk.Misc) -> ttk.Frame:
        panel = card(parent)
        self.controls_card = panel
        head = tk.Frame(panel, bg=COLORS["card"])
        head.pack(fill="x", padx=12, pady=(10, 2))
        self._fold_button = secondary_button(
            head, "▾", self.on_toggle,
            tooltip="Fold or unfold this pager. The title, Refresh, Messages… and the summary stay visible.")
        title = tk.Label(head, text=self.title, font=FONT_SECTION, bg=COLORS["card"], fg=COLORS["fg"], anchor="w")
        title.pack(side="left", padx=(0, 8))
        if self.title_tip:
            attach_hover_tooltip(title, self.title_tip)
        if self.add_block is not None:
            secondary_button(head, "+", self.add_block,
                             tooltip="Add the pager of another project folder. It starts folded.")
        if self.remove_block is not None:
            secondary_button(head, "✕", self.remove_block,
                             tooltip="Take this pager off the page. The project's own pager is not touched.")
        top_row = tk.Frame(panel, bg=COLORS["card"])
        top_row.pack(fill="x", padx=12, pady=(0, 6))
        secondary_button(top_row, "Refresh", lambda: self.refresh(force=True), tooltip="Read the pager again.")
        if self.toggle_workspaces is not None:
            self._workspaces_button = secondary_button(
                top_row, "Workspaces ▾", lambda: self._on_workspaces(),
                tooltip="Open or close the workspace list: flip the active workspace between your repos, open "
                        "its Messages, or reset the added pager blocks.")
        if self.open_messages is not None:
            primary_button(top_row, "Messages…", self.on_messages,
                           tooltip="Read and write the pager's traffic as text messages. Opens the picked "
                                   "cluster's group chat when one is picked.")
        summary = tk.Label(top_row, textvariable=self.summary, bg=COLORS["card"], fg=COLORS["muted"], font=FONT,
                           anchor="w", justify="left", wraplength=640)
        summary.pack(side="left", fill="x", expand=True)
        # wraps to the room it really has: a fixed wrap was cut off at the launcher's narrowest
        summary.bind("<Configure>", lambda e: summary.configure(wraplength=max(120, e.width - 8)))
        responsive.Flow(top_row, stretch=[summary])
        body = tk.Frame(panel, bg=COLORS["card"])  # everything below folds away (R123)
        self._body = body

        self._build_agents(body)
        self._build_clusters(body)
        self._section(body, "Nests", "Other projects' pagers. Solid green: linked both ways and switched on. "
                                     "Tap one to message it; link more in Settings.")
        self.nest_canvas = self._canvas(body, 120)
        self.nest_canvas.tag_bind("nestpick", "<ButtonRelease-1>",
                                  lambda e: None if touch_dragging() else self._on_nest_pick())
        self._build_presets(body)
        self.org = OrgSection(self, body)
        self.pulse = PulseSection(self, body)  # R146
        self._apply_collapse()
        self.refresh(force=True)
        _later(panel, REFRESH_MS, lambda: self._tick(panel))
        return panel

    def _section(self, parent: tk.Misc, title: str, hint: str) -> None:
        """A dividing line, the part's name, and one line saying what it holds (R136)."""
        tk.Frame(parent, height=1, bg=COLORS["border"]).pack(fill="x", padx=12, pady=(12, 8))
        tk.Label(parent, text=title, font=FONT_SECTION, bg=COLORS["card"], fg=COLORS["fg"],
                 anchor="w").pack(fill="x", padx=12)
        note = tk.Label(parent, text=hint, font=FONT, bg=COLORS["card"], fg=COLORS["muted"], anchor="w",
                        justify="left", wraplength=640)
        note.pack(fill="x", padx=12, pady=(0, 4))
        responsive.wrap_to_width(note)

    def _subhead(self, parent: tk.Misc, title: str) -> None:
        tk.Label(parent, text=title, font=FONT_BOLD, bg=COLORS["card"], fg=COLORS["fg"],
                 anchor="w").pack(fill="x", padx=12, pady=(6, 2))

    def _field_row(self, parent: tk.Misc, label: str) -> tuple[tk.Frame, tk.Label]:
        """A row that starts with its name, all names in one column."""
        row = tk.Frame(parent, bg=COLORS["card"])
        row.pack(fill="x", padx=12, pady=2)
        name = tk.Label(row, text=label, width=14, anchor="w", bg=COLORS["card"], fg=COLORS["fg"], font=FONT)
        name.pack(side="left")
        return row, name

    def _build_agents(self, body: tk.Misc) -> None:
        self._section(body, "Agents", "Who can be paged. Green means a message will reach it. "
                                      "Click a hex to select it.")
        self.agents_canvas = self._canvas(body, 60)
        tk.Label(body, textvariable=self.picked, bg=COLORS["card"], fg=PICKED_ACTIVE, font=FONT_BOLD,
                 anchor="w", justify="left", wraplength=640).pack(fill="x", padx=12, pady=(0, 2))
        selected, _ = self._field_row(body, "Selected agent")
        self._agent_buttons = [
            secondary_button(selected, "Disconnect chat", self.on_free_slot,
                             tooltip="Disconnect the selected agent's chat. Its name and mail stay, "
                                     "ready for another chat. Greyed out when no chat holds it."),
            secondary_button(selected, "Remove agent", self.on_remove_slot,
                             tooltip="Delete the selected agent from the pager and from every cluster. "
                                     "Select an agent first."),
        ]
        responsive.Flow(selected)

        self._subhead(body, "Add an agent")
        chat_row, _ = self._field_row(body, "Open chat")
        self._chat_combo = ttk.Combobox(chat_row, textvariable=self.chat_pick, state="readonly", width=46)
        self._chat_combo.pack(side="left", fill="x", expand=True)
        attach_hover_tooltip(self._chat_combo, "Chats running in this project right now, and agents added from other IDEs.")
        responsive.Flow(chat_row, stretch=[self._chat_combo])
        join_row, name_label = self._field_row(body, "Name")
        name_box = tk.Entry(join_row, textvariable=self.join_name, width=16, font=FONT, **ENTRY_LOOK)
        name_box.pack(side="left", padx=(0, 6))
        attach_hover_tooltip(name_box, "Optional, e.g. builder. Blank uses the chat's agent id.")
        primary_button(join_row, "Join pager", self.on_join,
                       tooltip="Sign the picked chat up to the pager, the same as asking it to join.")
        secondary_button(join_row, "Leave pager", self.on_leave,
                         tooltip="Take the picked open chat off the pager. Its mail stays.")
        secondary_button(join_row, "Add other IDE agent", self.on_add_other_ide,
                         tooltip="For Cursor, VS Code or any IDE besides Claude Code: type a name, press this, "
                                 "and paste the copied instructions into that agent's chat.")
        responsive.Flow(join_row, together=[(name_label, name_box)])

    def _build_presets(self, body: tk.Misc) -> None:
        self._section(body, "Preset cartridges", "A Markdown file that tells agents how to work together. Load one "
                                                 "into this project, send it, or eject it to use in another.")
        row, label = self._field_row(body, "Cartridge")
        self._preset_combo = ttk.Combobox(row, textvariable=self.preset_pick, state="readonly", width=24)
        self._preset_combo.pack(side="left", padx=(0, 8))
        self._preset_combo.bind("<<ComboboxSelected>>", lambda _e: self.on_preset_picked())
        secondary_button(row, "Eject preset cartridge", self.on_eject_preset,
                         tooltip="Save the picked cartridge as a file, then take it out of this project.")
        responsive.Flow(row, together=[(label, self._preset_combo)])
        load_row, name_label = self._field_row(body, "New name")
        name_box = tk.Entry(load_row, textvariable=self.preset_name, width=16, font=FONT, **ENTRY_LOOK)
        name_box.pack(side="left", padx=(0, 6))
        attach_hover_tooltip(name_box, "Optional. Blank uses the file's name.")
        primary_button(load_row, "Load preset cartridge…", self.on_load_preset,
                       tooltip="Add a Markdown file to this project's cartridges.")
        responsive.Flow(load_row, together=[(name_label, name_box)])
        send_row, send_label = self._field_row(body, "Send to")
        self._target_combo = ttk.Combobox(send_row, textvariable=self.preset_target, state="readonly", width=24)
        self._target_combo.pack(side="left", padx=(0, 8))
        primary_button(send_row, "Send preset", self.on_send_preset,
                       tooltip="Page the picked cartridge to this agent or cluster, as you.")
        responsive.Flow(send_row, together=[(send_label, self._target_combo)])
        note = tk.Label(body, textvariable=self.preset_note, font=FONT, bg=COLORS["card"], fg=COLORS["muted"],
                        anchor="w", justify="left", wraplength=640)
        note.pack(fill="x", padx=12, pady=(0, 8))
        responsive.wrap_to_width(note)

    def _build_clusters(self, body: tk.Misc) -> None:
        self._section(body, "Clusters", "Groups of agents that can be paged together.")
        self.canvas = self._canvas(body, 180)

        self._subhead(body, "Edit a cluster")
        cluster_row, cluster_label_ = self._field_row(body, "Cluster")
        into = ttk.Combobox(cluster_row, textvariable=self.into, state="readonly", width=16)
        into.pack(side="left", padx=(0, 8))
        attach_hover_tooltip(into, "The cluster to change. Choose it here, or click its drawing above.")
        self._cluster_buttons = [
            secondary_button(cluster_row, "Delete cluster", self.on_delete,
                             tooltip="Remove the cluster. Its agents and their mail stay. Choose a cluster first."),
        ]
        responsive.Flow(cluster_row, together=[(cluster_label_, into)])
        member_row, member_label = self._field_row(body, "Agent")
        pick = ttk.Combobox(member_row, textvariable=self.pick, width=16)
        pick.pack(side="left", padx=(0, 8))
        attach_hover_tooltip(pick, "The agent to change (or a cluster, to nest it). Click a hex to select it.")
        self._member_buttons = [
            secondary_button(member_row, "Add to cluster", self.on_add,
                             tooltip="Put this agent into the cluster above. Needs a cluster and an agent."),
            secondary_button(member_row, "Remove from cluster", self.on_remove,
                             tooltip="Take it out of the cluster above. It stays on the pager."),
            secondary_button(member_row, "Make gateway", self.on_gateway,
                             tooltip="Make this agent the cluster's gateway: it takes every page from outside."),
        ]
        responsive.Flow(member_row, together=[(member_label, pick)])
        self._combos = [pick, into]

        self._subhead(body, "New cluster")
        new_row, new_label = self._field_row(body, "Name")
        new_box = tk.Entry(new_row, textvariable=self.new_name, width=16, font=FONT, **ENTRY_LOOK)
        new_box.pack(side="left", padx=(0, 8))
        delivery = tk.Label(new_row, text="Delivery", bg=COLORS["card"], fg=COLORS["muted"], font=FONT)
        delivery.pack(side="left", padx=(0, 4))
        mode = ttk.Combobox(new_row, textvariable=self.new_mode, values=["all", "any"], state="readonly", width=5)
        mode.pack(side="left", padx=(0, 8))
        attach_hover_tooltip(mode, "all: every member gets a copy. any: one ready member takes it.")
        silo = tk.Checkbutton(new_row, text="Silo", variable=self.new_silo, bg=COLORS["card"], fg=COLORS["fg"],
                              activebackground=COLORS["card"], font=FONT)
        silo.pack(side="left", padx=(0, 8))
        attach_hover_tooltip(silo, "A silo is sealed: members page each other freely; outside, only whole clusters.")
        primary_button(new_row, "Create cluster", self.on_create,
                       tooltip="Add an empty cluster. Then add agents to it under Edit a cluster.")
        responsive.Flow(new_row, together=[(new_label, new_box), (delivery, mode)])

    def _enable_actions(self) -> None:
        """R136: a button with nothing to act on is greyed out."""
        pick, into = self.pick.get().strip(), self.into.get().strip()
        row = next((a for a in self.snap.get("agents", []) if a["slot"] == pick), None)
        agent = row is not None
        clusters = {c["name"] for c in self.snap.get("clusters", [])}
        cluster, member = into in clusters, pick in clusters or agent  # a half-typed name is neither
        disconnect, remove = self._agent_buttons[:1], self._agent_buttons[1:]
        for buttons, on in ((disconnect, agent and row["bound"]), (remove, agent),  # no chat: nothing to disconnect
                            (self._cluster_buttons, cluster), (self._member_buttons, cluster and member)):
            for button in buttons:
                if button.winfo_exists():
                    button.state(["!disabled"] if on else ["disabled"])
                    button.configure(cursor="hand2" if on else "")  # no hand over what cannot be pressed

    def on_toggle(self) -> None:
        """Fold or unfold the block (R123). Unfolding reads again, so the drawing fits the width it now has."""
        self.collapsed.set(not self.collapsed.get())
        self._apply_collapse()
        if not self.collapsed.get():
            self.refresh(force=True)

    def _apply_collapse(self) -> None:
        body, folded = self._body, bool(self.collapsed.get())
        if self._fold_button is not None:
            try:
                self._fold_button.configure(text="▸" if folded else "▾")
            except tk.TclError:
                pass
        try:
            if body is None or not body.winfo_exists():
                return
            if folded:
                body.pack_forget()
            else:
                body.pack(fill="x")
        except tk.TclError:
            return

    def _canvas(self, parent: tk.Misc, height: int) -> tk.Canvas:
        canvas = tk.Canvas(parent, height=height, bg=COLORS["card"], highlightthickness=0, bd=0)
        canvas.pack(fill="x", padx=12, pady=(2, 6))
        # A pick happens on release, and not after a finger drag that scrolled the page (touch, R112).
        canvas.tag_bind("pick", "<ButtonRelease-1>", lambda e, c=canvas: None if touch_dragging() else self._on_pick(c))
        canvas.tag_bind("pick", "<Enter>", lambda e, c=canvas: self._on_hover(c, True))
        canvas.tag_bind("pick", "<Leave>", lambda e, c=canvas: self._on_hover(c, False))
        canvas.bind("<Configure>", lambda e: self._on_resize(e.width))
        return canvas

    def _on_hover(self, canvas: tk.Canvas, over: bool) -> None:
        """A hand over anything pickable; over a member, its full name in the line below (R134: the hex has
        only initials)."""
        canvas.configure(cursor="hand2" if over else "")
        name = next((t[5:] for t in canvas.gettags("current") if t.startswith("name:")), "") if over else ""
        if name:
            self.picked.set(member_note(self.snap or {}, name))
        else:
            self.picked.set(picked_note(self.snap or {}, self.pick.get().strip(), self.into.get().strip()))

    def _on_pick(self, canvas: tk.Canvas) -> None:
        for tag in canvas.gettags("current"):
            if tag.startswith("name:"):
                self.pick.set(tag[5:])
            elif tag.startswith("owner:") and tag[6:]:
                self.into.set(tag[6:])
            elif tag.startswith("cluster:"):
                self.into.set(tag[8:])

    def _show_pick(self) -> None:
        """R131: redraw after the current event, so one click that sets both choices draws once."""
        host = self.agents_canvas
        if host is None or self._pick_due or not host.winfo_exists():
            return
        self._pick_due = True
        host._root().after_idle(self._redraw_pick)  # on the root: see _later

    def _redraw_pick(self) -> None:
        self._pick_due = False
        self.draw()

    def _on_nest_pick(self) -> None:
        """A linked Nest's hex was tapped: open its chat in Messages (R114), and pick it for Unlink in Settings."""
        peer = next((t[5:] for t in self.nest_canvas.gettags("current") if t.startswith("peer:")), None)
        if not peer:
            return
        self.peer_pick.set(peer)
        if self.open_messages is not None:
            self.open_messages(f"nest:{peer}")

    def _on_workspaces(self) -> None:
        if self.toggle_workspaces is not None:
            self.toggle_workspaces(self._workspaces_button)

    def on_messages(self) -> None:
        cluster = self.into.get().strip()
        known = {c["name"] for c in self.snap.get("clusters", [])}
        if self.open_messages is not None:
            self.open_messages(f"cluster:{cluster}" if cluster in known else None)

    def _on_resize(self, width: int) -> None:
        if abs(width - self._width) > 4:
            self._width = width
            self.draw()

    def _tick(self, card_: ttk.Frame, kind: str = "controls") -> None:
        """One timer per card (Controls, Settings): a rebuilt tab starts its own, and the old one stops here. The
        Settings card reads only while Controls is not showing, so the two never read twice."""
        current = self.controls_card if kind == "controls" else self.settings_card
        if card_ is not current or not card_.winfo_exists():
            return
        # booked first: one refresh that fails unexpectedly must not stop the card updating for good
        _later(card_, REFRESH_MS, lambda: self._tick(card_, kind))
        if card_.winfo_ismapped():
            controls_showing = (self.controls_card is not None and self.controls_card.winfo_exists()
                                and self.controls_card.winfo_ismapped())
            if kind == "controls" or not controls_showing:
                self.refresh()

    # -- reading ----------------------------------------------------------------------------------------

    def refresh(self, force: bool = False) -> None:
        """Read the pager off the Tk thread; redraw only when something changed (or when forced)."""
        root = self.root_of()
        if root is None:
            self._apply({"error": self.no_root_text}, force)
            return
        if self._busy:
            # A read is in flight, begun before whatever asked for this one (an Add, a Save): read again
            # once it lands, so the card never settles on the state from before the change.
            self._again = self._again or "yes"
            if force:
                self._again = "force"
            return
        self._busy = True
        self._again = ""
        self._result = None

        def work() -> None:
            try:
                self._result = snapshot(root)
            except Exception as exc:  # noqa: BLE001 — shown in the card, never raised into Tk
                self._result = {"error": str(exc)}

        threading.Thread(target=work, daemon=True).start()
        self._poll(force)

    def _poll(self, force: bool) -> None:
        host = next((w for w in (self.controls_card, self.settings_card)
                     if w is not None and w.winfo_exists()), None)
        if self._result is None:
            if host is not None and host.winfo_exists():
                _later(host, POLL_MS, lambda: self._poll(force))
            else:
                self._busy = False
            return
        snap, self._result, self._busy = self._result, None, False
        again, self._again = self._again, ""
        if again:
            self.refresh(force=force or again == "force")  # the newer read replaces this one
            return
        self._apply(snap, force)

    def _apply(self, snap: dict, force: bool = False) -> None:
        sig = signature(snap)
        if sig == self._sig and not force:
            return
        # the saved settings, or whose they are: only then do the fields reload, so a forced refresh (any
        # button, "Link both ways" included) does not wipe what was typed and not yet saved
        settings_changed = any(snap.get(k) != self.snap.get(k) for k in ("root", "settings", "nest"))
        if snap.get("root"):
            if self._project and snap["root"] != self._project:
                if hasattr(self, "org"):
                    self.org.reset()
                if hasattr(self, "pulse"):
                    self.pulse.reset()
                for var in (self.pick, self.into, self.peer_pick, self.peer_name, self.peer_folder, self.new_name,
                            self.chat_pick, self.join_name, self.preset_pick, self.preset_name,
                            self.preset_target):
                    var.set("")  # another project: nothing chosen in the last one carries over
            self._project = snap["root"]
        self._sig, self.snap = sig, snap
        if "error" in snap:
            self.summary.set(snap["error"])
            self.settings_note.set(snap["error"])
        else:
            active = sum(1 for a in snap["agents"] if a["active"])
            shakes = sum(1 for p in snap["peers"] if p["handshake"])
            self.summary.set(f"{len(snap['agents'])} agents, {active} active · {len(snap['clusters'])} clusters · "
                             f"Nest {snap['nest']['name']}: communication {'on' if snap['nest']['enabled'] else 'off'}"
                             f", {shakes}/{len(snap['peers'])} handshakes")
            names = [a["slot"] for a in snap["agents"]] + [c["name"] for c in snap["clusters"]]
            if self._combos and self._combos[0].winfo_exists():  # gone while the tabs are being rebuilt
                self._combos[0].configure(values=names)
                self._combos[1].configure(values=[c["name"] for c in snap["clusters"]])
            self._load_settings(snap, fields=settings_changed)
            self._load_presets(snap)
            if hasattr(self, "pulse"):
                self.pulse.load(snap)
        self._load_chats(snap.get("chats", []))
        self.draw()

    def _load_presets(self, snap: dict) -> None:
        """Fill the cartridge and target pickers, keeping what is picked while it still exists."""
        presets = snap["presets"]
        if self.preset_pick.get() not in presets["names"]:
            self.preset_pick.set(presets["selected"])
        targets = [c["name"] for c in snap["clusters"]] + [a["slot"] for a in snap["agents"]
                                                           if a["slot"] not in ("operator", "archive")]
        if self.preset_target.get() not in targets:
            gateway = snap["nest"]["gateway"]  # the orchestrator, when the Nest names one
            self.preset_target.set(gateway if gateway in targets else (targets[0] if targets else ""))
        for combo, values in ((self._preset_combo, presets["names"]), (self._target_combo, targets)):
            if combo is not None and combo.winfo_exists():
                combo.configure(values=values)
        held = "  ·  ".join(f"{slot}: {name}" for slot, name in presets["loaded"].items())
        self.preset_note.set(f"In use — {held}" if held else "No agent has been sent a cartridge yet.")

    def _load_chats(self, chats: list[dict]) -> None:
        """Fill the open-chat picker, keeping the same chat picked when its label changes (it just joined)."""
        picked = self._chats.get(self.chat_pick.get(), {}).get("session")
        self._chats = {chat_label(c): c for c in chats}
        self.chat_pick.set(next((label for label, c in self._chats.items() if c["session"] == picked), ""))
        if self._chat_combo is not None and self._chat_combo.winfo_exists():
            self._chat_combo.configure(values=list(self._chats))

    # -- drawing ----------------------------------------------------------------------------------------

    def draw(self) -> None:
        snap = self.snap
        self._enable_actions()
        for canvas in (self.agents_canvas, self.canvas, self.nest_canvas):
            if canvas is not None and canvas.winfo_exists():
                canvas.delete("all")
                canvas.configure(cursor="")  # a deleted item sends no <Leave>; one under the pointer sends <Enter>
        if not snap or "error" in snap or self.canvas is None or not self.canvas.winfo_exists():
            self.picked.set("")  # no hexes drawn: nothing is selected
            if "error" in snap:  # no pager to draw: close the gaps the drawings would leave between sections
                for canvas in (self.agents_canvas, self.canvas, self.nest_canvas):
                    if canvas is not None and canvas.winfo_exists():
                        canvas.configure(height=1)
            return
        width = max(self._width, self.canvas.winfo_width(), 360)
        pick, into = self.pick.get().strip(), self.into.get().strip()
        has_hexes = snap["agents"] or snap["clusters"]  # nothing to click: no "click a hex"
        self.picked.set(picked_note(snap, pick, into) if has_hexes else "")
        if snap["agents"]:
            self.agents_canvas.configure(height=draw_agents(self.agents_canvas, snap["agents"], width, agent_r(), pick))
        else:
            self.agents_canvas.create_text(12, 20, anchor="w", font=FONT, fill=COLORS["muted"],
                                           text="No agents yet. Add one below.")
            self.agents_canvas.configure(height=40)
        if snap["clusters"]:
            spots, height = layout_clusters(snap["clusters"], width, hex_r(),
                                            lambda text: text_width(self.canvas, text, FONT_BOLD))
            for cluster, (x, y) in zip(snap["clusters"], spots):
                draw_cluster(self.canvas, x, y, cluster, hex_r(), pick, into)
            self.canvas.configure(height=height)
        else:
            self.canvas.create_text(12, 20, anchor="w", font=FONT, fill=COLORS["muted"],
                                    text="No clusters yet. Create one under New cluster below.")
            self.canvas.configure(height=40)
        self.nest_canvas.configure(height=draw_nests(self.nest_canvas, snap, width))

    # -- Controls actions -------------------------------------------------------------------------------

    def _run(self, action: Callable[[Path], object]) -> bool:
        """Run one pager change for the active project; a refusal is shown, never raised. True when done."""
        from hive_planner import pager

        root = self.root_of()
        if root is None:
            messagebox.showwarning("Pager", "Link a project first (Projects tab).")
            return False
        if self._stale(root):
            return False
        try:
            action(root)
        except (pager.PagerError, OSError) as exc:
            messagebox.showwarning("Pager", str(exc))
            return False
        self.refresh(force=True)
        return True

    def _stale(self, root: Path) -> bool:
        """True (and says so) while the cards still show another project: what is selected and typed there must
        not act on this one, where the same cluster or agent names may exist."""
        if self.snap.get("root") == str(root):
            return False
        messagebox.showwarning("Pager", "The active project changed and is still loading. Nothing was done; "
                                        "try again in a moment.")
        self.refresh(force=True)
        return True

    def _picked_chat(self) -> dict | None:
        chat = self._chats.get(self.chat_pick.get())
        if chat is None:
            messagebox.showwarning("Pager", "Pick an open chat first. If the list is empty, open a Claude Code chat "
                                            "in this project and press Refresh.\n\nFor an agent in another IDE, "
                                            "type a name and press Add other IDE agent.")
        return chat

    def on_join(self) -> None:
        from hive_planner import pager, pager_onboard

        chat = self._picked_chat()
        if chat is None:
            return
        name = self.join_name.get().strip() or None
        done: dict = {}

        def sign_up(root: Path) -> None:
            config = pager.load_config(root)  # read now: the list on screen may be a few seconds old
            mine = pager_onboard.bound_slot_for(config, chat["session"])
            if mine:
                raise pager.PagerError(f"That chat is already on the pager as {mine!r}. To rename it, press "
                                       "Leave pager first.")
            holder = config["slots"].get(name or "", {}).get("session")
            if holder and holder != chat["session"]:  # in window words: there is no --force to pass here
                raise pager.PagerError(f"The name {name!r} belongs to another chat. Pick a different name.")
            done.update(pager_onboard.join(root, name, chat["session"], by_operator=True,
                                           operator_confirm=True), root=root)  # the user pressed it (R115)

        if not self._run(sign_up):
            return
        self.join_name.set("")
        self.pick.set(done["slot"])  # ready to Add to a cluster
        joined = f"Joined as {done['slot']!r}."
        if pager_onboard.hooks_installed(done["root"]):
            messagebox.showinfo("Pager", f"{joined} Send that chat any message once; after it replies, pages can "
                                         "wake it.")
        elif messagebox.askyesno("Pager", f"{joined}\n\nPages cannot wake it yet: this project has no pager hooks. "
                                          "Install them now? (adds them to .claude/settings.local.json)"):
            if self.root_of() != done["root"]:  # the project switched while the question was open
                messagebox.showwarning("Pager", "The active project changed, so no hooks were installed.")
            elif self._run(pager_onboard.install_hooks):
                messagebox.showinfo("Pager", "Hooks installed. Restart that chat and approve them in /hooks.")

    def on_add_other_ide(self) -> None:
        """R120: put an agent from another IDE on the pager, and copy what it needs to know."""
        from hive_planner import pager, pager_onboard

        name = self.join_name.get().strip()
        if not name:
            messagebox.showwarning("Pager", "Type a name for the agent first, for example cursor-builder.")
            return
        done: dict = {}

        def sign_up(root: Path) -> None:
            session = pager_onboard.other_ide_session(name)
            holder = pager.load_config(root)["slots"].get(name, {}).get("session")
            if holder and holder != session:
                raise pager.PagerError(f"The name {name!r} belongs to another chat. Pick a different name.")
            pager_onboard.join(root, name, session, by_operator=True,
                               operator_confirm=True)  # the user pressed it (R115)
            done["brief"] = pager_onboard.other_ide_brief(root, name)

        if not self._run(sign_up):
            return
        self.join_name.set("")
        self.pick.set(name)
        self.controls_card.clipboard_clear()
        self.controls_card.clipboard_append(done["brief"])
        messagebox.showinfo("Pager", f"Added {name!r}.\n\nIts instructions are copied. Paste them into that "
                                     "agent's chat.\n\nPages cannot wake it: it reads them when it checks.")

    def on_leave(self) -> None:
        from hive_planner import pager, pager_onboard

        chat = self._picked_chat()
        if chat is None:
            return
        shown = self.snap.get("root")
        who = chat.get("slot") or chat.get("title") or chat.get("name") or "this chat"
        if not messagebox.askyesno("Pager", f"Take {who!r} off the pager? It stops getting messages."):
            return
        if self.snap.get("root") != shown:
            messagebox.showwarning("Pager", "The active project changed, so nothing was done.")
            return

        def sign_off(root: Path) -> None:
            if not pager_onboard.leave(root, chat["session"], operator_confirm=True):
                raise pager.PagerError("That chat is not on the pager.")

        self._run(sign_off)

    def _slot_change(self, question: str, change: Callable[[Path, str], object]) -> None:
        """R126: ask, then free or remove the picked agent's slot."""
        slot = self.pick.get().strip()
        if slot not in {a["slot"] for a in self.snap.get("agents", [])}:
            messagebox.showwarning("Pager", "Pick an agent (or click its hex) first.")
            return
        shown = self.snap.get("root")
        if not messagebox.askyesno("Pager", question.format(slot=slot)):
            return
        if self.snap.get("root") != shown:
            messagebox.showwarning("Pager", "The active project changed, so nothing was done.")
            return
        if self._run(lambda root: change(root, slot)):
            self.pick.set("")

    def on_free_slot(self) -> None:
        from hive_planner import pager_onboard

        self._slot_change("Disconnect the chat of {slot!r}? The name and its mail stay.",
                          lambda root, slot: pager_onboard.free_slot(root, slot, operator_confirm=True))

    def on_remove_slot(self) -> None:
        from hive_planner import pager_onboard

        self._slot_change("Remove {slot!r} from the pager? It leaves every cluster and its unhandled messages are "
                          "cancelled.",
                          lambda root, slot: pager_onboard.remove_slot(root, slot, operator_confirm=True, force=True))

    def on_create(self) -> None:
        from hive_planner import pager_clusters

        name = self.new_name.get().strip()
        if not name:
            messagebox.showwarning("Pager", "Type a name for the new cluster first.")
            return
        if self._run(lambda root: pager_clusters.create(root, name, mode=self.new_mode.get(),
                                                        silo=bool(self.new_silo.get()),
                                                        operator_confirm=True)):  # the user pressed it (R115)
            self.into.set(name)
            self.new_name.set("")

    def _member_and_cluster(self) -> tuple[str, str] | None:
        member, cluster = self.pick.get().strip(), self.into.get().strip()
        if not member or not cluster:
            messagebox.showwarning("Pager", "Pick an agent (or click its hex) and a cluster first.")
            return None
        return member, cluster

    def on_add(self) -> None:
        from hive_planner import pager_clusters

        pair = self._member_and_cluster()
        if pair:
            self._run(lambda root: pager_clusters.add(root, pair[1], [pair[0]], operator_confirm=True))

    def on_remove(self) -> None:
        from hive_planner import pager, pager_clusters

        pair = self._member_and_cluster()
        if not pair:
            return
        member, cluster = pair

        def take_out(root: Path) -> None:
            config = pager.load_config(root)
            body = config["clusters"].get(cluster)
            name = config["_names"].get(member, member)
            # removing what is not there would succeed and change nothing: say so instead
            if body is not None and name not in body["members"] + body["children"]:
                raise pager.PagerError(f"{member!r} is not in cluster {cluster!r}, so nothing was removed.")
            pager_clusters.remove(root, cluster, [member], operator_confirm=True)

        self._run(take_out)

    def on_gateway(self) -> None:
        from hive_planner import pager_clusters

        pair = self._member_and_cluster()
        if pair:
            self._run(lambda root: pager_clusters.configure(root, pair[1], gateway=pair[0]))

    def on_delete(self) -> None:
        from hive_planner import pager_clusters

        cluster = self.into.get().strip()
        if not cluster:
            messagebox.showwarning("Pager", "Pick the cluster to delete.")
            return
        shown = self.snap.get("root")
        if not messagebox.askyesno("Pager", f"Delete cluster {cluster!r}? Its agents and their mail stay."):
            return
        if self.snap.get("root") != shown:  # the project switched while the question was open
            messagebox.showwarning("Pager", "The active project changed, so nothing was deleted.")
            return
        if self._run(lambda root: pager_clusters.delete(root, cluster, operator_confirm=True)):
            self.into.set("")  # the deleted cluster must not stay picked for the next Add

    # -- Preset cartridges (R139) -----------------------------------------------------------------------

    def on_preset_picked(self) -> None:
        from hive_planner import pager_presets

        name = self.preset_pick.get()
        if name:
            self._run(lambda root: pager_presets.select(root, name))

    def on_load_preset(self) -> None:
        from hive_planner import pager_presets

        root = self.root_of()
        if root is None:
            messagebox.showwarning("Pager", "Link a project first (Projects tab).")
            return
        if self._stale(root):
            return
        shown = self.snap.get("root")
        source = filedialog.askopenfilename(title="Load preset cartridge",
                                            filetypes=[("Markdown", "*.md *.markdown *.txt")])
        if not source:
            return
        name = pager_presets.slug(self.preset_name.get().strip() or Path(source).stem)  # "My Flow" -> my-flow
        replace = False
        if name in pager_presets.names(root):
            if not messagebox.askyesno("Pager", f"This project already has a cartridge {name!r}. Replace it?\n\n"
                                                "To keep both, press No and type another name."):
                return
            replace = True
        if self.snap.get("root") != shown:  # the project switched while a question was open
            messagebox.showwarning("Pager", "The active project changed, so nothing was loaded.")
            return

        def load(root_: Path) -> None:
            pager_presets.add(root_, source, name, replace=replace)
            pager_presets.select(root_, name)

        self.preset_pick.set("")
        if self._run(load):
            self.preset_name.set("")
        elif not self.preset_pick.get():
            self.preset_pick.set(pager_presets.selected(root))

    def _picked_preset(self) -> str:
        name = self.preset_pick.get().strip()
        if not name:
            messagebox.showwarning("Pager", "Load a preset cartridge first, or pick one.")
        return name

    def on_eject_preset(self) -> None:
        from hive_planner import pager_presets

        name = self._picked_preset()
        if not name:
            return
        shown = self.snap.get("root")
        target = filedialog.asksaveasfilename(title=f"Eject {name}: save the cartridge", initialfile=f"{name}.md",
                                              defaultextension=".md", filetypes=[("Markdown", "*.md")])
        if not target:
            return  # nothing saved, so nothing is taken out
        if self.snap.get("root") != shown:
            messagebox.showwarning("Pager", "The active project changed, so nothing was ejected.")
            return
        # the save dialog has already asked before writing over a file
        if self._run(lambda root: pager_presets.eject(root, name, target, replace=True)):
            self.preset_pick.set("")
            if pager_presets.comes_with_hive(name):
                messagebox.showinfo("Pager", f"A copy is saved. {name!r} comes with Hive, so it stays in the list.")

    def on_send_preset(self) -> None:
        from hive_planner import pager_presets

        name = self._picked_preset()
        target = self.preset_target.get().strip()
        if not name:
            return
        if not target:
            messagebox.showwarning("Pager", "Add an agent or a cluster to send it to.")
            return
        done: dict = {}
        if self._run(lambda root: done.update(pager_presets.send(root, name, target))):
            missed = "".join(f"\nNot sent to {s['slot']}: {s['error']}" for s in done["skipped"])
            messagebox.showinfo("Pager", f"Sent {name!r} to {', '.join(done['sent_to'])}.{missed}")

    # -- Settings ---------------------------------------------------------------------------------------

    def build_settings(self, parent: tk.Misc) -> tk.Frame:
        """The Settings page for the pager: this project's options, then its links to other repos."""
        from hive_planner import pager

        panel = settings_ui.section(parent, "This project")
        settings_ui.text(panel, textvariable=self.settings_note).pack(fill="x", pady=(0, 6))
        form = settings_ui.Form(panel)
        self._combo_row(form, "Self-join", self.self_join, list(pager.SELF_JOIN_MODES),
                        "request: a chat joins only when asked.  auto: every new chat joins.  off: never.")
        self._combo_row(form, "Auto prune", self.prune_auto, list(pager.PRUNE_MODES),
                        "safe: trim old mail and files.  full: also drop idle agents.  off: never.")
        _name, controls = form.field("Closed chats")
        settings_ui.option(controls, tk.Checkbutton, "Wake them to answer messages", variable=self.closed_wake)
        form.help("A message to a chat whose window is closed runs it in the background. It uses tokens with "
                  "nobody watching, under this project's Claude Code permissions.")
        _name, controls = form.field("Daily wake limit")
        tk.Entry(controls, textvariable=self.wake_limit, width=8, font=FONT, **ENTRY_LOOK).pack(side="left",
                                                                                              padx=(0, 8))
        settings_ui.option(controls, tk.Checkbutton, "Unlimited", variable=self.wake_unlimited)
        form.help("How many times a day (UTC) pages may wake agents in this project. Past it, pages wait until "
                  "the next day. Tick Unlimited for no limit. 'Save for all projects' sets it everywhere.")
        _name, controls = form.field("Their rights")
        settings_ui.option(controls, tk.Checkbutton, "Full control: edit files and run commands",
                           variable=self.full_access)
        form.help("Only for chats woken while closed. Off: they keep this project's permissions. On: they never ask. "
                  "Kept on this computer for this project, not in the repo.")
        _name, controls = form.field("Other repos")
        settings_ui.option(controls, tk.Checkbutton, "Nest communication with other repos", variable=self.nest_on)
        form.help("Linked repos whose Nest is also on can page this repo's clusters.")
        _name, controls = form.field("Nest name")
        tk.Entry(controls, textvariable=self.nest_name, width=24, font=FONT, **ENTRY_LOOK).pack(side="left")
        form.help("How other repos address this one. Blank uses the folder name. "
                  "Renaming breaks links until the other repos link again.")
        buttons = settings_ui.actions(panel)
        primary_button(buttons, "Save pager settings", self.on_save_settings,
                       tooltip="Write these options into the project's hive-pager.toml.")
        secondary_button(buttons, "Save for all projects", self.on_save_everywhere,
                         tooltip="Write self-join, auto prune, closed-chat wake and Nest on/off into every linked "
                                 "project that already uses the pager, daily wake limit included. Nest name and full control stay per project.")

        links = settings_ui.section(parent, "Link another repo's Nest",
                                    "Lets two repos page each other. Both need communication switched on.")
        form = settings_ui.Form(links)
        _name, controls = form.field("Folder")
        secondary_button(controls, "Browse…", self.on_browse_peer,
                         tooltip="Pick the other repo's folder.").pack_configure(side="right", padx=(8, 0))
        tk.Entry(controls, textvariable=self.peer_folder, font=FONT, **ENTRY_LOOK).pack(side="left", fill="x",
                                                                                      expand=True)
        form.help("The other repo's folder on this computer.")
        _name, controls = form.field("Its Nest name")
        tk.Entry(controls, textvariable=self.peer_name, width=24, font=FONT, **ENTRY_LOOK).pack(side="left",
                                                                                              padx=(0, 8))
        primary_button(controls, "Link both ways", self.on_link,
                       tooltip="Write the link here and in the other repo. Both must switch communication on.")
        settings_ui.wrap_when_narrow(controls)
        form.heading("Linked repos")
        _name, controls = form.field("Linked")
        self._peer_combo = ttk.Combobox(controls, textvariable=self.peer_pick, state="readonly", width=24)
        self._peer_combo.pack(side="left", padx=(0, 8))
        secondary_button(controls, "Unlink", self.on_unlink, tooltip="Remove the link on this side.")
        # folder paths are long: the label wraps to the card, or their ends are cut off
        self._peers_label = settings_ui.text(links, "")
        self._peers_label.pack(fill="x", pady=(8, 0))

        self.settings_card = panel
        if self.controls_card is None:
            self.refresh(force=True)
        else:
            self._load_settings(self.snap)  # a rebuilt card: fill it from what was last read
        # Its own timer: with the Controls tab never opened, Settings still follows a project switch.
        _later(panel, REFRESH_MS, lambda: self._tick(panel, "settings"))
        return panel

    def _combo_row(self, form, label: str, var: tk.StringVar, values: list[str], help_text: str) -> None:
        _name, controls = form.field(label)
        ttk.Combobox(controls, textvariable=var, values=values, state="readonly", width=18).pack(side="left")
        form.help(help_text)

    def _load_settings(self, snap: dict, fields: bool = True) -> None:
        """Show the linked Nests; with `fields`, also put the saved settings into the editable fields."""
        if not snap or "error" in snap:
            return
        self.settings_note.set(f"Nest {snap['nest']['name']} · {len(snap['peers'])} linked")
        if fields:
            self.self_join.set(snap["settings"]["self_join"])
            self.prune_auto.set(snap["settings"]["prune_auto"])
            self.nest_on.set(bool(snap["nest"]["enabled"]))
            self.closed_wake.set(snap["settings"]["closed_wake"])
            self.full_access.set(snap["settings"]["full_access"])
            budget = snap["settings"]["daily_wake_budget"]
            self.wake_unlimited.set(budget == 0)
            if budget:
                self.wake_limit.set(str(budget))
            self.nest_name.set(snap["nest"]["name"] if snap["nest"]["named"] else "")
        if self._peer_combo is not None and self._peer_combo.winfo_exists():
            self._peer_combo.configure(values=[p["nest"] for p in snap["peers"]])
        if self._peers_label is not None and self._peers_label.winfo_exists():
            lines = [f"{p['nest']}: {'handshake' if p['handshake'] else p['gap']}  ({p['root']})"
                     for p in snap["peers"]]
            self._peers_label.configure(text="\n".join(lines) or "No linked Nests.")

    def _wake_budget(self) -> int | None:
        """The daily wake limit the fields give: 0 for unlimited, else a positive number. None (with a message)
        when the number is not one, so nothing is saved."""
        if self.wake_unlimited.get():
            return 0
        text = self.wake_limit.get().strip()
        if text.isdecimal() and int(text) > 0:
            return int(text)
        messagebox.showwarning("Pager", "The daily wake limit must be a whole number above 0, "
                                        "or tick Unlimited.")
        return None

    def on_save_settings(self) -> None:
        from hive_planner import pager_closed, pager_onboard

        root = self.root_of()
        if root is not None and self._stale(root):  # before the fields, which are the last project's, are read
            return
        budget = self._wake_budget()
        if budget is None:
            return
        name = self.nest_name.get().strip()
        current = self.snap.get("nest", {})
        if name:
            wanted = name if name != current.get("name") or not current.get("named") else None
        else:
            wanted = "" if current.get("named") else None  # cleared: back to the folder's name

        full = bool(self.full_access.get())
        # asked against what is stored now, not what this card last read: another window may have switched it off
        if full and root is not None and not pager_closed.full_access(root) and not messagebox.askyesno(
                "Pager", f"Project: {root.name}\n\nGive chats woken in the background full "
                         "control?\n\nThey will edit and delete files and run "
                         "commands on this computer without asking, with nobody watching. They act on messages from "
                         "other agents, linked repos included, which can be wrong or hostile.\n\nYou can switch this off here at any time; "
                         "a run already going keeps what it started with."):
            full = False
            self.full_access.set(False)

        def save(root: Path) -> None:
            if not full:  # opting out comes first: a save that fails must not leave it on
                pager_closed.set_full_access(root, False)
            pager_onboard.save_settings(
                root, self_join=self.self_join.get(), prune_auto=self.prune_auto.get(),
                nest_enabled=bool(self.nest_on.get()), nest_name=wanted, closed_wake=bool(self.closed_wake.get()),
                daily_wake_budget=budget)
            if full:
                pager_closed.set_full_access(root, True)

        self._run(save)

    def on_save_everywhere(self) -> None:
        """The shared options (not the Nest name, not full control) into every linked project with a pager."""
        from hive_planner import pager_onboard

        roots = [r for r in self.all_roots() if r is not None]
        if not roots:
            messagebox.showwarning("Pager", "No linked projects. Link them on the Projects tab.")
            return
        budget = self._wake_budget()
        if budget is None:
            return
        if not messagebox.askyesno(
                "Pager", f"Write these options into {len(roots)} linked project(s) that already use the pager?\n\n"
                         f"Self-join: {self.self_join.get()}\nAuto prune: {self.prune_auto.get()}\n"
                         f"Nest: {'on' if self.nest_on.get() else 'off'}\n"
                         f"Wake closed chats: {'yes' if self.closed_wake.get() else 'no'}\n"
                         f"Daily wake limit: {'unlimited' if budget == 0 else budget}\n\n"
                         "Each project's Nest name and full control are not changed."):
            return
        result = pager_onboard.save_settings_everywhere(
            roots, self_join=self.self_join.get(), prune_auto=self.prune_auto.get(),
            nest_enabled=bool(self.nest_on.get()), closed_wake=bool(self.closed_wake.get()),
            daily_wake_budget=budget)
        lines = [f"Saved in {len(result['saved'])} project(s)."]
        if result["skipped"]:
            lines.append(f"{len(result['skipped'])} without a pager config were left alone.")
        lines += [f"Not saved: {folder}: {why}" for folder, why in result["failed"]]
        (messagebox.showwarning if result["failed"] else messagebox.showinfo)("Pager", "\n".join(lines))
        self.refresh(force=True)

    def on_browse_peer(self) -> None:
        from hive_planner import pager, pager_nests

        folder = filedialog.askdirectory(title="The other repo's folder")
        if not folder:
            return
        self.peer_folder.set(folder)
        if (Path(folder) / pager.CONFIG_NAME).is_file():
            try:
                self.peer_name.set(pager_nests.nest_name(Path(folder)))
            except pager.PagerError:
                pass

    def on_link(self) -> None:
        from hive_planner import pager_nests

        name, folder = self.peer_name.get().strip(), self.peer_folder.get().strip()
        if not name or not folder:
            messagebox.showwarning("Pager", "Pick the other repo's folder and its Nest name first.")
            return
        self._run(lambda root: pager_nests.link(root, name, folder, both=True))

    def on_unlink(self) -> None:
        from hive_planner import pager_nests

        peer = self.peer_pick.get().strip()
        if peer:
            self._run(lambda root: pager_nests.unlink(root, peer))
