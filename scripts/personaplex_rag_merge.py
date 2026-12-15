"""Teach the PersonaPlex 7B to read RAG reference frames by a weight merge (PP25 / G289).

PersonaPlex and Moshi-RAG's language model are both fine-tunes of the Moshi 7B.
The skill of reading `streaming_sum` reference frames is in Moshi-RAG's change from the Moshi
it was tuned from (moshika). This script adds that change to PersonaPlex and writes a new q8
checkpoint:

    merged = PersonaPlex + alpha * (Moshi-RAG - base Moshi)

`--base` is the Moshi that Moshi-RAG was tuned from: `kyutai/moshika-pytorch-bf16`. With the
other public Moshi (moshiko) as the base, the change also carries moshika's voice, and the merged
model speaks at a higher pitch (measured, spec PP25).

Only tensors that all three full-precision files hold with the same shape are changed. The rest
(PersonaPlex's second audio stream in the depformer, for one) is copied from the PersonaPlex q8
file byte for byte. The output has the same tensor names, types, shapes and file layout as the
PersonaPlex q8 file, so the same launcher loads it.

Usage:
  py -3.11 scripts/personaplex_rag_merge.py \
      --personaplex-q8 <model.q8.safetensors> --personaplex <model.safetensors> \
      --moshi-rag <moshika-rag model.safetensors> --base <moshika model.safetensors> \
      --out <new directory> [--alpha 1.0]

CPU only. No download. No training. The source files are never written to.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import sys
import time
from pathlib import Path
from typing import Any, Self

DEFAULT_ALPHA = 1.0  # the whole Moshi-RAG change; measured on live calls (spec PP25): 0.75 reads less often
MIN_ALPHA = 0.05
MAX_ALPHA = 1.0
OUT_NAME = "model.q8.safetensors"
RAG_TOKEN_ID = 4  # Moshi-RAG's trigger token. PersonaPlex has none: its text-head row stays as it is.
TEXT_HEAD_KEY = "text_linear.weight"
SCB_SUFFIX = "_scb"
VERIFY_MIN_EQUAL = 0.999  # share of int8 values that must match when the source is re-quantized
VERIFY_MAX_STEP = 1
VERIFY_SAMPLES = 6
MIN_MERGED_TENSORS = 1
_REMOTE_RE = re.compile(r"^(hf|https?|file|s3|gs)://", re.IGNORECASE)
_TRANSFORMER_PROJ_RE = re.compile(r"^(transformer\.layers\.\d+\.self_attn)\.(in|out)_projs\.0\.weight$")
_DEPFORMER_PROJ_RE = re.compile(r"^(depformer\.layers\.\d+\.self_attn)\.(in|out)_projs\.(\d+)\.weight$")


def _torch():
    import torch

    return torch


def _dtype(name: str):
    torch = _torch()
    table = {"BF16": torch.bfloat16, "F32": torch.float32, "F16": torch.float16, "I8": torch.int8}
    if name not in table:
        raise SystemExit(f"Refuse: tensor type {name} is not one this merge handles.")
    return table[name]


def local_file(value: str | Path, *, flag: str) -> Path:
    """An existing local file. Remote addresses are refused: this script never downloads.

    The path is made absolute but a link is not followed, so the name the caller gave is kept.
    """
    text = str(value)
    if _REMOTE_RE.match(text):
        raise SystemExit(f"Refuse remote path for {flag}: {text}. Give a local file.")
    path = Path(os.path.abspath(Path(text).expanduser()))
    if not path.is_file():
        raise SystemExit(f"{flag} file not found: {path}")
    return path


def checked_alpha(value: float) -> float:
    alpha = float(value)
    if not (MIN_ALPHA <= alpha <= MAX_ALPHA):
        raise SystemExit(f"Refuse --alpha {alpha}: use a value from {MIN_ALPHA} to {MAX_ALPHA}.")
    return alpha


def checked_out_dir(out_dir: str | Path, sources: list[Path]) -> Path:
    """The output directory. It may not hold any source file, and may not already hold a merge."""
    out = Path(out_dir).expanduser().resolve()
    for src in sources:
        if src.parent.resolve() == out or src.resolve().parent == out:
            raise SystemExit(f"Refuse --out {out}: it holds the source file {src.name}. Give a new directory.")
    if (out / OUT_NAME).exists():
        raise SystemExit(f"Refuse --out {out}: {OUT_NAME} is already there. Give a new directory.")
    return out


class TensorFile:
    """Plain reads of one safetensors file (no memory map)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.fh = open(self.path, "rb")  # noqa: SIM115 - held open until close()
        try:
            (size,) = struct.unpack("<Q", self.fh.read(8))
            self.header_bytes = self.fh.read(size)
            head = json.loads(self.header_bytes)
        except (struct.error, ValueError) as exc:
            self.fh.close()
            raise SystemExit(f"Not a safetensors file: {self.path} ({exc})") from exc
        head.pop("__metadata__", None)
        self.head: dict[str, dict[str, Any]] = head
        self.data_start = 8 + size

    def close(self) -> None:
        self.fh.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def raw(self, key: str) -> bytes:
        start, end = self.head[key]["data_offsets"]
        self.fh.seek(self.data_start + start)
        data = self.fh.read(end - start)
        if len(data) != end - start:
            raise SystemExit(f"Short read at {key} in {self.path}: {len(data)} of {end - start} bytes.")
        return data

    def tensor(self, key: str):
        torch = _torch()
        info = self.head[key]
        return torch.frombuffer(bytearray(self.raw(key)), dtype=_dtype(info["dtype"])).reshape(info["shape"])


