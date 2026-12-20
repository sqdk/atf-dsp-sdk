"""HELIX V EIGHT DSP ULTIMATE channel-model overlay + validation tests (offline)."""
from __future__ import annotations

import pytest

import atf_dsp
from atf_dsp import validate
from atf_dsp.channels import ChannelModel, ChannelModelError
from atf_dsp.device import Device
from atf_dsp.discovery import discover
from atf_dsp.params import ParamMap
from atf_dsp.pct6 import Setup, plan_setup_writes
from atf_dsp.transport import Link


@pytest.fixture()
def pm() -> ParamMap:
    return ParamMap.load("HelixVEightDSPUltimate")


@pytest.fixture()
def model(pm: ParamMap) -> ChannelModel:
    return ChannelModel.load("HelixVEightDSPUltimate", pm)


def _mem_device(pm: ParamMap) -> Device:
    return Device(link=Link(dry_run=True, mem={}), param_map=pm,
                  model="HELIX V EIGHT DSP ULTIMATE")


def test_discovery_topology_matches_baked_model(model: ChannelModel, pm: ParamMap):
    topo = discover(pm.to_dict())
    assert topo["inputs"]["count"] == 12
    assert topo["inputs"]["letters"] == list("ABCDEFGHIJKL")
    assert topo["outputs"]["count"] == 14
    assert topo["outputs"]["letters"] == list("ABCDEFGHIJKLMN")
    assert topo["outputs"]["xover_letters"] == list("ABCDEFGHIJKLM")   # no N crossover
    assert topo["eq_blocks"]["EQ1"] == {"instances": 14, "bands": 15}
    assert topo["eq_blocks"]["EQ2"] == {"instances": 14, "bands": 16}
    assert topo["inputs"]["eq_bands"] == 16
    assert model.output_letters == topo["outputs"]["letters"]
    assert model.eq_blocks == topo["eq_blocks"]


def test_model_info_registers_v8_dev_id_and_overlay():
    info = atf_dsp.model_info("HELIX V EIGHT DSP ULTIMATE")
    assert info["dev_id"] == 44
    assert info["has_param_map"] is True
    assert info["has_channel_model"] is True
    assert info["hardware_confirmed"] is False and info["supported"] is False
    assert info["verification"] == "data-available"
    assert info["input_count"] == 12 and info["output_count"] == 14
    assert info["topology"]["complete"] is True
    assert any("not hardware-confirmed" in w for w in info["warnings"])


def test_v8_outputs_resolve_letter_first_eq_and_controls(model: ChannelModel, pm: ParamMap):
    assert model.output_letters == list("ABCDEFGHIJKLMN")
    for oc in model.outputs():
        assert oc.eq_band_count == 31
        assert oc.resolve_eq_band(0).base == f"MOD_EQUALIZER_EQ_{oc.letter}1_ALG0_STAGE0_B2"
        assert oc.resolve_eq_band(15).block == "EQ2"
        assert oc.resolve_eq_band(15).base == f"MOD_EQUALIZER_EQ_{oc.letter}2_ALG0_STAGE0_B2"
        assert oc.resolve_eq_band(30).base == f"MOD_EQUALIZER_EQ_{oc.letter}2_ALG0_STAGE15_B2"
        assert oc.resolve_gain().name == f"MOD_OUTPUTMUTE_ALG0_MUTE{oc.index}"
        assert oc.resolve_mute().name == oc.resolve_gain().name
        assert oc.resolve_delay().name == f"MOD_DELAY__PHASE_SWITCH_DELAY{oc.letter}_DELAYAMT"
        assert oc.resolve_polarity().name.startswith(f"MOD_DELAY__PHASE_SWITCH_INV{oc.letter}_")
        assert oc.resolve_eq_bypass().name.startswith(f"MOD_BYPASS{oc.letter}_")
        for ref in (oc.resolve_gain(), oc.resolve_mute(), oc.resolve_delay(),
                    oc.resolve_polarity(), oc.resolve_eq_bypass()):
            assert ref.name in pm


def test_v8_output_n_has_no_crossover_and_vector_skips_it(pm: ParamMap):
    dev = _mem_device(pm)
    model = dev.model
    out_n = model.output("N")
    assert out_n.has_crossover is False
    assert model.output("A").has_crossover is True
    with pytest.raises(ChannelModelError, match="no crossover"):
        out_n.resolve_crossover("highpass", 0)
    rec = out_n.recover_crossover()
    assert rec["highpass"].off and rec["lowpass"].off
    vec = validate.build_test_vector(model)
    by_letter = {o.letter: o for o in vec.outputs}
    assert by_letter["N"].crossover is None
    assert by_letter["A"].crossover is not None


