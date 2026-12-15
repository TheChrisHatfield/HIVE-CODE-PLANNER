# Changelog

All notable changes to **Hive Code Planner** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Package version lives in `pyproject.toml`; published tags and release bodies live on [GitHub Releases](https://github.com/TheChrisHatfield/HIVE_CODE_PLANNER/releases).

**Roadmap validation:** `py -3.11 -m hive_planner roadmap-status` checks that all 22 compiler-stage features have `spec.md`, Delta micro brief, and `tasks.md` (see `ROADMAP_FEATURES` in `src/hive_planner/roadmap_status.py`).

Authoritative stage tables: [`docs/delta/STAGE_ROADMAP.md`](docs/delta/STAGE_ROADMAP.md).

---

## [Unreleased]

- `Add missing files` and `Deploy agent handoff` no longer fail with `Unified handoff incomplete` when `AGENTS.md` lists a feature that has no files yet: they now create its empty spec, plan, tasks and delta brief.
- `Add feature` and `Set active` create those files straight away.
- Opening a project in the launcher creates any Hive handoff files it is missing, without replacing anything, and lists them in the log.
- The memory-check popup now says `AGENTS.md` has not been updated and to run `/continual-learning`; it used to say an update was running.
- Continual-learning overlay rev 4: repos holding an older hook (some with no popup) are reported stale and replaced on deploy or Update.
- The memory popup no longer turns into a dialog that stays open when `TCL_LIBRARY` points at a moved packaged app.
- A source checkout deploys its own continual-learning templates, not an older copy bundled in the packaged app.
- Links from the installed continual-learning plugin to the contract docs resolve again.
- Pager preset cartridges: load a Markdown file of how agents work together, send it, or eject it to another repo (R139).
- Pager: local models and other agent programs can be woken (`hive_planner.pager_local`, R138).
- Pager daemon no longer closes a woken agent while it is still working.
- Pager instructions now reach Zed agents, as the skill `.agents/skills/hive-pager/SKILL.md` (R124).
- Pager: `Auto organization` seats a team from counts and a role document, then opens and joins one chat per agent by keyboard (R140). Agents get personal names beside their roles and keep waiting for pages until dismissed. Every repo now has the agentic cluster playbook as a built-in preset cartridge (R139).
- Pager: while `Auto organization` types, your keyboard and mouse are locked (Esc unlocks and stops), and a window says `Please wait`, `almost complete`, then `Complete` or `Stopped` (R143).
- Pager: `Auto organization` chats are named `<role>_<name>` (`orchestrator_ada`), a blank team name is the repo's, and where the editor has chat groups (Claude Code, by mouse) the `Complete` window says how to make one (R144).
- Pager: `Orchestrator ping` (Controls) pages the orchestrator, or a cluster's gateway, a single dot on a timer from 2 minutes to 24 hours, so it wakes and runs its next pass (R142, R146). Also `scripts/pager_pulse.py`.
- Pager: Settings has an opt-in `Full control` for chats woken while closed: they edit files and run commands without asking. Off by default, kept on your computer, not in the repo (R145).
- Pager: a local model answers a page as it would a chat message; two local agents no longer answer each other until the hop limit.
- Pager: an `--agent` wake command is run again while pages are still unread, instead of 3 minutes a page.
- Pager Messages takes dictation: a microphone beside Send, written out on this computer (R133).
- Cluster hexagons show each member's initials, on the card and in Messages (R134).
- The Send button is drawn smooth (R135).
- Pager health check no longer reports the daily cleanup as lost messages.
- Pager: a chat that left, moved or was removed is no longer woken for its old slot.
- Pager: empty or remove a slot (Controls card, Messages, `slot free|remove`).
- Pager Messages: clear one chat or all of them.
- Pager: the hop limit no longer refuses answers to the person.
- Pager: a chat can send only under its own name.
- Pager: a chat that once joined by agent id can join under a name again.
- Pager: picked agents and clusters are highlighted; Leave pager asks first.
- Pager Messages: minimize, maximize and close buttons.
- Pager Messages: one tap on a member's name opens the private chat; the window no longer flickers as it opens.
- Pager Messages: dictation shows that it is listening and writing, and the text arrives sooner.
- Pager: a message to an agent that cannot be woken now says so; a chat is also woken after a turn that ended in an API error.
- Controls: the pager card is titled Pager — Clusters and Nests and grouped into Agents, Clusters and Nests. Free slot is now Disconnect chat, Remove slot is now Remove agent.
- Controls: the chat picker sits under Loops and reads Send loops to.
- Pager: a chat whose window is closed can be woken to answer (Settings, Closed chats; off by default).
- Home: Pager & clusters now reaches the pager on the first press, not only the second.

### Fixed

- **Update repairs old starter files that fail the health check.** Projects set up earlier could not pass `handoff-artifacts` and `spec-drift`, because Update left their `example-feature` files as they were. Update now adds what is missing (spec sections, the tasks wiring-audit checklist, navigation links) to files that are still the original placeholder, keeps a backup, and leaves rewritten files alone (unified-handoff-v2 R9).
- **Code Spec works on one feature's files, whatever else is uncommitted.** A feature whose plan has a File targets table is locked to those files. Uncommitted files elsewhere in the project no longer stop it or make it run checks first, and each commit takes only the feature's own files, including ones edited before the loop began, which used to be left out of the commit. Changed files the table does not name are left uncommitted and listed in the result. A File targets row can now be a pattern such as `tests/test_name*.py`. A feature with no table behaves as before (implementation-loop R14).
- **Update refreshes Code Spec in a project that lost its progress file.** A project with the Code Spec command but no `state.json` (a fresh clone that keeps `.hive` out of git) was skipped; it now gets the current instructions and keeps its team size. The copies of the Code Spec rule and command that other IDEs read are now brought up to date even when Update stops on an unrelated problem, and a read-only file no longer leaves a stray `.tmp` file that Update listed as updated.
- **Cluster commands no longer crash on a hand-written cluster.** A cluster written in `hive-pager.toml` as a dotted key or an inline table, without its own `[clusters.<name>]` section, made `cluster add`, `set`, `join` and the rest end in a Python error. They now refuse, say how to write the section, and change nothing. `cluster delete` and `nest unlink` no longer say they removed such an entry when it was still in the file.
- **Two rare pager crashes found by a stress test.** When two programs wrote the same pager file at the same moment (for example Update running twice, or Update while a chat joined), the second could stop with a "file not found" error; the files themselves were always correct. And a pager command that read a mailbox at the instant the automatic cleanup was compacting it could stop with a "permission denied" error on Windows. Both now wait and carry on.
- **A project's pager hooks no longer reach into the Hive checkout.** After Update, a project that no chat has joined yet has no `hive-pager.toml`, and its hooks used the pager of the folder the hook scripts sit in. With self-join set to automatic there, new chats in other projects joined the wrong pager. The hooks now stay in the chat's own project.
- **A message from Controls runs the whole loop.** It no longer says "run one pass": a step list runs to its last step, and Code Spec goes from task to task in a chat that has no continuation hook. The loop instructions no longer promise a hook a project may not have, or leave out that a one-agent run needs no `accept`.
- **Code Spec says where it stands.** A blocked run shows why it stopped; a finished feature sends nothing and says so; a refused start lists its reasons one per line; the override question is in plain words.
- **Controls answers stay in view, and cards keep the window's width.** A window resized just before a tab was opened could leave the page wider than the window.
- **The PersonaPlex voice now answers from the knowledge look-up.** Two parts. The look-up never started on a live call, because the model's text holds only its own words; a speech-to-text worker now supplies yours, as the Moshi-RAG voice has it, and runs only while there is sound on the mic. And the model ignored the text it was given and often stopped mid-answer, because reading it is a skill learned in the Moshi-RAG model's weights; `scripts/personaplex_rag_merge.py` adds that learned change to the PersonaPlex weights, with no training. On scripted live calls 21 of 24 answers stated the looked-up fact, none stopped, and the voice kept its pitch. Use it by pointing `personaplex_weights` in `.hive/voice-bot/config.json` at the merged file. Numbers are still read loosely, and a wrong look-up text is followed too (PersonaPlex_migrate PP24, PP25, G289, G290).
- **Voice bot speech no longer chops on a short mic noise.** The model is cut off only after 0.25 s of loud mic audio, and the speaker rebuilds a 0.24 s reserve after it runs dry (Voice_Bot R54).
- **The voice bot no longer cuts or dips its own voice on an open speaker.** Set **Settings > HIVE Voice Bot > Interrupting** to Off when you listen through a speaker (Voice_Bot R57).
- **The start of the voice bot's answer is no longer cut off.** Your own turn was treated as an interruption, so an answer that came within 0.6 s lost its first part (Voice_Bot R56).
- **The voice bot is easier to interrupt without losing words.** The model's volume dips at the first loud sound and it stops only if you keep talking. **Settings > HIVE Voice Bot > Interrupting** sets Low, Normal or High (Voice_Bot R55).

### Added

- **Bug hunt runs beyond Cursor.** `bug-hunt --host claude|codex|copilot|manual|all` (MCP: `hosts`) installs it for Claude Code, Codex, GitHub Copilot, or any agent without a stop hook. One chat owns a running hunt, so another chat's reply or abort no longer takes it over. Editors other than Cursor have not yet run an installed hunt.
- **Controls is one block per loop.** **Agnostic loop**, **Code Spec** and **Bug hunt** each have their own block with drop-downs and their own **Run**; **+ Add loop** adds another, blocks fold, and one **Send to chat** list serves them all. In an Agnostic loop block, steps are added from a list and reordered with arrows, and run as a sequence with **Stop** and **Continue** (`agnostic-loop arm --steps … --rounds …`, `stop`, `resume`). A block's settings can be saved under a name. The command lists and **Install CodeSpec** are gone; **Home > Update** adds the loops a project never had.
- **Bug hunt carries on outside Cursor.** A hunt sent from Controls to a Claude Code chat, or any target other than Cursor, uses the hunt's manual mode, so it no longer stops after one pass. Controls also shows a hunt as running while a pass is being worked, and asks before sending a second one.
- **Controls Run no longer sits greyed out without a reason.** With no chat picked it can be pressed, and says to pick one. When the project has exactly one open chat, or one IDE window and no chat, it is picked for you.
- **Pager hooks from the built app.** A built app that sits inside a source checkout uses that checkout's hook scripts, so it no longer warns that they are missing.
- **Controls sees every IDE.** The Chat list now covers every IDE Hive knows, not only VS Code, Cursor and Zed on PATH: a window already open on the project comes first and is brought forward to paste into, installed editors that can open a new chat follow, then the other installed IDEs. **Install CodeSpec** takes the project from the front-most window of any IDE, not only Cursor, and asks first when it cannot match that window to a project.
- **Pager blocks in Controls.** The Controls pager card folds with a ▾/▸ button, like the loop blocks. **+** in its header adds the pager of another project folder you pick, so several projects' pagers sit side by side. An added block starts folded, shows its folder's name, opens its own Messages window, and comes back at the next start; **✕** removes it from the page and leaves the project's pager alone.

### Changed

- **Update sets up the pager.** Home > Update now registers the pager's chat hooks in each linked project, the same step as `pager install-hooks`, so an older project gets the pager by updating. It writes nothing when the hooks are already there, and the Home log says which hooks were added or pointed at this checkout again. Claude Code still asks you to approve new hooks in `/hooks`, and chats that are already open must restart to load them. Hooks kept in a project's shared `.claude/settings.json` are left alone.
- **The pager works from any IDE's terminal.** Cards, briefs and wake lines used to name one command, `py -3.11 -m hive_planner.pager`, which fails in a terminal whose Python does not have Hive installed (an IDE's own virtual environment, another Python version, a machine with no `py` launcher). Hive now checks which form runs on this computer and prints that one. When none has Hive installed it prints `<python> "<checkout>/scripts/hive_pager.py"`, a new launcher that needs nothing installed. Set `HIVE_PAGER_CMD` to name the command yourself.
- **Update tells agents in every IDE about the pager.** Home > Update writes a pager rule and a `hive-pager` command into the project and copies them into the format of each IDE the project is set up for (Cursor, VS Code and Visual Studio Copilot, Windsurf, JetBrains Junie, Claude Code). They say how to join from any IDE, read and answer a page, and use the MCP tools when no command runs. The exact command for this computer is kept in `.hive/pager/command.txt`, which git ignores.
- **Update also copies the pager skill.** Home > Update puts `.claude/skills/hive-pager/SKILL.md` in the project, so a chat there that is asked to join the pager, page someone or leave knows the commands. If you edited the project's copy, your version is kept in `.hive/update-backups/`.
- **Pager hooks pick a Python that works.** When the hooks are installed, Hive tries `py -3.11`, then the Python running Hive, then `py -3` and `python`, and uses the first that can run the pager (3.11 or newer). Hooks already installed are not changed.

