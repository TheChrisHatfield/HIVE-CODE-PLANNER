"""When the voice models may hold the graphics cards (Voice_Bot R58).

Two operator choices, and one check before a cold load:

* `keep_voice_ready` — load at app start (off: load on the first mic press);
* `idle_unload_s` — unload this many seconds after the mic goes off (0: never);
* `shortfall_before_load` — name the card that lacks room, instead of loading over other work.

The choices are kept in `.hive/voice-bot/runtime.json`, not in `config.json`: an older portable
build refuses a config key it does not know.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from hive_planner.hidden_process import hidden_process_kwargs

PREFS_NAME = "runtime.json"
# The cards must be free within 30 s of the mic going off; the rest of that time is for stopping.
DEFAULT_IDLE_UNLOAD_S = 20

# MiB each part needs on its card, from nvidia-smi on a Tesla T10 (2026-12-13), rounded.
SPEECH_MIB = 10800
STT_MIB = 1700
ENCODER_MIB = 3600
ENCODER_FP16_MIB = 6200
WRITER_MIB = 1800

# The words for the last `gpu_memory_busy` refusal, for the panel notice.
LAST_SHORTFALL: str | None = None


@dataclass(frozen=True)
class RuntimePrefs:
    keep_voice_ready: bool = False
    idle_unload_s: int = DEFAULT_IDLE_UNLOAD_S


def prefs_path(root: Path) -> Path:
    return Path(root) / ".hive" / "voice-bot" / PREFS_NAME


def load_prefs(root: Path | None) -> RuntimePrefs:
    """Defaults when there is no project, no file, or a file that cannot be read."""
    if root is None:
        return RuntimePrefs()
    try:
        data = json.loads(prefs_path(root).read_text(encoding="utf-8-sig"))
        # The old `idle_unload_min` key is not read: its saved values are all far past the 30 s limit.
        seconds = data.get("idle_unload_s", DEFAULT_IDLE_UNLOAD_S)
        if type(seconds) is not int or seconds < 0:
            seconds = DEFAULT_IDLE_UNLOAD_S
        return RuntimePrefs(keep_voice_ready=data.get("keep_voice_ready") is True, idle_unload_s=seconds)
    except (OSError, ValueError, AttributeError):
        return RuntimePrefs()


def save_prefs(root: Path, prefs: RuntimePrefs) -> None:
    path = prefs_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(prefs), indent=2) + "\n", encoding="utf-8")


def free_mib(*, run: Callable[..., Any] = subprocess.run) -> dict[int, int]:
    """Free memory per card. Empty when `nvidia-smi` cannot answer (nothing is refused then)."""
    try:
        result = run(
            ["nvidia-smi", "--query-gpu=index,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            **hidden_process_kwargs(),
        )
        if result.returncode != 0:
            return {}
        rows = (line.split(",") for line in result.stdout.splitlines() if "," in line)
        return {int(index): int(free) for index, free in rows}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def shortfall(wanted: list[tuple[str, int, int]], free: dict[int, int]) -> str | None:
    """`wanted` is (part, card, MiB). The first card that cannot take its parts, in words; else None."""
    for card in sorted({card for _part, card, _mib in wanted}):
        if card not in free:
            continue
        parts = [(part, mib) for part, c, mib in wanted if c == card]
        need = sum(mib for _part, mib in parts)
        if need > free[card]:
            names = ", ".join(part for part, _mib in parts)
            return (
                f"GPU {card} has {free[card] / 1024:.1f} GB free and {names} need about {need / 1024:.1f} GB. "
                "Close the program using that card, then press the mic again."
            )
    return None


def _cuda_index(text: str, default: int) -> int:
    head, _, tail = str(text or "").strip().partition(":")
    return int(tail) if head == "cuda" and tail.isdigit() else default


def shortfall_before_load(config: Any) -> str | None:
    """Check the cards before a cold PersonaPlex load. Parts that already answer are not counted."""
    from hive_planner import voice_moshi_server as vms

    if vms.SERVER.running:
        return None  # Hive's own speech server is loading: the memory in use is its own

    env = vms.moshi_child_env(os.environ, config)
    speech_card = getattr(config, "gpu_index", None)
    speech_card = 0 if speech_card is None else int(speech_card)
    helper = vms.encoder_cuda_device_for_spawn(config, env)
    helper = 1 if helper is None else int(helper)

    wanted = [("speech", speech_card, SPEECH_MIB)]
    wanted.append(("speech-to-text", _cuda_index(env.get("HIVE_STT_DEVICE", ""), helper), STT_MIB))
    if getattr(config, "encoder_autostart", True) and not (vms.ENCODER.running or vms.reference_encoder_reachable(env)):
        fp16 = str(env.get("HIVE_ENCODER_INT8", os.environ.get("HIVE_ENCODER_INT8", "1"))).strip() == "0"
        wanted.append(("the reference encoder", helper, ENCODER_FP16_MIB if fp16 else ENCODER_MIB))
    if getattr(config, "llm_autostart", True) and not (vms.LLM.running or vms.rag_llm_reachable(env)):
        wanted.append(("the reference writer", helper, WRITER_MIB))
    return shortfall(wanted, free_mib())
