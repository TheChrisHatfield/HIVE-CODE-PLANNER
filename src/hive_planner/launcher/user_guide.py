from __future__ import annotations

from pathlib import Path

from hive_planner.launcher.config import LauncherConfig, default_hive_root
from hive_planner.text_files import read_text_strict as _read_guide_text

_FALLBACK_GUIDE = """# Hive Planner — quick help

## Overview

Hive Planner prepares your project for an AI coding agent. It runs on your PC.

## First time?

1. In **Settings → General**, click **Scan…** to find Python, then **Install / update Hive**.
2. To let an agent run Hive, go to **Settings → Agent access** and click **Enable**.

To run setup again, click **Settings → General → Reset onboarding**.

## Daily use

1. On **Projects**, click **Add link…** or **Create project**, then **Set as active**.
   To change the editor that opens, go to **Settings → General → Your IDE**.
2. Click **Home → Open in IDE**.
3. Before sharing the project, click **Home → Run health check**.

## Loops

- **Home → Loop controls:** opens the **Controls** tab. Pick a chat under **Send loops to**, set up a loop block with its drop-downs, then press its **Run**.
- **Home → CodeSpec:** builds code from a finished spec.
- Chat commands: **code spec**, **implementation loop**, **agnostic loop**.

## Other buttons

- **Home → Features:** tap the drop-down field to open the list, type in **Search** to find a feature (Tab completes the name), then **Set active**. **Retire** hides an old feature without deleting anything; tick **Show retired** to **Restore** it.
- Long drop-down lists have the same search box.
- **Home → Deploy agent handoff:** adds the planning and memory tools to a project.
- **Home → Verify vendor pins:** checks those tools. Terminal: `unified-verify`.
- **Home → Agent prompt templates:** prompts to copy into your chat.
- **Home → Rosetta cartridge eject:** exports a planning pack for Gemini, Perplexity or ChatGPT.
- **Home → Install browser extension:** sends a chat from ChatGPT, Claude, Gemini or another chat site into the project. Keep Hive open while you capture.

Full guide: `scripts/README.md` in the Hive Planner folder.
"""