def source_of(q8_key: str) -> tuple[str, int | None]:
    """(full-precision tensor name, slice index or None) for one q8 tensor.

    The q8 file splits each attention projection per codebook step (`in_projs.K`); the
    full-precision files hold one stacked tensor (`in_proj_weight`).
    """
    m = _TRANSFORMER_PROJ_RE.match(q8_key)
    if m:
        return (m.group(1) + (".in_proj_weight" if m.group(2) == "in" else ".out_proj.weight"), None)
    m = _DEPFORMER_PROJ_RE.match(q8_key)
    if m:
        name = m.group(1) + (".in_proj_weight" if m.group(2) == "in" else ".out_proj.weight")
        return (name, int(m.group(3)))
    return (q8_key, None)


def read_source(src: TensorFile, q8_key: str, shape: list[int]):
    """The full-precision tensor behind a q8 tensor of `shape`, or None when `src` does not hold it."""
    name, index = source_of(q8_key)
    info = src.head.get(name)
    if info is None:
        return None
    if index is None:
        return src.tensor(name) if list(info["shape"]) == list(shape) else None
    rows = int(shape[0])
    if list(info["shape"][1:]) != list(shape[1:]) or (index + 1) * rows > int(info["shape"][0]):
        return None
    return src.tensor(name)[index * rows:(index + 1) * rows]


def quant_rows(weight):
    """Row-wise int8 of a weight, as the q8 exporter does it (bitsandbytes `int8_vectorwise_quant`).

    Returns (int8 values, float32 row scales). A row of zeros gets scale 0 and zeros.
    """
    torch = _torch()
    w16 = weight.to(torch.float16)
    stats = w16.abs().amax(dim=1).float()
    safe = torch.where(stats > 0, stats, torch.ones_like(stats))
    values = torch.round(w16.float() * (127.0 / safe.unsqueeze(-1))).to(torch.int8)
    return values, stats


def tensor_bytes(tensor) -> bytes:
    """The raw little-endian bytes of a tensor (numpy has no bfloat16, so view the storage as bytes)."""
    torch = _torch()
    return tensor.contiguous().view(torch.uint8).numpy().tobytes()


def is_quantized(q8: TensorFile, key: str) -> bool:
    return (key + SCB_SUFFIX) in q8.head


def weight_keys(q8: TensorFile) -> list[str]:
    """Every q8 tensor that is a weight of its own (row scales travel with their weight)."""
    return [k for k in q8.head if not (k.endswith(SCB_SUFFIX) and k[: -len(SCB_SUFFIX)] in q8.head)]