def test_v8_virtuals_global_eq_bypass_and_gain_cells(model: ChannelModel, pm: ParamMap):
    virtuals = model.virtuals()
    assert [v.key for v in virtuals] == list("ABCDEFGHIJKLMNOP")
    eq_keys = [v.key for v in virtuals if not v.pass_through]
    assert eq_keys == ["A", "B", "C", "D", "E", "F", "I", "J"]
    for vc in virtuals:
        if vc.pass_through:
            assert vc.eq_band_count == 0
            with pytest.raises(ChannelModelError):
                vc.resolve_eq_band(0)
        else:
            assert vc.eq_band_count == 30
            b0 = vc.resolve_eq_band(0)
            b15 = vc.resolve_eq_band(15)
            assert b0.stage == 0 and b15.stage == 0
            assert b0.base.endswith("_ALG0_STAGE0_B2")
            byp = vc.resolve_eq_bypass()
            assert byp.name.endswith("INDEX")
            # bypass cell lives in the same GLOBAL_EQ region as the EQ bands
            region = "MOD_GLOBAL_EQ_" + b0.base.split("MOD_GLOBAL_EQ_", 1)[1].split("_", 1)[0] + "_"
            assert byp.name.startswith(region)
        if vc.key in {"O", "P"}:
            assert vc.has_gain is False
            with pytest.raises(ChannelModelError, match="no gain/mute cell"):
                vc.resolve_gain()
        else:
            assert vc.has_gain is True
            assert vc.resolve_gain().name == f"MOD_VCPMUTE_ALG0_MUTE{vc.index}"
            assert vc.resolve_gain().name in pm


def test_v8_exact_global_eq_and_bypass_names(model: ChannelModel):
    assert model.virtual("A").resolve_eq_band(0).base ==         "MOD_GLOBAL_EQ_FRONT_GLOBALEQFRONTL1_ALG0_STAGE0_B2"
    assert model.virtual("A").resolve_eq_bypass().name ==         "MOD_GLOBAL_EQ_FRONT_BYPASSFL_MONOMUXSIGMA300NS22INDEX"
    assert model.virtual("C").resolve_eq_bypass().name ==         "MOD_GLOBAL_EQ_REAR_BYPASSRL_MONOMUXSIGMA300NS25INDEX"
    assert model.virtual("D").resolve_eq_bypass().name ==         "MOD_GLOBAL_EQ_REAR_BYPASSRR_MONOMUXSIGMA300NS26INDEX"
    assert model.virtual("E").resolve_eq_band(0).base ==         "MOD_GLOBAL_EQ_CENTER_FRONT_GLOBALEQCENTERFRONT1_ALG0_STAGE0_B2"
    assert model.virtual("E").resolve_eq_bypass().name ==         "MOD_GLOBAL_EQ_CENTER_FRONT_BYPASSCF_MONOMUXSIGMA300NS24INDEX"
    assert model.virtual("F").resolve_eq_bypass().name ==         "MOD_GLOBAL_EQ_CENTER_REAR_BYPASSCR_MONOMUXSIGMA300NS27INDEX"
    assert model.virtual("I").resolve_eq_band(0).base ==         "MOD_GLOBAL_EQ_SUB_GLOBALEQSUB11_ALG0_STAGE0_B2"
    assert model.virtual("I").resolve_eq_bypass().name ==         "MOD_GLOBAL_EQ_SUB_BYPASSSUB1_MONOMUXSIGMA300NS28INDEX"
    assert model.virtual("J").resolve_eq_band(0).base ==         "MOD_GLOBAL_EQ_SUB_GLOBALEQSUB21_ALG0_STAGE0_B2"
    assert model.virtual("J").resolve_eq_bypass().name ==         "MOD_GLOBAL_EQ_SUB_BYPASSSUB2_MONOMUXSIGMA300NS30INDEX"
    # selectable by friendly label too
    assert model.virtual("Subwoofer 1").key == "I"
    assert model.virtual("Subwoofer 2").key == "J"