---

## [1.4.0] - 2026-12-10

The two headline additions are **hive-pager**, a central hub that lets separate agent chats in your IDE talk to each other and be controlled, and **Voice_Bot**, a spoken interface to your coding agent. Voice_Bot is **experimental and a work in progress**: it is not fully implemented, and parts of it are still being built and tested.

### Highlights

- **hive-pager (new):** turns each separate chat window in your IDE into an independent agent that you can coordinate from one hub.
- **Voice_Bot (new, experimental, work in progress):** talk about your code, delegate tasks, and hear results. Not fully implemented yet; some live-hardware checks are still open.
- **Coding loops (new):** CodeSpec, bug hunt and the agnostic loop.
- **Desktop app:** Controls tab, voice panel, Messages window and a refreshed look.
- **MCP server (new):** any MCP agent can call Hive Planner.

### hive-pager (coordinating agent chats)

Each chat window in your IDE is normally a separate, isolated agent: it cannot see or message the others. hive-pager changes that. Each chat can join the pager and become an independent agent with its own slot, and the pager is a central hub that routes messages between them.

- **Separate chats, one hub:** every project has one pager. Chats join it, and the hub keeps track of who is available and where each message goes.
- **Messages that wake a chat:** a message sent to an idle chat wakes it, so it reads the message and replies without you typing anything. Replies and acknowledgements travel through the same hub. Unanswered messages are re-sent and then escalated to you.
- **You stay in control:** the Messages window in the desktop app lets you read all agent traffic and write to any agent yourself.
- **Groups:** send one message to a named group of chats, either to every member or to whichever member is ready.
- **Sealed groups:** a group can be sealed so its members cannot start a message to agents outside it. You open a gate when you want that to happen, and close it when the work is done.
- **Across repositories:** each repository has its own hub, and two hubs can be linked so their agents can reach each other, with a switch you turn on.
- **Setup and roster:** one command to join, agent ids, a roster of who is reachable, and automatic cleanup of stale entries.

