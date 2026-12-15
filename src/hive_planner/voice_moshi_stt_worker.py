"""Run local speech-to-text in a persistent worker process (launcher-side, no upstream edit).

Why: on the batch-1 path, each STT frame (about 38 ms) and the model step (about 77 ms) run on one
asyncio thread, so a pass takes about 150 ms against an 80 ms frame budget. The worker moves STT
onto its own process and CUDA context. The channel's recv loop only enqueues audio.

Off by default. The launcher turns it on only when `HIVE_STT_WORKER=1`.

Shape:
- Main process: `SttWorkerClient` replaces `LocalSpeechToText` in `moshi.inference_utils.channel`.
  It has the same surface the channel uses: `start_up`, `send_audio`, `flush`, `shutdown`, and
  async iteration. Audio goes to the worker queue. Words and VAD values come back on a reader
  thread and are handed to the event loop.
- Worker process: `worker_entry` loads its own Mimi and STT model, then runs
  `run_worker_loop`. It calls the upstream `LocalSpeechToText` unchanged.

The worker builds its own Mimi from the same checkpoint paths the server uses. The channel already
gives each session a private Mimi copy, so STT never shared state with the batch model.

Limits: one session at a time (slot limit 1). The worker's STT is built once at launch and reused.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing as mp
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

logger = logging.getLogger(__name__)

ENV_FLAG = "HIVE_STT_WORKER"
READY_TIMEOUT_S = 240.0

_AUDIO = "audio"
_START = "start"
_STOP = "stop"
_QUIT = "quit"
_READY = "ready"
_WORD = "word"
_VAD = "vad"
_ERROR = "error"


def stt_worker_enabled(env: Any = None) -> bool:
    """True only when `HIVE_STT_WORKER` is exactly `1`. Any other value keeps the in-process STT."""
    source = os.environ if env is None else env
    return str(source.get(ENV_FLAG, "")).strip() == "1"


ENV_NO_GRAPH = "HIVE_STT_NO_GRAPH"


def stt_no_graph_enabled(env: Any = None) -> bool:
    """True only when `HIVE_STT_NO_GRAPH` is exactly `1`. Turns CUDA graphs off in the worker process only."""
    source = os.environ if env is None else env
    return str(source.get(ENV_NO_GRAPH, "")).strip() == "1"


ENV_INT8 = "HIVE_STT_INT8"


def stt_int8_enabled(env: Any = None) -> bool:
    """True only when `HIVE_STT_INT8` is exactly `1`. Only the worker's STT LM is quantized (2026-11-19)."""
    source = os.environ if env is None else env
    return str(source.get(ENV_INT8, "")).strip() == "1"


ENV_DEVICE = "HIVE_STT_DEVICE"


def stt_device_override(env: Any = None) -> str | None:
    """Return the STT device named by `HIVE_STT_DEVICE`, or None to keep the Moshi device.

    Accepts `cpu` or `cuda:<index>` (2026-11-19 GPU1 split). Anything else is ignored.
    CPU mode runs Mimi and the STT LM in float32 and skips int8, because bitsandbytes is CUDA-only.
    """
    source = os.environ if env is None else env
    value = str(source.get(ENV_DEVICE, "")).strip().lower()
    if value == "cpu" or re.fullmatch(r"cuda:\d+", value):
        return value
    return None


def stt_cpu_enabled(env: Any = None) -> bool:
    """True only when the STT override is `cpu`."""
    return stt_device_override(env) == "cpu"


def wrap_stt_get_moshi(orig_get_moshi: Callable[..., Any], int8: bool, quantize: Callable[[Any], Any] | None = None) -> Callable[..., Any]:
    """Wrap `CheckpointInfo.get_moshi` for the worker's STT LM.

    When `int8` is False the wrapper passes through unchanged. When True it loads the LM in fp16
    (moshi's QLinear path needs fp16 activations and KV cache) and then swaps Linear layers for
    bitsandbytes int8 QLinear. The 2026-11-19 benchmark measured this at 1.27x on one STT step.
    """
    if not int8:
        return orig_get_moshi

    def get_moshi(self: Any, *args: Any, **kwargs: Any) -> Any:
        import torch

        kwargs = dict(kwargs)
        kwargs["dtype"] = torch.float16
        lm = orig_get_moshi(self, *args, **kwargs)
        if quantize is None:
            from moshi.utils.quantize import replace_linear_with_qlinear

            replace_linear_with_qlinear(lm)
        else:
            quantize(lm)
        return lm

    return get_moshi


# ---------------------------------------------------------------------------
# Worker side (runs in the worker process, or on a thread in tests)
# ---------------------------------------------------------------------------