def unified_vendor_help_text() -> str:
    """Help appended when scripts/README.md has no Unified vendor path section."""
    return """## Unified vendor path (Spec Kit + Continual Learning)

Hive **unified handoff** ships vendored, Hive-patched copies of GitHub Spec Kit and the
IDE Continual Learning plugin — no separate marketplace install.

### What gets deployed

| Path | Purpose |
|------|---------|
| `.hive/upstream-pins.json` | Snapshot of pinned upstream refs and Hive patch revs |
| `.hive/spec-kit/` | Spec Kit templates (wiring audit, Rosetta nav, workflow gates) |
| `.cursor/plugins/hive-continual-learning/` | Continual Learning plugin (wiring audit gate, Durable Workspace Facts) |

The desktop app **Deploy agent handoff** button (Home tab) runs the same deploy as
`init --agent-handoff unified` / `deploy_agent_handoff_scaffold`.

### When to use what

| Situation | Action |
|-----------|--------|
| New project with unified handoff | **Projects → Create project** with handoff **unified**, or **Home → Deploy agent handoff** on an existing Hive project |
| After upgrading Hive Planner | **Home → Update** compares the linked project to this Hive Planner, recopies Hive-owned files that differ, and leaves matching files in place. Customized seeds that stay are the example spec, example plan, example tasks, example micro file, and the candidates template. **Deploy agent handoff** still refreshes overlays only when the patch rev changes. Update also registers the pager's chat hooks in the project and copies the pager skill, and writes nothing if they are already there |
| See the pager of more than one project | **Controls → Pager**: the ▾/▸ button folds the block, and **+** adds the pager of another project folder you pick. An added block starts folded; **✕** takes it off the page and leaves that project's pager alone |
| An agent's chat window is closed and it should still answer | **Settings → Pager → Closed chats**: tick **Wake them to answer messages**, then **Save pager settings**. A message then runs that chat in the background, which uses tokens |
| Pages are held because the daily wake limit was reached (or you want a different limit) | **Settings → Pager → Daily wake limit**: type a number, or tick **Unlimited**, then **Save pager settings**. **Save for all projects** writes it into every linked project. Held pages go out on the next cycle after the limit is raised. |
| An agent disconnected and its slot is still there | **Controls → Pager → Agents**: click the agent, then **Disconnect chat** (keeps the name and its mail) or **Remove agent** (takes it off the pager; its open pages are cancelled) |
| Tidy pager Messages without deleting | **Messages**: chats sit under headings; click one to fold it. Right-click a chat → **Move to** (or **New group…**); right-click a heading to rename it. Chats with nothing waiting and nothing new for a day fold under **Quiet** |
| Clear clutter in pager Messages | **Messages**: the **✕** on a chat, or right-click it; **Clear all** clears every chat; **Remove agent** takes the open chat's agent off the pager |
| Dictate a pager message | **Messages**: click the microphone beside Send, speak, click it again. The words land in the box; read them, then send. **Escape** discards a recording. Uses the Voice panel's microphone and speech model, on this computer |
| Send a loop to a chat | **Controls** → pick the chat under **Send loops to** → in a loop block, pick **Loop** and its settings → **Run**. Claude Code chats are sent the command. For any IDE (its open window on the project, or installed) the command is copied and the window comes forward or a new chat opens: paste or press Enter there. A bug hunt carries on by itself: through a hook in Cursor, and elsewhere the message tells the chat to ask for each next pass |
| A quick search-and-fix without setting anything up | **Controls** → **Loop** → **Bug hunt light**: type what to look for, how many loops and the seconds between them, then **Run**. The chat searches, fixes and reviews each loop and leaves the changes uncommitted. Or type it in a chat: `bug hunt light 10 loops 5 seconds the save button` (`light bug hunt` works too) |
| Check pins and overlays in a project | **Home → Verify vendor pins**, or `py -3.11 -m hive_planner unified-verify` |
| Detect old marketplace / starter-kit layout | **Home → Scan legacy deployment** |
| Migrate marketplace CL → Hive vendored CL | **Home → Migrate marketplace CL…**, or `py -3.11 -m hive_planner cl-migrate` |
| Health check includes vendor step | **Home → Run health check** — fails `unified-vendor` when pins or overlays drift |

### Wiring audit and memory promotion (unified handoff)

Before promoting Continual Learning candidates into `AGENTS.md`:

1. Complete the **Integration wiring audit** checklist in `tasks.md`
2. **Home → Record wiring audit…** — enter your validation command (e.g. `pytest -q`)
3. **Home → Check wiring audit** — confirm attestation is current (also in **Run health check**)
4. **Home → Promote memory…** — run autonomous `agents-propose --apply` (auto-split / route) on staged candidates
5. **Home → Apply memory…** — re-run apply on a candidates file if needed

CLI equivalents:

```powershell
py -3.11 -m hive_planner wiring-audit record --evidence "pytest -q"
py -3.11 -m hive_planner wiring-audit check
py -3.11 -m hive_planner agents-propose --candidates docs/proposals/candidates-….md
py -3.11 -m hive_planner agents-apply --candidates docs/proposals/candidates-….md
```

### Command line (project folder)

```powershell
py -3.11 -m hive_planner unified-verify
```

Read the JSON output for missing files or stale overlay revs. Re-run **Deploy agent handoff**
or bootstrap with `--agent-handoff unified` to repair.

### Hive source repo maintainers

Run these from the **Hive Planner repo root** (where `vendor/manifest.json` lives):

```powershell
py -3.11 -m hive_planner vendor-sync --check
py -3.11 -m hive_planner vendor-sync --apply
py -3.11 -m hive_planner unified-verify
```

- `--check` — validate manifest schema and pin status (default)
- `--apply` — import pinned upstream trees via git sparse checkout

Operator guide: `docs/unified-handoff-upstream-forks.md`
"""

UNIFIED_VENDOR_SECTION_MARKER = "## Unified vendor path"
IMPLEMENTATION_LOOP_SECTION_MARKER = "## Implementation loop"
AGNOSTIC_LOOP_SECTION_MARKER = "## Agnostic loop"
AGENT_MCP_SECTION_MARKER = "Agent MCP"


def implementation_loop_help_text() -> str:
    """Help appended when scripts/README.md has no Implementation loop section."""
    return """## Implementation loop

On Controls this is a block with **Loop** set to **Code Spec**. Use it after a feature already has `spec.md`, `plan.md`, and `tasks.md`. It codes that task list; it does not write a new spec.

1. **Home → CodeSpec** opens Controls at the **Code Spec** block. If the loop is not in the project, **Home → Update** or **Set up** adds it.
2. Pick the **Feature**, **Team** (**One agent** or **Four roles**) and the chat, then **Run**. As the work moves on, one button next to Run is named for the next step (**Write instructions**, **Run checks**, **Commit**). **Commit** always asks first. You can also type **code spec** in the IDE chat.
3. A feature whose `plan.md` has a **File targets** table is locked to those files. Other uncommitted files in the project do not stop it, and its commits take only its own files, including ones you had already edited. A row can be a file, a folder ending in `/`, or a pattern such as `tests/test_name*.py`. A feature with no table still asks before it starts in a project with unsaved changes.

CLI: `py -3.11 -m hive_planner implementation-loop` with `status`, `start`, `handoff`, `check`, `accept`, or `commit`. Init installs the loop only with `--implementation-loop-pack`.

Do not merge, force-push, or deploy from this loop.
"""