```text
py -3.11 -m hive_planner.pager install-hooks   # once per project
py -3.11 -m hive_planner.pager join <name>     # run by a chat that should become reachable
py -3.11 -m hive_planner.pager roster          # who is reachable
```

### Desktop app

- Rounded panels, pill buttons and chip tabs; the voice panel hides in narrow windows; window position is remembered; touch mode setting.
- Smoother window resizing and dragging, with the paint mode chosen from measured layout cost.
- Home buttons can be grouped and rearranged by dragging.
- Home, Controls, Projects and Settings rearrange to fit narrow or zoomed windows; Settings is split into categories.
- **Works with your IDE:** Add link and Open in IDE recognise projects from the VS Code family, JetBrains IDEs, Zed, Visual Studio and Sublime Text. Hive can copy the project's rules and commands to the places other coding agents read them.
- **Controls Execute** can send a loop's start phrase to a chosen chat, including agents that joined the pager and new chats in several editors, or copy the command.
- **Update** follows the packaged files, refreshes installed features, removes retired files, and backs up before it rewrites anything.
- The user guide shows as formatted text inside the app.

### CodeSpec

- Commits only the files it chose, so other staged files stay staged; survives `git rm` and `git mv` during a task; keeps a task's work when started again; stops the whole process tree when a command times out; hides more kinds of secrets in its output.