async def _pump_words(stt: Any, out_q: Any, plain: bool = False) -> None:
    """Forward every word the STT yields to the main process, in order.

    `plain` sends only the word's text as a `str`. A main process on another `moshi` tree
    (PersonaPlex_migrate PP24) cannot unpickle the upstream message class.
    """
    async for msg in stt:
        if not plain:
            out_q.put((_WORD, msg))
            continue
        text = getattr(msg, "text", None)
        if isinstance(text, str) and text:
            out_q.put((_WORD, text))


async def run_worker_loop(
    in_q: Any,
    out_q: Any,
    make_stt: Callable[[Callable[[float], None]], Any],
    plain_words: bool = False,
) -> None:
    """Consume commands from `in_q` and drive one STT object.

    `in_q.get` and `out_q.put` are blocking calls (`queue.Queue` or `multiprocessing.Queue`).
    `make_stt(vad_callback)` builds the STT object once. Errors are reported on `out_q` and the
    loop keeps running, so one bad frame does not kill the worker. `plain_words`: see `_pump_words`.
    """
    loop = asyncio.get_running_loop()
    stt = make_stt(lambda value: out_q.put((_VAD, float(value))))
    out_q.put((_READY, None))
    pump: asyncio.Future | None = None

    while True:
        kind, payload = await loop.run_in_executor(None, in_q.get)
        if kind == _QUIT:
            break
        try:
            if kind == _START:
                await stt.start_up()
                pump = asyncio.ensure_future(_pump_words(stt, out_q, plain_words))
            elif kind == _AUDIO:
                await stt.send_audio(payload)
            elif kind == _STOP:
                await stt.shutdown()
                if pump is not None:
                    try:
                        await asyncio.wait_for(pump, timeout=5.0)
                    except asyncio.TimeoutError:
                        pump.cancel()
                    pump = None
        except Exception as exc:  # report, keep serving
            out_q.put((_ERROR, repr(exc)))

    if pump is not None:
        pump.cancel()


# ---------------------------------------------------------------------------
# Main-process side
# ---------------------------------------------------------------------------


class WorkerHandle:
    """Owns the two queues and one reader thread that routes worker messages to the active session."""

    def __init__(self, in_q: Any, out_q: Any) -> None:
        self.in_q = in_q
        self.out_q = out_q
        self._lock = threading.Lock()
        self._sink: tuple[asyncio.AbstractEventLoop, SttWorkerClient] | None = None
        self._ready = threading.Event()
        self._reader = threading.Thread(target=self._read_forever, name="stt-worker-reader", daemon=True)
        self._reader.start()

    def wait_ready(self, timeout: float = READY_TIMEOUT_S) -> bool:
        return self._ready.wait(timeout)

    def attach(self, loop: asyncio.AbstractEventLoop, client: "SttWorkerClient") -> None:
        with self._lock:
            self._sink = (loop, client)

    def detach(self, client: "SttWorkerClient") -> None:
        with self._lock:
            if self._sink is not None and self._sink[1] is client:
                self._sink = None

    def _read_forever(self) -> None:
        while True:
            kind, payload = self.out_q.get()
            if kind == _READY:
                self._ready.set()
                continue
            with self._lock:
                sink = self._sink
            if sink is None:
                continue
            loop, client = sink
            try:
                loop.call_soon_threadsafe(client._dispatch, kind, payload)
            except RuntimeError:  # loop already closed
                continue


class SttWorkerClient:
    """Drop-in for `LocalSpeechToText` as the channel uses it. The worker owns the model.

    `mimi` is accepted for signature compatibility and ignored: the worker loads its own copy.
    """

    def __init__(self, mimi: Any = None, vad_callback: Callable[[float], None] | None = None, *, handle: WorkerHandle) -> None:
        self._handle = handle
        self.vad_callback = vad_callback
        self.sent_samples = 0
        self._out_queue: asyncio.Queue | None = None
        self._active = False
        self.shutdown_complete = asyncio.Event()
        self.shutdown_complete.set()

    async def start_up(self) -> None:
        self.shutdown_complete.clear()
        self._out_queue = asyncio.Queue()
        self.sent_samples = 0
        self._active = True
        self._handle.attach(asyncio.get_running_loop(), self)
        self._handle.in_q.put((_START, None))

    async def send_audio(self, audio: np.ndarray) -> None:
        if audio.ndim != 1:
            raise ValueError(f"Expected 1D array, got {audio.shape=}")
        if audio.dtype != np.float32:
            raise ValueError(f"Expected float32 array, got {audio.dtype=}")
        self.sent_samples += len(audio)
        self._handle.in_q.put((_AUDIO, audio.copy()))

    async def flush(self) -> None:
        return  # matches upstream LocalSpeechToText.flush, which is a no-op

    async def shutdown(self) -> None:
        if self._active:
            self._handle.in_q.put((_STOP, None))
            self._active = False
        self._handle.detach(self)
        if self._out_queue is not None:
            self._out_queue.put_nowait(None)
        self.shutdown_complete.set()

    async def __aiter__(self):  # noqa: D401 - async iterator, like upstream
        while True:
            if self._out_queue is None:
                break
            msg = await self._out_queue.get()
            if msg is None:
                break
            yield msg

    def _dispatch(self, kind: str, payload: Any) -> None:
        """Runs on the event loop (scheduled by the reader thread)."""
        if kind == _WORD:
            if self._out_queue is not None:
                self._out_queue.put_nowait(payload)
        elif kind == _VAD:
            if self.vad_callback is not None:
                self.vad_callback(payload)
        elif kind == _ERROR:
            logger.error("stt worker error: %s", payload)