def test_v8_inputs_and_routing_resolve(model: ChannelModel, pm: ParamMap):
    assert model.input_letters == list("ABCDEFGHIJKL")
    for ic in model.inputs():
        assert ic.eq_band_count == 16
        assert ic.resolve_eq_band(0).base == f"MOD_INPUT_EQ_LINE_INPUTEQ{ic.letter}_ALG0_STAGE0_B2"
        assert ic.resolve_eq_band(15).base == f"MOD_INPUT_EQ_LINE_INPUTEQ{ic.letter}_ALG0_STAGE15_B2"
        assert ic.resolve_mute().name == f"MOD_INPUTGAIN_ALG0_MUTE{model.input_letters.index(ic.letter)}"
        assert ic.resolve_mute().name in pm
    i2v = model.routing.input_to_virtual
    v2o = model.routing.virtual_to_output
    assert i2v is not None and v2o is not None
    assert i2v.dims == (16, 18) and v2o.dims == (14, 14)
    assert (i2v.rows_kind, i2v.cols_kind) == ("virtual", "input")
    assert (v2o.rows_kind, v2o.cols_kind) == ("output", "virtual")
    assert i2v.confirmed is True and v2o.confirmed is True
    assert list(model.routing._matrices) == [
        "input_to_virtual", "hec_to_output", "opto_to_output",
        "output_matrix", "virtual_to_output", "usb_to_output"]
    assert model.routing.hec_to_output.dims == (14, 2)
    assert model.routing.matrix("hec_to_output").dims == (14, 2)
    assert model.routing.matrix("opto_to_output").dims == (14, 2)
    assert model.routing.matrix("output_matrix").dims == (2, 16)
    assert model.routing.matrix("usb_to_output").dims == (14, 2)
    assert model.routing.matrix("output_matrix").cell_param(0, "A") == \
        "MOD_OUTPUT_MATRIX_OUTPUTMATRIX_ALG0_NXNMIXS3004P6ALG7VOL0000"
    assert model.routing.matrix("output_matrix").cell_param(0, "A") in pm
    assert model.routing.matrix("usb_to_output").cell_param("A", "USB Left") == \
        "MOD_USB_MATRIX_USBMIXER_ALG0_NXNMIXS3004P6ALG8VOL0000"
    assert len(i2v.sources) == 18
    # Virtual A <- Input A lands at col 2 (Digital L/R occupy cols 0/1).
    assert i2v.cell_param("A", "Input A") == "MOD_MAINMATRIX_ALG0_NXNMIXS3004P6ALG4VOL0002"
    assert i2v.cell_param("A", "Input A") in pm
    assert i2v.cell_param("A", "Digital In L") == "MOD_MAINMATRIX_ALG0_NXNMIXS3004P6ALG4VOL0000"
    assert v2o.cell_param("A", "A") == "MOD_NXMLINEAR1_ALG0_NXNMIXS3004P6ALG6VOL0000"
    assert v2o.cell_param("A", "A") in pm


def test_v8_offline_validation_harness_roundtrips():
    pm = ParamMap.load("HelixVEightDSPUltimate")
    dev = _mem_device(pm)
    vec = validate.build_test_vector(dev.model)
    rep = validate.exercise_all(dev, vec, snapshot=False)
    assert rep.ok, rep.summary()
    # O/P have no VCP gain cell -> their gain/mute checks are skipped, not failed
    assert not any("Virtual O gain" in c.control for c in rep.checks)
    assert not any("Virtual O mute" in c.control for c in rep.checks)
    setup = Setup.from_device(dev)
    assert setup.metadata.pid == 44
    assert len(setup.virtuals) == 16 and len(setup.outputs) == 14
    assert len(setup.inputs) == 18          # 12 line inputs + 4 digital/AUX/USB + 2 USB
    assert [(b.ins, b.outs) for b in setup.routing.blocks] == [
        (18, 16), (2, 14), (2, 14), (16, 2), (14, 14), (2, 14)]
    # from_device -> Direction A comparison passes offline for the full vector
    rep_a = validate.assert_matches_pct6(setup, vec)
    assert rep_a.ok, rep_a.summary()


def test_v8_plan_covers_all_setup_control_families():
    pm = ParamMap.load("HelixVEightDSPUltimate")
    dev = _mem_device(pm)
    vec = validate.build_test_vector(dev.model)
    validate.exercise_all(dev, vec, snapshot=False)
    setup = Setup.from_device(dev)
    writes, _skipped = plan_setup_writes(dev, setup)
    names = [n for n, _ in writes]
    for token in ("MOD_OUTPUTMUTE", "MOD_VCPMUTE", "MOD_INPUTGAIN", "MOD_DELAY",
                  "MOD_FILTERS", "MOD_EQUALIZER_EQ", "MOD_GLOBAL_EQ", "MOD_INPUT_EQ",
                  "MOD_MAINMATRIX", "MOD_NXMLINEAR1", "MOD_HEC_AUX_MATRIX",
                  "MOD_OPTO_MATRIX", "MOD_USB_MATRIX", "MOD_OUTPUT_MATRIX", "BYPASS"):
        assert any(token in n for n in names), f"plan missing {token}"