### Also added

- **Browser extension:** save a shared ChatGPT conversation as Markdown (`browser-ext`).
- **GPU router:** one switch over interchangeable GPU scheduling backends.
- **Moshi tool lane:** Moshi can propose tool calls that run only after you approve them.
- **PersonaPlex migration (in progress):** work toward replacing the Moshi-RAG speech model.

### Documentation

- README now explains each feature on its own, with a getting-started section.

### Voice_Bot and Moshi (conversation layer, experimental)

Work in progress. Voice_Bot is not fully implemented; the items below are built and tested so far, and the remaining work is tracked in [`docs/specs/Voice_Bot/tasks.md`](docs/specs/Voice_Bot/tasks.md).

Voice_Bot is the hosted voice session: permissions, task bridge, evidence, and adapters. **Moshi** is the primary duplex speech layer inside Voice_Bot (not a separate product).

- **Runtime and bridge (T003–T028):** voice runtime bridge, runner lock, ACP task runner, contract adaptation; bridge retry returns `context_snapshot_id` on duplicate submit so `/v1/task` accepts retries (R29).
- **Runner surface (T004–T011, implementation-loop T023–T025):** read-only ACP runner, approvals queue, interrupt, and results wiring through the implementation loop.
- **Moshi live path (sessions 15c–15m, R37):** call-gate handover between panel and live call; shared q8 STT language model; faster STT shutdown; live utterances skip the Moshi listen gate when already on a live call; spoken **submit** starts task watch (T042); panel fixes for stop-during-gate, dropped-call state, and approval polling; operator notice when Moshi starts with `stt_provider` unset.
- **STT and mic:** `FasterWhisperAdapter` imported from `hive_planner.voice_stt` so live-mic recording can transcribe; WER/RTF benchmarks guard empty references and zero-length audio; `ensure-runtime` treats pip exit 0 as failure when `moshi` still cannot import.
- **Security / context:** `isInsideWorkspace` rejects in-root names starting with `..`; Voice_Bot follow-ups keep excluded snapshot context so dispatch cannot refill secrets from disk.
- **Artifacts:** specs, evidence register, Delta micro doc, cartridge packs, and a large `tests/test_voice_*` suite (bridge, lock, gates, latency, concurrency, live permission).