def install_stt_worker(channel_module: Any, handle: WorkerHandle) -> Callable[..., SttWorkerClient]:
    """Point `channel_module.LocalSpeechToText` at the worker proxy. Returns the factory it installed."""

    def factory(mimi: Any = None, vad_callback: Callable[[float], None] | None = None, **_: Any) -> SttWorkerClient:
        return SttWorkerClient(mimi=mimi, vad_callback=vad_callback, handle=handle)

    channel_module.LocalSpeechToText = factory
    channel_module._hive_stt_worker = handle
    return factory


# ---------------------------------------------------------------------------
# Process start and the real model build (only runs in the worker process)
# ---------------------------------------------------------------------------


def start_stt_worker(spec: dict[str, Any], ready_timeout: float = READY_TIMEOUT_S) -> WorkerHandle:
    """Spawn the worker process, wait until its model is loaded, and return the main-side handle."""
    ctx = mp.get_context("spawn")
    in_q = ctx.Queue()
    out_q = ctx.Queue()
    proc = ctx.Process(target=worker_entry, args=(in_q, out_q, spec), name="hive-stt-worker", daemon=True)
    proc.start()
    handle = WorkerHandle(in_q, out_q)
    wait_worker_ready(handle, proc, ready_timeout)
    handle._process = proc  # type: ignore[attr-defined]
    return handle


READY_POLL_S = 0.5


