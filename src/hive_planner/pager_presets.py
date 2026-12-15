"""Preset cartridges for the pager (R139): Markdown files that say how agents are to work together, sent by the person.

A preset is uploaded into ``.hive/pager/presets/``. Sending it pages the chosen agent or cluster as the person,
and keeps a copy of what each recipient was sent, for an agent that has no memory between pages (the local
model adapter reads it on every page).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from hive_planner import pager

SOURCE_SUFFIXES = (".md", ".markdown", ".txt")
PRESET_CAP_BYTES = 64 * 1024
# cartridges that come with Hive: every repo lists them; a repo's own file of the same name is used instead
TEMPLATES = Path(__file__).with_name("preset_templates")


def _folder(root: Path) -> Path:
    return pager.store_paths(root)["store"] / "presets"


def _active_file(root: Path, slot: str) -> Path:
    return _folder(root) / "active" / f"{pager._check_slot_name(slot)}.json"


def path_of(root: Path, name: str) -> Path:
    return _folder(root) / f"{pager._check_slot_name(name)}.md"


def slug(text: str) -> str:
    """A preset name from a file name: the same letters an agent's name may use."""
    name = re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")
    name = re.sub(r"^[^a-z]+", "", name)[:32].rstrip("-_")
    return name or "preset"


def _template(name: str) -> Path:
    return TEMPLATES / f"{pager._check_slot_name(name)}.md"


def comes_with_hive(name: str) -> bool:
    return _template(name).is_file()


def _stems(folder: Path) -> set[str]:
    # a file put here by hand under a name the commands refuse would be listed and never usable
    return {p.stem for p in folder.glob("*.md") if pager._SLOT_RE.match(p.stem)} if folder.is_dir() else set()


def names(root: Path) -> list[str]:
    return sorted(_stems(_folder(root)) | _stems(TEMPLATES))


def read(root: Path, name: str) -> str:
    for path in (path_of(root, name), _template(name)):
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
    raise pager.PagerError(f"no preset {name!r}; upload it first")


def add(root: Path, source: str | Path, name: str | None = None, *, replace: bool = False) -> str:
    """Copy a Markdown file into the project's presets. A cartridge of that name is replaced only when asked:
    different files can make the same name."""
    source = Path(source)
    if source.suffix.lower() not in SOURCE_SUFFIXES:
        raise pager.PagerError(f"a preset is a Markdown file ({', '.join(SOURCE_SUFFIXES)}), not {source.name!r}")
    try:
        with open(source, "rb") as fh:
            data = fh.read(PRESET_CAP_BYTES + 1)
    except OSError as exc:
        raise pager.PagerError(f"cannot read {source.name}: {exc.strerror or exc}") from exc
    if len(data) > PRESET_CAP_BYTES:
        raise pager.PagerError(f"{source.name} is larger than {PRESET_CAP_BYTES // 1024} KB")
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n").strip()
    except UnicodeDecodeError as exc:
        raise pager.PagerError(f"{source.name} is not UTF-8 text") from exc
    if not text:
        raise pager.PagerError(f"{source.name} is empty")
    if chr(0) in text:
        raise pager.PagerError(f"{source.name} is not a text file")
    name = name or slug(source.stem)
    target = path_of(root, name)
    if not replace and target.is_file() and target.read_text(encoding="utf-8") != text + "\n":
        raise pager.PagerError(f"there is already a preset cartridge {name!r}; replace it or choose another name")
    pager.ensure_store(root)
    pager._write_small(target, text + "\n", keep_same=True)  # replaced whole; unchanged text is never rewritten in place
    return name


def remove(root: Path, name: str) -> list[str]:
    """Delete a preset, and stop applying it to every agent it was sent to. Returns those agents. One that comes
    with Hive stays listed: only the repo's own copy of that name, if any, is deleted."""
    path = path_of(root, name)
    if not path.is_file() and not _template(name).is_file():
        raise pager.PagerError(f"no preset {name!r}")
    path.unlink(missing_ok=True)
    cleared = []
    for file in sorted((_folder(root) / "active").glob("*.json")):
        if (_load(file) or {}).get("name") == name:
            file.unlink()
            cleared.append(file.stem)
    return cleared


def _load(file: Path) -> dict | None:
    for _ in range(20):  # a rewrite in progress: Windows denies the read, or it sees the file half written
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            time.sleep(0.01)
            continue
        return data if isinstance(data, dict) else None
    return None


def active_for(root: Path, slot: str) -> str:
    """The preset text `slot` was last sent, or ''."""
    text = (_load(_active_file(root, slot)) or {}).get("text")
    return text if isinstance(text, str) else ""


def clear(root: Path, slot: str) -> None:
    _active_file(root, slot).unlink(missing_ok=True)