Validate (examples):

```text
py -3.11 -m hive_planner voice-bot status
py -3.11 -m pytest tests -q -k voice
```

### Bug hunt (prediction ranking and recovery)

- **Ranking robustness:** NaN-safe reads, integer digit strings, import-time side effects removed from 603-blend restore, 909-mix refit, GAN scoring/best-fold, weak-batch adds, and stratified fit helpers; seventh-signal guard uses word boundaries so filenames like `auto_hivectm_guard_e2e.py` are not false guarded negatives.
- **R10 — exploration and attribution:** bounded uncertainty coverage bonus; versioned attribution on queue rows; direct override with repository containment and symlink-aware source validation; Python/C# fixtures with grounded labels.
- **R11 — empty-search recovery:** bounded empty-result recovery state with confidence; recovery controller after normal empty threshold; prompt/hook wiring carries recovery metadata; malformed `continue.json` and legacy row fixtures covered in tests.
- **Hooks and transcripts:** empty hook payload when recovery is exhausted (the IDE does not start another pass); UTF-16 LE transcripts and hooks without BOM keep memory notices and hunt continuation correct on Windows.

Entry points:

```text
py -3.11 -m hive_planner bug-hunt
```

### Implementation loop and CodeSpec (desktop)

- **File-overlap gate (T030–T031)** and Voice_Bot task handoffs through the loop coordinator.
- **Start guard:** implementation-loop **start** fails when `tasks.md` cannot be read instead of reporting ready.
- **Home / Controls UI:** CodeSpec install no longer overwrites the first Controls block (Bug hunt vs Agnostic loop); Check pack listed in CodeSpec help when the Home guide lacks an Implementation loop section; multiple Controls blocks keep separate result lines.

```text
py -3.11 -m hive_planner implementation-loop status
```

### Agnostic loop

- Hit/miss recording rejects unrecognized hits; JSON `true` in state does not skip the first hook; UTF-16 LE state files remain readable.
- **Portable rebuild:** `scripts` one-click Windows `.bat` to rebuild the agnostic portable layout on any PC.

### Cartridge compiler, Delta, and MCP

