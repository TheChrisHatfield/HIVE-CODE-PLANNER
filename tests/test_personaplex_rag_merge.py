"""PP25: weight merge that lets the PersonaPlex 7B read RAG reference frames. Tiny files, CPU only."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

torch = pytest.importorskip("torch")
st = pytest.importorskip("safetensors.torch")

DIM = 8
DEP = 4
STEPS_PP = 4  # PersonaPlex depformer steps (both audio streams)
STEPS_RAG = 2  # Moshi-RAG / base depformer steps (the model's own stream)
ROWS_IN = 6  # rows of one depformer in-projection slice
TEXT_ROWS = 7


def _load_script():
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "personaplex_rag_merge.py"
    spec = importlib.util.spec_from_file_location("personaplex_rag_merge", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _full_precision(seed: int, steps: int) -> dict:
    gen = torch.Generator().manual_seed(seed)

    def rand(*shape):
        return torch.randn(*shape, generator=gen).to(torch.bfloat16)

    out = {
        "transformer.layers.0.self_attn.in_proj_weight": rand(3 * DIM, DIM),
        "transformer.layers.0.self_attn.out_proj.weight": rand(DIM, DIM),
        "transformer.layers.0.gating.linear_in.weight": rand(2 * DIM, DIM),
        "transformer.layers.0.norm1.alpha": rand(1, 1, DIM),
        "depformer.layers.0.self_attn.in_proj_weight": rand(steps * ROWS_IN, DEP),
        "depformer.layers.0.self_attn.out_proj.weight": rand(steps * DEP, DEP),
        "emb.0.weight": rand(5, DIM),
        "text_emb.weight": rand(TEXT_ROWS + 1, DIM),
        "text_linear.weight": rand(TEXT_ROWS, DIM),
    }
    for k in range(steps):
        out[f"depformer.layers.0.gating.{k}.linear_in.weight"] = rand(2 * DEP, DEP)
        out[f"linears.{k}.weight"] = rand(5, DEP)
    return out


def _q8_from(mod, full: dict, steps: int) -> dict:
    """What the q8 exporter writes for `full`: split projections, int8 weights with row scales."""
    out = {}

    def put(key, weight):
        values, scales = mod.quant_rows(weight)
        out[key], out[key + "_scb"] = values, scales

    put("transformer.layers.0.self_attn.in_projs.0.weight", full["transformer.layers.0.self_attn.in_proj_weight"])
    put("transformer.layers.0.self_attn.out_projs.0.weight", full["transformer.layers.0.self_attn.out_proj.weight"])
    put("transformer.layers.0.gating.linear_in.weight", full["transformer.layers.0.gating.linear_in.weight"])
    out["transformer.layers.0.norm1.alpha"] = full["transformer.layers.0.norm1.alpha"]
    stacked_in = full["depformer.layers.0.self_attn.in_proj_weight"]
    stacked_out = full["depformer.layers.0.self_attn.out_proj.weight"]
    for k in range(steps):
        put(f"depformer.layers.0.self_attn.in_projs.{k}.weight", stacked_in[k * ROWS_IN:(k + 1) * ROWS_IN])
        put(f"depformer.layers.0.self_attn.out_projs.{k}.weight", stacked_out[k * DEP:(k + 1) * DEP])
        put(f"depformer.layers.0.gating.{k}.linear_in.weight", full[f"depformer.layers.0.gating.{k}.linear_in.weight"])
        put(f"linears.{k}.weight", full[f"linears.{k}.weight"])
    out["emb.0.weight"] = full["emb.0.weight"]
    out["text_emb.weight"] = full["text_emb.weight"]
    put("text_linear.weight", full["text_linear.weight"])
    return out


@pytest.fixture()
def files(tmp_path: Path):
    mod = _load_script()
    personaplex = _full_precision(1, STEPS_PP)
    base = _full_precision(2, STEPS_RAG)
    change = _full_precision(3, STEPS_RAG)
    rag = {k: (base[k].float() + 0.25 * change[k].float()).to(torch.bfloat16) for k in base}
    paths = {}
    for name, tensors in (
        ("personaplex_q8", _q8_from(mod, personaplex, STEPS_PP)),
        ("personaplex", personaplex),
        ("moshi_rag", rag),
        ("base", base),
    ):
        folder = tmp_path / name
        folder.mkdir()
        paths[name] = folder / "model.safetensors"
        st.save_file(tensors, str(paths[name]))
    return mod, paths, {"personaplex": personaplex, "rag": rag, "base": base}


def _merge(mod, paths, out_path: Path, alpha: float) -> dict:
    with (
        mod.TensorFile(paths["personaplex_q8"]) as q8,
        mod.TensorFile(paths["personaplex"]) as pp,
        mod.TensorFile(paths["moshi_rag"]) as rag,
        mod.TensorFile(paths["base"]) as base,
    ):
        return mod.write_merged(q8, pp, rag, base, out_path, alpha)


def _dequant(tensors: dict, key: str):
    return tensors[key].float() * (tensors[key + "_scb"].float() / 127.0).unsqueeze(-1)


def test_source_of_maps_split_projections_to_stacked_tensors():
    mod = _load_script()
    assert mod.source_of("transformer.layers.3.self_attn.in_projs.0.weight") == (
        "transformer.layers.3.self_attn.in_proj_weight", None,
    )
    assert mod.source_of("transformer.layers.3.self_attn.out_projs.0.weight") == (
        "transformer.layers.3.self_attn.out_proj.weight", None,
    )
    assert mod.source_of("depformer.layers.5.self_attn.in_projs.11.weight") == (
        "depformer.layers.5.self_attn.in_proj_weight", 11,
    )
    assert mod.source_of("depformer.layers.5.self_attn.out_projs.2.weight") == (
        "depformer.layers.5.self_attn.out_proj.weight", 2,
    )
    assert mod.source_of("depformer.layers.0.gating.4.linear_in.weight") == (
        "depformer.layers.0.gating.4.linear_in.weight", None,
    )
    assert mod.source_of("text_emb.weight") == ("text_emb.weight", None)


def test_quant_rows_scales_are_row_maxima_and_values_round_trip():
    mod = _load_script()
    weight = torch.tensor([[0.5, -1.0, 0.25], [0.0, 0.0, 0.0], [2.0, 1.0, -2.0]])
    values, scales = mod.quant_rows(weight)
    assert values.dtype == torch.int8 and scales.dtype == torch.float32
    assert scales.tolist() == [1.0, 0.0, 2.0]
    assert values.tolist() == [[64, -127, 32], [0, 0, 0], [127, 64, -127]]
    back = values.float() * (scales / 127.0).unsqueeze(-1)
    assert float((back - weight).abs().max()) <= 2.0 / 127.0


def test_verify_source_accepts_the_source_and_refuses_another_model(files):
    mod, paths, _ = files
    with mod.TensorFile(paths["personaplex_q8"]) as q8, mod.TensorFile(paths["personaplex"]) as pp:
        assert mod.verify_source(q8, pp) >= 1
    with (
        mod.TensorFile(paths["personaplex_q8"]) as q8,
        mod.TensorFile(paths["base"]) as other,
        pytest.raises(SystemExit, match="Refuse"),
    ):
        mod.verify_source(q8, other)


def test_verify_source_refuses_a_file_with_no_int8_weight(files):
    mod, paths, _ = files
    with (
        mod.TensorFile(paths["personaplex"]) as not_q8,
        mod.TensorFile(paths["personaplex"]) as pp,
        pytest.raises(SystemExit, match="not a q8 checkpoint"),
    ):
        mod.verify_source(not_q8, pp)


def test_alpha_zero_reproduces_the_q8_file_byte_for_byte(files, tmp_path: Path):
    mod, paths, _ = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    stats = _merge(mod, paths, out, 0.0)
    assert stats["merged"] > 0
    assert out.read_bytes() == paths["personaplex_q8"].read_bytes()


def test_merge_adds_the_share_of_the_moshi_rag_change(files, tmp_path: Path):
    mod, paths, full = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    stats = _merge(mod, paths, out, 0.5)
    got = st.load_file(str(out))
    name = "transformer.layers.0.gating.linear_in.weight"
    want = full["personaplex"][name].float() + 0.5 * (full["rag"][name].float() - full["base"][name].float())
    step = got[name + "_scb"].float().max() / 127.0
    assert float((_dequant(got, name) - want).abs().max()) <= float(step) * 0.51 + 1e-2
    plain = "transformer.layers.0.norm1.alpha"
    want_plain = (
        full["personaplex"][plain].float() + 0.5 * (full["rag"][plain].float() - full["base"][plain].float())
    ).to(torch.bfloat16)
    assert torch.equal(got[plain], want_plain)
    assert stats["mean_change"] > 0.0 and stats["max_change"] >= stats["mean_change"]
    before = st.load_file(str(paths["personaplex_q8"]))
    assert not torch.equal(got[name], before[name])


def test_stacked_projection_is_merged_through_the_split_name(files, tmp_path: Path):
    mod, paths, full = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    _merge(mod, paths, out, 1.0)
    got = st.load_file(str(out))
    src = "transformer.layers.0.self_attn.in_proj_weight"
    want = full["personaplex"][src].float() + (full["rag"][src].float() - full["base"][src].float())
    key = "transformer.layers.0.self_attn.in_projs.0.weight"
    step = got[key + "_scb"].float().max() / 127.0
    assert float((_dequant(got, key) - want).abs().max()) <= float(step) * 0.51 + 1e-2


def test_depformer_slice_uses_its_own_rows(files, tmp_path: Path):
    mod, paths, full = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    _merge(mod, paths, out, 1.0)
    got = st.load_file(str(out))
    src = "depformer.layers.0.self_attn.in_proj_weight"
    rows = slice(ROWS_IN, 2 * ROWS_IN)
    want = full["personaplex"][src][rows].float() + (full["rag"][src][rows].float() - full["base"][src][rows].float())
    key = "depformer.layers.0.self_attn.in_projs.1.weight"
    step = got[key + "_scb"].float().max() / 127.0
    assert float((_dequant(got, key) - want).abs().max()) <= float(step) * 0.51 + 1e-2


def test_tensors_moshi_rag_lacks_are_copied_unchanged(files, tmp_path: Path):
    mod, paths, _ = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    stats = _merge(mod, paths, out, 1.0)
    got = st.load_file(str(out))
    before = st.load_file(str(paths["personaplex_q8"]))
    kept = [
        "depformer.layers.0.self_attn.in_projs.2.weight",
        "depformer.layers.0.self_attn.in_projs.3.weight",
        "depformer.layers.0.self_attn.out_projs.3.weight",
        "depformer.layers.0.gating.2.linear_in.weight",
        "linears.3.weight",
    ]
    for key in kept:
        assert torch.equal(got[key], before[key]), key
        assert torch.equal(got[key + "_scb"], before[key + "_scb"]), key
    assert stats["copied"] >= len(kept)
    assert not torch.equal(got["linears.0.weight"], before["linears.0.weight"])


def test_text_head_row_of_the_rag_token_is_not_changed(files, tmp_path: Path):
    mod, paths, _ = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    _merge(mod, paths, out, 1.0)
    got = st.load_file(str(out))
    before = st.load_file(str(paths["personaplex_q8"]))
    row = mod.RAG_TOKEN_ID
    assert torch.equal(got["text_linear.weight"][row], before["text_linear.weight"][row])
    assert float(got["text_linear.weight_scb"][row]) == float(before["text_linear.weight_scb"][row])
    assert not torch.equal(got["text_linear.weight"][row + 1], before["text_linear.weight"][row + 1])


def test_output_keeps_names_types_and_shapes(files, tmp_path: Path):
    mod, paths, _ = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    _merge(mod, paths, out, 0.75)
    got = st.load_file(str(out))
    before = st.load_file(str(paths["personaplex_q8"]))
    assert list(got) == list(before)
    for key, tensor in before.items():
        assert got[key].dtype == tensor.dtype and got[key].shape == tensor.shape, key
    assert not (out.parent / "model.q8.safetensors.partial").exists()


def test_a_failed_merge_leaves_no_file(files, tmp_path: Path, monkeypatch):
    mod, paths, _ = files
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()

    def boom(_weight):
        raise RuntimeError("quantize failed")

    monkeypatch.setattr(mod, "quant_rows", boom)
    with pytest.raises(RuntimeError, match="quantize failed"):
        _merge(mod, paths, out, 0.5)
    assert list(out.parent.iterdir()) == []


def test_refuses_models_that_share_no_tensor(files, tmp_path: Path):
    mod, paths, _ = files
    other = tmp_path / "other.safetensors"
    st.save_file({"unrelated.weight": torch.zeros(2, 2)}, str(other))
    out = tmp_path / "out" / "model.q8.safetensors"
    out.parent.mkdir()
    with (
        mod.TensorFile(paths["personaplex_q8"]) as q8,
        mod.TensorFile(paths["personaplex"]) as pp,
        mod.TensorFile(other) as rag,
        mod.TensorFile(paths["base"]) as base,
        pytest.raises(SystemExit, match="share no tensor"),
    ):
        mod.write_merged(q8, pp, rag, base, out, 0.5)
    assert list(out.parent.iterdir()) == []


def _args(paths, out: Path, **over) -> argparse.Namespace:
    values = {
        "personaplex_q8": str(paths["personaplex_q8"]),
        "personaplex": str(paths["personaplex"]),
        "moshi_rag": str(paths["moshi_rag"]),
        "base": str(paths["base"]),
        "out": str(out),
        "alpha": 0.75,
        "threads": 0,
        "verify_only": False,
    }
    values.update(over)
    return argparse.Namespace(**values)


def test_run_writes_checkpoint_and_config(files, tmp_path: Path, capsys):
    mod, paths, _ = files
    out = tmp_path / "merged"
    written = mod.run(_args(paths, out))
    assert written == out.resolve() / "model.q8.safetensors" and written.is_file()
    config = json.loads((out / "config.json").read_text(encoding="utf-8"))
    assert config["model_type"] == "personaplex" and config["quantize"] is True
    assert config["moshi_name"] == "model.q8.safetensors"
    merge = config["rag_merge"]
    assert merge["alpha"] == 0.75 and merge["merged_tensors"] > 0 and merge["copied_tensors"] > 0
    assert set(merge["sources"]) == {"personaplex_q8", "personaplex", "moshi_rag", "base"}
    assert merge["sources"]["base"]["bytes"] == paths["base"].stat().st_size
    assert Path(merge["sources"]["base"]["path"]) == paths["base"]
    text = capsys.readouterr().out
    assert "source check" in text and "personaplex_weights" in text


def test_run_never_changes_the_source_files(files, tmp_path: Path):
    mod, paths, _ = files
    before = {name: path.read_bytes() for name, path in paths.items()}
    mod.run(_args(paths, tmp_path / "merged"))
    assert {name: path.read_bytes() for name, path in paths.items()} == before


def test_verify_only_writes_nothing(files, tmp_path: Path):
    mod, paths, _ = files
    out = tmp_path / "merged"
    mod.run(_args(paths, out, verify_only=True))
    assert not out.exists()


def test_run_refuses_a_personaplex_file_that_is_not_the_q8_source(files, tmp_path: Path):
    mod, paths, _ = files
    out = tmp_path / "merged"
    with pytest.raises(SystemExit, match="is not the source"):
        mod.run(_args(paths, out, personaplex=str(paths["base"])))
    assert not out.exists()


@pytest.mark.parametrize("alpha", [0.0, -0.5, 1.01, 3.0])
def test_run_refuses_alpha_outside_the_range(files, tmp_path: Path, alpha: float):
    mod, paths, _ = files
    with pytest.raises(SystemExit, match="Refuse --alpha"):
        mod.run(_args(paths, tmp_path / "merged", alpha=alpha))


def test_run_refuses_remote_and_missing_paths(files, tmp_path: Path):
    mod, paths, _ = files
    with pytest.raises(SystemExit, match="Refuse remote path for --moshi-rag"):
        mod.run(_args(paths, tmp_path / "merged", moshi_rag="hf://kyutai/moshika-rag/model.safetensors"))
    with pytest.raises(SystemExit, match="--base file not found"):
        mod.run(_args(paths, tmp_path / "merged", base=str(tmp_path / "nope.safetensors")))


def test_run_refuses_an_out_directory_that_holds_a_source_or_a_merge(files, tmp_path: Path):
    mod, paths, _ = files
    with pytest.raises(SystemExit, match="holds the source file"):
        mod.run(_args(paths, paths["personaplex_q8"].parent))
    out = tmp_path / "merged"
    mod.run(_args(paths, out))
    with pytest.raises(SystemExit, match="already there"):
        mod.run(_args(paths, out))


def test_not_a_safetensors_file_is_refused(tmp_path: Path):
    mod = _load_script()
    bad = tmp_path / "bad.safetensors"
    bad.write_bytes(b"\x05\x00\x00\x00\x00\x00\x00\x00hello")
    with pytest.raises(SystemExit, match="Not a safetensors file"):
        mod.TensorFile(bad)


def test_default_alpha_is_the_whole_change():
    mod = _load_script()
    assert mod.DEFAULT_ALPHA == 1.0 == mod.MAX_ALPHA
    assert mod.build_parser().parse_args(
        ["--personaplex-q8", "a", "--personaplex", "b", "--moshi-rag", "c", "--base", "d", "--out", "e"]
    ).alpha == 1.0


def test_source_path_keeps_the_name_given_through_a_link(files, tmp_path: Path):
    mod, paths, _ = files
    link = tmp_path / "linked" / "model.safetensors"
    link.parent.mkdir()
    try:
        link.symlink_to(paths["base"])
    except OSError:
        pytest.skip("this account cannot create links")
    assert mod.local_file(link, flag="--base") == link
    with pytest.raises(SystemExit, match="holds the source file"):
        mod.checked_out_dir(paths["base"].parent, [link])