def _page_body(root: Path, name: str, text: str, cap: int) -> str:
    head = f"Preset {name!r} from the person: work this way from now on, until another preset replaces it."
    body = f"{head}\n\n{text}"
    if len(body.encode("utf-8")) <= cap:
        return body
    path = path_of(root, name)
    if not path.is_file():  # one that comes with Hive: put it inside the project, where an agent can read it
        path = _folder(root) / "builtin" / path.name
        pager.ensure_store(root)
        if not pager._holds(path, text + "\n"):  # an agent may be reading the copy from an earlier send
            pager._write_small(path, text + "\n", keep_same=True)
    return f"{head}\n\nIt is too long for one page. Read the whole file before going on: {path.resolve()}"


def send(root: Path, name: str, target: str) -> dict:
    """Page a preset to an agent or a cluster, as the person. Returns who got it and who was skipped, and why."""
    text = read(root, name).strip()
    config = pager.load_config(root)
    person = {"trust": "human", "operator_confirm": True}
    cluster, slot = target in config["clusters"], None
    if not cluster:  # a target that cannot be sent to is refused before anything is written
        slot = pager.resolve_slot(config, target)
        if slot in pager.RESERVED:
            raise pager.PagerError(f"{slot!r} is a reserved slot; choose an agent or a cluster")
    body = _page_body(root, name, text, config["timing"]["body_cap_bytes"])
    if cluster:
        from hive_planner import pager_clusters

        result = pager_clusters.page_cluster(root, target, pager.OPERATOR_SLOT, body, **person)
        got = [r["to"] for r in result["records"]]
        skipped = result["skipped"]
    else:
        got, skipped = [pager.page(root, slot, pager.OPERATOR_SLOT, body, **person)["to"]], []
    for slot in got:
        pager._write_small(_active_file(root, slot), json.dumps({"name": name, "text": text}))
    return {"preset": name, "sent_to": got, "skipped": skipped}


def eject(root: Path, name: str, destination: str | Path, *, replace: bool = False) -> dict:
    """Save the cartridge as a file to carry to another repo, then take it out of this one. Nothing is removed
    unless the copy was written."""
    text = read(root, name)
    target = Path(destination)
    if target.is_dir():
        target = target / f"{name}.md"
    if target.suffix.lower() not in SOURCE_SUFFIXES:
        raise pager.PagerError(f"save the cartridge as a Markdown file ({', '.join(SOURCE_SUFFIXES)})")
    if target.resolve().is_relative_to(_folder(root).resolve()):
        raise pager.PagerError("choose a folder outside this repo's cartridge store")
    try:
        if not replace and target.exists() and target.read_text(encoding="utf-8") != text:
            raise pager.PagerError(f"{target.name} already exists there; choose another name")
        target.write_text(text, encoding="utf-8", newline="\n")
    except (OSError, UnicodeError) as exc:
        raise pager.PagerError(f"cannot save {target.name}: {getattr(exc, 'strerror', None) or exc}") from exc
    return {"ejected": name, "saved_to": str(target.resolve()), "cleared": remove(root, name)}


def loaded(root: Path) -> dict[str, str]:
    """Which cartridge each agent was last sent: {slot: name}."""
    found = {}
    for file in sorted((_folder(root) / "active").glob("*.json")):
        name = (_load(file) or {}).get("name")
        if isinstance(name, str):
            found[file.stem] = name
    return found


def select(root: Path, name: str) -> None:
    """Remember the cartridge picked in this repo."""
    pager._write_small(_folder(root) / "selected.txt", name)


def selected(root: Path) -> str:
    """The cartridge picked last, if it is still here, else the repo's first, else the one that comes with Hive."""
    have = names(root)
    try:
        last = (_folder(root) / "selected.txt").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        last = ""
    if last in have:
        return last
    own = sorted(_stems(_folder(root)))
    return (own or have or [""])[0]


def command(root: Path, action: str, *, name: str | None = None, target: str | None = None,
            file: str | None = None, replace: bool = False, operator_confirm: bool = False) -> dict:
    """The `preset` command. Sending speaks as the person and ejecting deletes, so both need their yes."""
    if action == "list":
        return {"presets": names(root), "loaded": loaded(root)}
    if action == "load":
        loaded_as = add(root, file or "", name, replace=replace)
        select(root, loaded_as)
        return {"loaded_cartridge": loaded_as}
    if not operator_confirm or pager.unattended():
        raise pager.PagerError(f"permission needed: `preset {action}` acts for the person. Ask them, and only after "
                               "they say yes run it with --operator-confirm")
    if action == "send":
        return send(root, name or "", target or "")
    return eject(root, name or "", file or "", replace=replace)