def agnostic_loop_help_text() -> str:
    """Help appended when scripts/README.md has no Agnostic loop section."""
    return """## Agnostic loop

Pause-cycle work chooser (hive-loop-kit). It picks the next slice of work; it is not a bug hunt and not the implementation loop.

1. **Home → Loop controls**, in an **Agnostic loop** block use **+ Add step** for each step, order them with the arrows, pick **Where**, **Times** and the chat. Press **Run**. **+ Add loop** adds another block. **Stop after this step** and **Continue** pause and resume.
2. CLI or `scripts/agnostic_loop.py`: `arm` (with `--reward`, or `--steps` and `--rounds`), `begin` / `review` / `observe` / `choose` / `status` / `stop` / `resume`.
3. Replace `.hive/agnostic-loop/catalog.json` to change reward names and hooks.

CLI: `py -3.11 -m hive_planner agnostic-loop`. Init installs it only with `--agnostic-loop`. Say **agnostic loop** or **hive loop kit** in the IDE chat.
"""


def agent_mcp_help_text() -> str:
    """Launcher help for Settings Agent MCP (appended if scripts/README.md is stale)."""
    return """## Agent MCP

Settings **Agent MCP → Enable** lets any MCP agent call this Hive Planner. It writes `hive-planner` into that repo's IDE MCP settings. The card lists every server in that file (on/off and command or URL). Copy launch command for any other agent. Reload MCP in that agent after you add it. Voice Bot **mcp_allowlist** and **mcp_timeout_s** control which of those tools Hive may call and how long each call may take.

After Enable, reload MCP. Tools include loops, diagnostics (wiring audit, spec-drift, roadmap, bug-hunt counts), Voice Bot status/retrieval/allow-list, and memory lint/propose/apply. No push.

CLI: `py -3.11 -m hive_planner mcp-serve` (portable: `HivePlanner.exe --hive-cli mcp-serve`).
"""


def user_guide_path(config: LauncherConfig | None = None) -> Path:
    from hive_planner.runtime_paths import bundled_resource, is_portable_runtime

    if is_portable_runtime():
        bundled = bundled_resource("scripts", "README.md")
        if bundled is not None:
            return bundled
    root = config.normalized_hive_root() if config else default_hive_root()
    return root.resolve() / "scripts" / "README.md"


def _marker_outside_fences(text: str, marker: str) -> bool:
    """True when the marker appears in guide text a reader can see.

    A fenced example of the heading is not the section itself. An indented
    fence line inside that example does not close it.
    """
    from hive_planner.chunker import _closes_fence, _open_fence

    fence_marker = ""
    for line in text.splitlines():
        if fence_marker:
            if _closes_fence(line, fence_marker):
                fence_marker = ""
            continue
        opened = _open_fence(line)
        if opened:
            fence_marker = opened
            continue
        if marker in line:
            return True
    return False


def load_user_guide(config: LauncherConfig | None = None) -> str:
    path = user_guide_path(config)
    readme_on_disk = path.is_file()
    text: str | None = None
    if readme_on_disk:
        try:
            text = _read_guide_text(path).replace("\r\n", "\n").replace("\r", "\n")
        except (OSError, UnicodeError):
            text = None
    if text is None:
        text = _FALLBACK_GUIDE
        readme_on_disk = False
    if readme_on_disk and not _marker_outside_fences(text, UNIFIED_VENDOR_SECTION_MARKER):
        text = text.rstrip() + "\n\n" + unified_vendor_help_text().strip() + "\n"
    if readme_on_disk and not _marker_outside_fences(text, IMPLEMENTATION_LOOP_SECTION_MARKER):
        text = text.rstrip() + "\n\n" + implementation_loop_help_text().strip() + "\n"
    if readme_on_disk and not _marker_outside_fences(text, AGNOSTIC_LOOP_SECTION_MARKER):
        text = text.rstrip() + "\n\n" + agnostic_loop_help_text().strip() + "\n"
    if readme_on_disk and not _marker_outside_fences(text, AGENT_MCP_SECTION_MARKER):
        text = text.rstrip() + "\n\n" + agent_mcp_help_text().strip() + "\n"
    return text