- **Promote/emit:** shared `promote_cli_exit_code` so agent-handoff-off matches emit (exit 0); missing `memory.md` reported as skipped **(missing)** not **(not draft)**; non-object manifest replaced instead of crashing emit; junction folders skipped on import/adapt; draft promotion skips unreadable drafts; promote no longer writes fenced example bullets into memory candidates.
- **Scoring/index:** null chunk keywords coerced; frozen GAN scoring does not run on import.
- **MCP:** server stays up on non–UTF-8 bodies; project tools reject missing folders; UTF-8 BOM on `.cursor/mcp.json` rewrite failures reported instead of raising out of Settings; no-BOM UTF-16 configs described accurately.

### Integrations and launcher

- **GitHub:** per-source download staging; Bearer/token prefix stripped from pasted tokens; auth header not doubled.
- **Goose:** `{SCRIPT}` and argument placeholders resolved when registering YAML recipes.
- **Catalog:** fractional YAML priorities rejected; free-text search includes author; bundle search stays on the same catalog source as resolve; null Azure DevOps token treated as missing.
- **Graph/bundles:** single node with `edges` key parsed as node, not empty bundle.
- **Portable GUI:** startup dialog when portable bootstrap fails (windowed exe no longer silently drops stderr).
- **Plugins:** refuse deleting marketplace plugin with invalid `plugin.json`; UTF-16 LE manifests without BOM; C# field token scan so used PascalCase assignments are not `dead_setting`.
- **Bluetooth routing health:** count live speakers by device identity, not commas in Windows display names.
- **Probes:** G5 live probe does not start on import or exit early at 15s; R24 RSS judged against unrounded bytes.

### Windows encoding hardening (cross-cutting)

Many fixes target **UTF-16 LE** files saved without a BOM (common on Windows): hooks.json, `continue.json`, bug-hunt overlays, cartridge manifests and notes, Delta docs, CL stop-hook turn counts, MCP config, and agent transcripts. Read paths normalize or fail clearly; verify/deploy/bug-hunt install merge hooks instead of claiming missing `workspaceOpen`.

### Changed (summary)

- **bug-hunt** listed first in `AGENTS.md` active lanes so wiring audit and CodeSpec default to that feature when multiple lanes are open.
- **`hive-voice-bot` extension** tracked in-repo as baseline before bug-hunt fixes.

### Validation

```text
py -3.11 -m hive_planner roadmap-status
py -3.11 -m hive_planner ci-check
py -3.11 -m pytest tests -q
```

---

## [1.3.0] - 2026-10-21

First **GitHub release** tag. Bundles Stages **1–9** (versions 1.0.0–1.2.0 were developed in-repo before this publish).

### Added