def wait_worker_ready(
    handle: WorkerHandle,
    proc: Any,
    ready_timeout: float = READY_TIMEOUT_S,
    poll_s: float = READY_POLL_S,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Return once the worker reports ready. Raise at once if it died, or after `ready_timeout`.

    A worker that fails while loading (bad device, missing model) never reports ready. Waiting the
    whole timeout for it held the speech child's start for minutes (PersonaPlex_migrate PP24).
    """
    deadline = clock() + ready_timeout
    while not handle.wait_ready(poll_s):
        if not proc.is_alive():
            raise RuntimeError(f"stt worker exited while loading (exit code {proc.exitcode})")
        if clock() >= deadline:
            proc.terminate()
            raise RuntimeError(f"stt worker not ready after {ready_timeout:.0f}s")


PARENT_WATCH_INTERVAL_S = 1.0


def start_parent_watchdog(
    parent_alive: Callable[[], bool],
    on_orphan: Callable[[], None],
    interval_s: float = PARENT_WATCH_INTERVAL_S,
) -> threading.Thread:
    """Call `on_orphan` once after `parent_alive()` turns False. Runs on a daemon thread (R42).

    Windows `TerminateProcess` on the q8 server skips its cleanup, so a daemon STT worker used
    to outlive it and keep its RAM.
    """

    def _watch() -> None:
        while parent_alive():
            time.sleep(interval_s)
        on_orphan()

    thread = threading.Thread(target=_watch, name="stt-parent-watch", daemon=True)
    thread.start()
    return thread


def install_parent_guard() -> threading.Thread | None:
    """Exit this process with `os._exit(0)` once its multiprocessing parent is gone (R42).

    Returns None when the process has no multiprocessing parent (not a spawned child).
    """
    parent = mp.parent_process()
    if parent is None:
        return None
    return start_parent_watchdog(parent.is_alive, lambda: os._exit(0))


def use_moshi_tree(root: str, modules: Any = None, path: list[str] | None = None) -> None:
    """Make `import moshi` in this process resolve to the tree at `root` (PersonaPlex_migrate PP24).

    A spawned worker starts with its parent's `sys.path`. The PersonaPlex speech child runs on its
    working copy, which has no `stt/`; the worker needs the Moshi-RAG tree. Putting `root` first
    selects it. Refuses when `moshi` is already imported: two trees in one process is the mix PP7 bans.
    """
    mods = sys.modules if modules is None else modules
    if any(name == "moshi" or name.startswith("moshi.") for name in list(mods)):
        raise RuntimeError("moshi is already imported; the STT worker cannot switch its source tree")
    if not (Path(root) / "moshi" / "stt" / "local_stt.py").is_file():
        raise RuntimeError(f"no moshi/stt/local_stt.py under {root}")
    target = sys.path if path is None else path
    while root in target:
        target.remove(root)
    target.insert(0, root)


def pin_worker_to_card(device: str, environ: Any = None, modules: Any = None) -> str:
    """Make `cuda:N` this process's only card and return the device name to use there (`cuda:0`).

    CUDA graph capture fails on a second visible card ("operation not permitted when stream is
    capturing"), and without graphs one STT frame took 302 to 324 ms against an 80 ms frame
    (measured 2026-12-12, PersonaPlex_migrate PP24). As the only visible card, graphs work.
    Must run before CUDA starts in this process; if it already has, `device` is returned unchanged.
    N counts in the inherited `CUDA_VISIBLE_DEVICES` list when that list is long enough,
    otherwise it is the card's own index (the encoder child reads `--cuda-device` the same way).
    """
    env = os.environ if environ is None else environ
    match = re.fullmatch(r"cuda:(\d+)", str(device).strip().lower())
    if match is None:
        return device
    torch_mod = (sys.modules if modules is None else modules).get("torch")
    if torch_mod is not None and torch_mod.cuda.is_initialized():
        logger.warning("STT worker: CUDA already started, cannot pin to %s", device)
        return device
    index = int(match.group(1))
    visible = [entry.strip() for entry in str(env.get("CUDA_VISIBLE_DEVICES", "")).split(",") if entry.strip()]
    env["CUDA_VISIBLE_DEVICES"] = visible[index] if index < len(visible) else str(index)
    if not str(env.get("CUDA_DEVICE_ORDER", "")).strip():
        env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    return "cuda:0"


def worker_entry(in_q: Any, out_q: Any, spec: dict[str, Any]) -> None:
    """Spawned-process entry point. Must stay importable at module top level.

    Optional spec keys (PersonaPlex_migrate PP24): `moshi_path` selects the `moshi` tree this
    process imports; `plain_words` sends words to the main process as `str`; `pin_device` makes
    the STT card this process's only card (see `pin_worker_to_card`).
    """
    install_parent_guard()  # R42: do not outlive the q8 server, even if it is force-killed
    stt_device = stt_device_override() or spec["device"]
    if spec.get("pin_device"):
        stt_device = pin_worker_to_card(stt_device)  # before torch can start CUDA
    import safetensors.torch as st

    scripts_dir = str(spec["scripts_dir"])
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    moshi_path = str(spec.get("moshi_path") or "").strip()
    if moshi_path:
        use_moshi_tree(moshi_path)  # before anything below imports moshi
    import moshi_q8_server as q8  # the launcher's loader patches live there

    if stt_no_graph_enabled():
        import moshi.utils.compile as _mc

        _mc._disable_cuda_graph = True  # worker process only; default off (2026-11-19 A/B)

    torch, _ = q8._torch_dtypes()
    q8.enable_cuda_tf32(torch)
    st.load_file = q8.stream_load  # must run before moshi is imported

    from moshi.models import loaders
    from moshi.stt.local_stt import LocalSpeechToText

    q8.apply_fast_stt_shutdown(LocalSpeechToText)

    def _frozen(model: Any) -> Any:
        model.eval()
        for param in model.parameters():
            param.requires_grad_(False)
        return model

    # LocalSpeechToText loads its own LM through get_moshi. Freeze it the same way the launcher does.
    orig_moshi = loaders.CheckpointInfo.get_moshi
    on_cpu = stt_device == "cpu"
    # int8 is CUDA-only (bitsandbytes), so CPU mode always loads the STT LM unquantized.
    use_int8 = stt_int8_enabled() and not on_cpu
    stt_moshi = wrap_stt_get_moshi(orig_moshi, int8=use_int8)
    loaders.CheckpointInfo.get_moshi = lambda self, *a, **k: _frozen(stt_moshi(self, *a, **k))
    if use_int8:
        logger.info("STT LM loads in int8 (HIVE_STT_INT8=1)")
    stt_dtype = torch.float32 if on_cpu else torch.bfloat16
    logger.info("STT worker device=%s dtype=%s int8=%s", stt_device, stt_dtype, use_int8)

    def build(vad_callback: Callable[[float], None]) -> Any:
        info = loaders.CheckpointInfo.from_hf_repo(
            spec.get("hf_repo") or loaders.DEFAULT_RAG_REPO,
            spec["q8"],
            spec["mimi"],
            spec["tokenizer"],
            lora_weights=None,
            config_path=spec.get("config") or None,
        )
        mimi = info.get_mimi(device=stt_device)
        mimi.eval()
        for param in mimi.parameters():
            param.requires_grad_(False)
        return LocalSpeechToText(mimi=mimi, device=stt_device, vad_callback=vad_callback, dtype=stt_dtype)

    asyncio.run(run_worker_loop(in_q, out_q, build, plain_words=bool(spec.get("plain_words"))))