def verify_source(q8: TensorFile, personaplex: TensorFile, samples: int = VERIFY_SAMPLES) -> int:
    """Prove `personaplex` is the full-precision source of `q8`: re-quantize samples and compare.

    Refuses when no sample can be read or any sample differs. Returns the number checked.
    """
    torch = _torch()
    keys = [k for k in weight_keys(q8) if is_quantized(q8, k)]
    if not keys:
        raise SystemExit(f"Refuse: {q8.path} holds no int8 weight; it is not a q8 checkpoint.")
    step = max(1, len(keys) // max(1, samples))
    checked = 0
    for key in keys[::step][:samples]:
        src = read_source(personaplex, key, q8.head[key]["shape"])
        if src is None:
            raise SystemExit(f"Refuse: {personaplex.path} has no source tensor for {key}.")
        values, scales = quant_rows(src)
        have = q8.tensor(key)
        diff = (values.to(torch.int16) - have.to(torch.int16)).abs()
        equal = float((diff == 0).float().mean())
        scale_gap = float((scales - q8.tensor(key + SCB_SUFFIX).float()).abs().max())
        if equal < VERIFY_MIN_EQUAL or int(diff.max()) > VERIFY_MAX_STEP or scale_gap > 1e-3:
            raise SystemExit(
                f"Refuse: {personaplex.path.name} is not the source of {q8.path.name} "
                f"({key}: {equal:.4f} of int8 values equal, scale gap {scale_gap:.3g})."
            )
        checked += 1
    return checked


def merged_weight(key: str, shape: list[int], personaplex: TensorFile, rag: TensorFile, base: TensorFile, alpha: float):
    """PersonaPlex + alpha * (Moshi-RAG - base) for one q8 tensor, or None when any side lacks it.

    Returns (float32 weight, size of the added change relative to the PersonaPlex weight).
    """
    w_pp = read_source(personaplex, key, shape)
    if w_pp is None:
        return None
    w_rag = read_source(rag, key, shape)
    if w_rag is None:
        return None
    w_base = read_source(base, key, shape)
    if w_base is None:
        return None
    w_pp, delta = w_pp.float(), w_rag.float() - w_base.float()
    if key == TEXT_HEAD_KEY and delta.shape[0] > RAG_TOKEN_ID:
        delta[RAG_TOKEN_ID] = 0.0
    rel = float(delta.norm() / w_pp.norm().clamp_min(1e-12)) * alpha
    return w_pp + alpha * delta, rel


def require_free_space(out_dir: Path, need: int) -> None:
    probe = out_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free = shutil.disk_usage(probe).free
    if free < need + 1_000_000_000:
        raise SystemExit(f"Refuse: {free / 1e9:.1f} GB free at {probe}; the merge needs {need / 1e9:.1f} GB plus 1 GB.")


def write_merged(
    q8: TensorFile,
    personaplex: TensorFile,
    rag: TensorFile,
    base: TensorFile,
    out_path: Path,
    alpha: float,
    *,
    progress=None,
) -> dict[str, Any]:
    """Write the merged q8 file beside a `.partial` name, then move it into place.

    The header is the PersonaPlex q8 header, byte for byte; each tensor goes to the same offset.
    """
    order = sorted(q8.head, key=lambda k: q8.head[k]["data_offsets"][0])
    part = out_path.with_name(out_path.name + ".partial")
    merged, copied, rels, done = 0, 0, [], set()
    try:
        with open(part, "wb") as fh:
            fh.write(struct.pack("<Q", len(q8.header_bytes)))
            fh.write(q8.header_bytes)

            def put(key: str, data: bytes) -> None:
                start, end = q8.head[key]["data_offsets"]
                if len(data) != end - start:
                    raise SystemExit(f"Merged {key} is {len(data)} bytes; the layout holds {end - start}.")
                fh.seek(q8.data_start + start)
                fh.write(data)
                done.add(key)

            for key in order:
                if key in done:
                    continue
                if key.endswith(SCB_SUFFIX) and key[: -len(SCB_SUFFIX)] in q8.head:
                    continue  # written with its weight
                info = q8.head[key]
                result = merged_weight(key, info["shape"], personaplex, rag, base, alpha)
                if result is None:
                    put(key, q8.raw(key))
                    if is_quantized(q8, key):
                        put(key + SCB_SUFFIX, q8.raw(key + SCB_SUFFIX))
                    copied += 1
                    continue
                weight, rel = result
                rels.append(rel)
                if is_quantized(q8, key):
                    values, scales = quant_rows(weight)
                    put(key, tensor_bytes(values))
                    put(key + SCB_SUFFIX, tensor_bytes(scales.to(_dtype(q8.head[key + SCB_SUFFIX]["dtype"]))))
                else:
                    put(key, tensor_bytes(weight.to(_dtype(info["dtype"]))))
                merged += 1
                if progress is not None:
                    progress(merged)
            missing = [k for k in q8.head if k not in done]
            if missing:
                raise SystemExit(f"{len(missing)} tensors were not written, e.g. {missing[:3]}.")
            fh.flush()
            os.fsync(fh.fileno())
        if merged < MIN_MERGED_TENSORS:
            raise SystemExit("Refuse: the three models share no tensor; these are not fine-tunes of one base.")
        os.replace(part, out_path)
    finally:
        if part.exists():
            part.unlink()
    return {
        "merged": merged,
        "copied": copied,
        "mean_change": (sum(rels) / len(rels)) if rels else 0.0,
        "max_change": max(rels) if rels else 0.0,
    }


def merge_config(alpha: float, sources: dict[str, Path], stats: dict[str, Any]) -> dict[str, Any]:
    return {
        "model_type": "personaplex",
        "version": "7b-v1",
        "moshi_name": OUT_NAME,
        "quantize": True,
        "rag_merge": {
            "formula": "personaplex + alpha * (moshi_rag - base)",
            "alpha": alpha,
            "merged_tensors": stats["merged"],
            "copied_tensors": stats["copied"],
            "mean_change": round(stats["mean_change"], 6),
            "sources": {name: {"path": str(path), "bytes": path.stat().st_size} for name, path in sources.items()},
        },
    }


def run(args: argparse.Namespace) -> Path:
    alpha = checked_alpha(args.alpha)
    sources = {
        "personaplex_q8": local_file(args.personaplex_q8, flag="--personaplex-q8"),
        "personaplex": local_file(args.personaplex, flag="--personaplex"),
        "moshi_rag": local_file(args.moshi_rag, flag="--moshi-rag"),
        "base": local_file(args.base, flag="--base"),
    }
    out_dir = checked_out_dir(args.out, list(sources.values()))
    torch = _torch()
    if args.threads:
        torch.set_num_threads(int(args.threads))
    started = time.monotonic()
    with (
        TensorFile(sources["personaplex_q8"]) as q8,
        TensorFile(sources["personaplex"]) as personaplex,
        TensorFile(sources["moshi_rag"]) as rag,
        TensorFile(sources["base"]) as base,
    ):
        checked = verify_source(q8, personaplex)
        print(f"source check: {checked} sampled tensors of the PersonaPlex file re-quantize to the q8 file", flush=True)
        if args.verify_only:
            return out_dir
        require_free_space(out_dir, sources["personaplex_q8"].stat().st_size)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / OUT_NAME

        def progress(count: int) -> None:
            if count % 64 == 0:
                print(f"merged {count} tensors ({time.monotonic() - started:.0f}s)", flush=True)

        stats = write_merged(q8, personaplex, rag, base, out_path, alpha, progress=progress)
    config = out_dir / "config.json"
    config.write_text(json.dumps(merge_config(alpha, sources, stats), indent=2) + "\n", encoding="utf-8")
    print(
        f"merged {stats['merged']} tensors, copied {stats['copied']}; "
        f"the added change is {stats['mean_change']:.4f} of the weight size on average",
        flush=True,
    )
    print(f"Wrote {out_path} ({out_path.stat().st_size / 1e9:.2f} GB) in {time.monotonic() - started:.0f}s", flush=True)
    print("Use it: set `personaplex_weights` in .hive/voice-bot/config.json to this file.", flush=True)
    return out_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser("personaplex_rag_merge", description=__doc__.split("\n\n")[0])
    parser.add_argument("--personaplex-q8", required=True, help="PersonaPlex q8 checkpoint (layout and copied tensors)")
    parser.add_argument("--personaplex", required=True, help="PersonaPlex full-precision model.safetensors (the q8 file's source)")
    parser.add_argument("--moshi-rag", required=True, help="Moshi-RAG full-precision model.safetensors")
    parser.add_argument("--base", required=True, help="Full-precision model.safetensors of the Moshi that Moshi-RAG was tuned from (moshika)")
    parser.add_argument("--out", required=True, help="New directory for the merged q8 checkpoint")
    parser.add_argument("--alpha", type=float, default=DEFAULT_ALPHA, help=f"Share of the Moshi-RAG change to add (default {DEFAULT_ALPHA})")
    parser.add_argument("--threads", type=int, default=0, help="CPU threads (default: torch's own)")
    parser.add_argument("--verify-only", action="store_true", help="Only check that --personaplex is the source of --personaplex-q8")
    return parser


def main(argv: list[str] | None = None) -> None:
    run(build_parser().parse_args(argv))


if __name__ == "__main__":
    main(sys.argv[1:])