- **Stage 9 — unified upstream deploy (`unified-handoff-v2`, `roadmap-complete-v4`):** vendored, pinned forks of [Spec Kit](https://github.com/github/spec-kit) and [Cursor Continual Learning](https://github.com/cursor/plugins/tree/main/continual-learning) with Hive symbiotic patches. `hive_planner init` / bootstrap writes **both** into a target project; IDE CL plugin and Hive CLI share one contract.
- **CLI:** `unified-verify`, upstream pin check/apply, vendor manifest verification against `.hive/upstream-pins.json`.
- **Docs:** operator guide [`docs/unified-handoff-upstream-forks.md`](docs/unified-handoff-upstream-forks.md); v1.3.0 called out in README, ARCHITECTURE, and AGENTS.

### Validation

- `roadmap-status` — **22/22** features (adds `unified-handoff-v2`, `roadmap-complete-v4`).
- Stage 9 closure: `ci-check`, `tests/test_unified_handoff.py`.

[Release notes on GitHub](https://github.com/TheChrisHatfield/HIVE_CODE_PLANNER/releases/tag/v1.3.0)

---

## [1.2.0] - 2026-06-26

### Added

- **Stage 8 — starter kit and hardening (`starter-kit-v2`, `roadmap-complete-v3`):**
  - `hive_planner init --profile full` scaffolds `pyproject.toml`, `src/` + `tests/`, `.gitignore`, and a GitHub Actions CI stub; optional `--git-init`.
  - Path and **active-feature** validation on bootstrap and launcher flows (invalid feature ids and unsafe init targets rejected).
  - Security/path validation hardening aligned with starter-kit v2 profile.

### Validation

- `roadmap-status` — **20/20** features.
- Stage 8 closure: **166** pytest, `ci-check` 5/5.

---

## [1.1.0] - 2026-06-26

### Added

- **Stage 7 — Continual Learning + spec integration (`cl-spec-integration-v1`, `agents-memory-ci-v2`, `cartridge-pack-v2`, `change-impact-v3`, `project-bootstrap-v1`, `roadmap-complete-v2`):**
  - **Memory v2:** `agents-lint`, proposal-only `agents-propose`, guarded `agents-apply`; behavioral vs operational bullet routing (spec vs `AGENTS.md`).
  - **Impact v3:** richer change-impact maps and sync without clobbering curated rows.
  - **Cartridge pack v2** and **project bootstrap:** `hive_planner init` targets a directory **outside** the Hive source tree; bootstrapped projects start with no active feature until set.
  - **Rule seeds** and Cursor rule/hook integration documented in Delta and specs.

### Validation

- `roadmap-status` — **18/18** features.
- Stage 7 closure: `ci-check` 5/5.

---

## [1.0.0] - Stages 1–6 (compiler roadmap)

Core **cartridge compiler** pipeline, change-impact tooling, embedding retrieval, Delta emit, git handoff CI, and cartridge pack emit. Marked complete in [`docs/delta/STAGE_ROADMAP.md`](docs/delta/STAGE_ROADMAP.md).

### Added (by stage)

| Stage | Feature id | What shipped (high level) |
|-------|------------|---------------------------|
| 1 | `cartridge-compiler-v1` | Cartridge compile pipeline v1 |
| 2 | `cartridge-compiler-v2` | Compiler v2 extensions |
| 3 | `change-impact-v1` | Change-impact maps and packets |
| 4A | `cartridge-compiler-v3` | Compiler v3 |
| 4B | `cartridge-translator-v1` | Format translation layer |
| 4C | `agents-memory-ci-v1` | AGENTS.md lint/propose; guarded apply path |
| 4D | `embedding-retrieval-v1` | Embedding search over source library |
| 5A | `cartridge-delta-emit-v1` | Sync Delta holistic/macro/micro into cartridge on emit (`--force-delta` for drafts) |
| 5B | `change-impact-v2` | `impact-sync-maps` merges discovered src/tests into maps |
| 5C | `git-handoff-ci-v1` | `ci-check` — pytest, agents-lint, spec artifacts, map drift, spec-drift |
| 6A | `cartridge-pack-v1` | Full pack emit: research-summary, memory, specseed, source-map |
| 6B | `roadmap-complete-v1` | Stage 1–6 closure artifacts and validation |

### Also in the 1.x line (operator-facing)

- Desktop **Hive Planner** launcher and portable build (`dist/HivePlannerPortable/`).
- **Bug hunt**, **implementation loop**, and **agnostic loop** install via CLI (`py -3.11 -m hive_planner … install`).
- **Hive Planner MCP** (`mcp-serve`) for Cursor Agent MCP wiring.
- **Planning Rosetta Stone** and Delta three-level context model for agent startup.

### Validation

- Post–v1.0.0 bug audit (2026-06-21): stage-by-stage; **103/103** pytest, `ci-check` 5/5.
- `roadmap-status` for Stages 1–6 features through `roadmap-complete-v1`.

---

## Version ↔ stage map (quick reference)

| Version | Stages | `roadmap-status` count |
|---------|--------|-------------------------|
| 1.0.0 | 1–6 | Through `roadmap-complete-v1` |
| 1.1.0 | 7 | 18/18 |
| 1.2.0 | 8 | 20/20 |
| 1.3.0 | 9 | 22/22 |
| 1.4.0 | — | 22/22 plus feature lanes (hive-pager, Voice_Bot, coding loops) |

---

## Contributing to this file

- **Released versions:** copy the GitHub Release body, then expand with spec/Delta acceptance criteria and validation commands.
- **Unreleased:** group commits by feature lane; prefer user-visible outcomes and CLI entry points over commit hashes.
- Do not duplicate vendored upstream changelogs under `vendor/` unless Hive patches materially change behavior.