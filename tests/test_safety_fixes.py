"""Offline tests for measurement-automation safety fixes.

Covers: V TWELVE-style HPi=0/LPi=0 virtual classification in .pct6, plan polarity,
apply_setup dry-run plan-only on a live link, write_verified snapshot/restore hardening,
read-only probe validation, and non-destructive mute/unmute preserving gain+polarity.
"""
from __future__ import annotations

import math

import pytest

from atf_dsp import encoding
from atf_dsp.channels import ChannelModelError
from atf_dsp.cli import _readonly_probe
from atf_dsp.device import ApplyError, Device, Identity
from atf_dsp.params import ParamMap
from atf_dsp.pct6 import Setup, plan_setup_writes
from atf_dsp.transport import Link, parse_frames


def _m54_pm() -> ParamMap:
    return ParamMap.load("MatchM54DSP")


def _tx_ops(link: Link):
    return [f.payload[0] for frame in link.sent
            for f in parse_frames(frame) if f.direction == "TX"]


# --- .pct6 classification ----------------------------------------------------
def _xml_with_migrated_virtuals() -> bytes:
    fil30 = "".join(f'<Fil I="{i}" T="1" F="25" G="0" Q="4.3" FilBy="0"/>' for i in range(30))
    fil32 = "".join(f'<Fil I="{i}" T="1" F="25" G="0" Q="4.3" FilBy="0"/>' for i in range(32))
    return f"""<ATF Dev="35" V="5.05.02" OUTS="3" INS="1" FN="x.pct6">
<OC ON="0" CN="1" MT="1" Finit="30" CE="1">{fil30}<Vol L="1"/><T T="0"/></OC>
<OC ON="-1" CN="0" MT="0" HPi="0" LPi="0" Finit="0" CE="1"></OC>
<OC ON="2" CN="3" MT="1" HPi="31" LPi="30" Finit="30" CE="1">{fil32}<Vol L="1"/><T T="0"/></OC>
<IC IN="0" CN="1" MT="0" HPi="1" LPi="0" Finit="0"></IC>
<Route><R INS="1" OUTS="1" AOM="1" G0="1"></R></Route>
</ATF>""".encode()


def test_from_xml_classifies_placeholder_hpi_virtuals_as_virtuals():
    s = Setup.from_xml(_xml_with_migrated_virtuals())
    assert len(s.virtuals) == 2 and len(s.outputs) == 1
    assert [v.index for v in s.virtuals] == [0, 1]
    assert s.outputs[0].index == 0
    assert s.outputs[0].hp_index == 31 and s.outputs[0].lp_index == 30
    assert len(s.virtuals[0].eq_bands) == 30
    assert len(s.outputs[0].eq_bands) == 32
    # save/reload round-trips the same classification
    assert Setup.from_xml(s.to_xml()) == s


def test_plan_setup_writes_applies_cinv_polarity_to_gain_cell():
    xml = b"""<ATF Dev="29" V="6.04.01" OUTS="1" INS="0">
<OC ON="0" CN="1" MT="1" HPi="31" LPi="30" Finit="30" CINV="1" CE="1">
<Vol L="0.501187"/><T T="0"/></OC>
</ATF>"""
    setup = Setup.from_xml(xml)
    dev = Device(link=Link(dry_run=True), param_map=_m54_pm(), model="MATCH M 5.4DSP")
    writes, skipped = plan_setup_writes(dev, setup)
    mag = encoding.gain_db_to_raw(20.0 * math.log10(0.501187))
    gain = dict(writes)["MOD_OUTPUTMUTE_ALG0_MUTE0"]
    assert int.from_bytes(gain, "big", signed=True) == -mag
    assert skipped == 0
    # same file with CINV=0 writes the positive magnitude
    xml_normal = xml.replace(b'CINV="1"', b'CINV="0"')
    writes2, _ = plan_setup_writes(dev, Setup.from_xml(xml_normal))
    gain2 = dict(writes2)["MOD_OUTPUTMUTE_ALG0_MUTE0"]
    assert int.from_bytes(gain2, "big", signed=True) == mag


def test_plan_setup_writes_input_gain_and_mutes_unassigned_output():
    xml = b"""<ATF Dev="29" V="6.04.01" OUTS="2" INS="1">
<OC ON="0" CN="0" MT="0" HPi="31" LPi="30" Finit="30" CE="1">
<Vol L="1"/><T T="0"/></OC>
<OC ON="1" CN="1" MT="1" HPi="31" LPi="30" Finit="30" CE="1">
<Vol L="1"/><T T="0"/></OC>
<IC IN="0" CN="1" MT="0" HPi="1" LPi="0" Finit="0"><Vol L="0.501187"/><T T="0"/></IC>
</ATF>"""
    dev = Device(link=Link(dry_run=True), param_map=_m54_pm(), model="MATCH M 5.4DSP")
    writes, skipped = plan_setup_writes(dev, Setup.from_xml(xml))
    by_name = dict(writes)
    # MT=0 unassigned output is muted (PC-Tool behaviour); assigned Output B stays unity.
    assert int.from_bytes(by_name["MOD_OUTPUTMUTE_ALG0_MUTE0"], "big", signed=True) == 0
    assert int.from_bytes(by_name["MOD_OUTPUTMUTE_ALG0_MUTE1"], "big", signed=True) == encoding.UNITY
    # Input A gain (-6 dB) is written to the shared MOD_INPUTGAIN cell.
    exp_in = encoding.gain_db_to_raw(20.0 * math.log10(0.501187))
    assert int.from_bytes(by_name["MOD_INPUTGAIN_ALG0_MUTE0"], "big", signed=True) == exp_in
    assert skipped == 0


def test_input_gain_and_nondestructive_mute():
    pm = _m54_pm()
    dev = Device(link=Link(dry_run=True, mem={}), param_map=pm, model="MATCH M 5.4DSP")
    ic = dev.model.input("A")
    assert ic.resolve_gain().name == ic.resolve_mute().name == "MOD_INPUTGAIN_ALG0_MUTE0"
    ic.gain(-6.0)
    addr = dev.link.mem and pm.addr("MOD_INPUTGAIN_ALG0_MUTE0")
    assert int.from_bytes(dev.link.mem[addr], "big", signed=True) == encoding.gain_db_to_raw(-6.0)
    assert ic.gain_db() == pytest.approx(-6.0, abs=0.05)
    raw = ic.read_gain_cell()
    with ic.muted():
        assert ic.read_gain_cell() == 0
    assert ic.read_gain_cell() == raw


# --- apply_setup dry-run / live -------------------------------------------------
def _m54_setup() -> Setup:
    dry = Device(link=Link(dry_run=True, mem={}), param_map=_m54_pm(), model="MATCH M 5.4DSP")
    return Setup.from_device(dry)


def test_apply_setup_dry_run_on_live_link_is_plan_only_no_frames():
    setup = _m54_setup()
    live = Device(link=Link(dry_run=False), param_map=_m54_pm(), model="MATCH M 5.4DSP")
    res = live.apply_setup(setup, dry_run=True)
    assert res.executed is False
    assert res.writes > 0 and res.frames == 0
    assert res.skipped >= 0
    assert live.link.sent == []                  # nothing transmitted (not even reads)
    assert live.link.mem is None


def test_apply_setup_dry_run_link_still_builds_frames():
    setup = _m54_setup()
    dry = Device(link=Link(dry_run=True), param_map=_m54_pm(), model="MATCH M 5.4DSP")
    res = dry.apply_setup(setup, dry_run=True)
    assert res.executed is True
    assert res.writes > 0 and res.frames == res.writes > 0
    assert len(dry.link.sent) == res.frames


# --- write_verified hardening ---------------------------------------------------
def test_write_verified_aborts_before_writes_on_short_snapshot():
    dev = Device(link=Link(dry_run=True), param_map=_m54_pm(), model="MATCH M 5.4DSP")
    with pytest.raises(ApplyError, match="snapshot read failed"):
        dev.write_verified([("MOD_OUTPUTMUTE_ALG0_MUTE0", b"\x01\x00\x00\x00")])
    ops = _tx_ops(dev.link)
    assert ops and 0x03 not in ops               # only the failed snapshot read(s), no writes


def test_write_verified_does_not_mask_restore_failure(monkeypatch):
    pm = _m54_pm()
    addr = pm.addr("MOD_OUTPUTMUTE_ALG0_MUTE0")
    mem = {addr: b"\x01\x00\x00\x00"}
    link = Link(dry_run=True, mem=mem, stuck_addrs={addr})   # write will not take effect
    dev = Device(link=link, param_map=pm, model="MATCH M 5.4DSP")

    def boom(snap):
        raise RuntimeError("restore boom")
    monkeypatch.setattr(dev, "restore", boom)
    with pytest.raises(ApplyError, match="RESTORE FAILED.*restore boom"):
        dev.write_verified([("MOD_OUTPUTMUTE_ALG0_MUTE0", b"\x02\x00\x00\x00")])


def test_write_verified_success_returns_full_snapshot():
    pm = _m54_pm()
    addr = pm.addr("MOD_OUTPUTMUTE_ALG0_MUTE0")
    dev = Device(link=Link(dry_run=True, mem={addr: b"\x01\x00\x00\x00"}),
                 param_map=pm, model="MATCH M 5.4DSP")
    snap = dev.write_verified([("MOD_OUTPUTMUTE_ALG0_MUTE0", b"\x00\x80\x4d\xce")])
    assert snap[hex(addr)] == b"\x01\x00\x00\x00"
    assert dev.link.mem[addr] == b"\x00\x80\x4d\xce"
    assert pm.addr("MOD_OUTPUTMUTE_ALG0_MUTE0") == addr              # same cell
    # also exercise the 20-byte EQ-band width path
    # (a fresh object ensures the snapshot width is enforced per write)
    eq_base = pm.addr("MOD_EQUALIZER_EQ1_ALG0_STAGE0_B2")
    snap2 = dev.write_verified([("MOD_EQUALIZER_EQ1_ALG0_STAGE0_B2", bytes(range(20)))])
    assert len(snap2[hex(eq_base)]) == 20
    assert dev.read_param(eq_base, nbytes=20) == bytes(range(20))


# --- read-only probe -------------------------------------------------------------
class _StubOut:
    def __init__(self, name):
        self.name = name
        self.addr = 1

    def resolve_gain(self):
        return self


class _StubModel:
    output_letters = ["A"]

    def output(self, letter):
        return _StubOut("MOD_OUTPUTMUTE_ALG0_MUTE0")


class _StubDev:
    def __init__(self, *, ident_raw=b"", setup=None, gain_data=b"\x00\x00\x00\x00"):
        self.ident_raw = ident_raw
        self.setup = setup
        self.gain_data = gain_data
        self.model = _StubModel()

    def identify(self):
        return Identity(model=None, firmware=None, setup=None, raw=self.ident_raw)

    def get_setup(self):
        return self.setup

    def read_param(self, target, nbytes=4):
        return self.gain_data


def test_readonly_probe_rejects_empty_identity_none_setup_and_short_reads():
    rep = _readonly_probe(_StubDev(ident_raw=b"", setup=None, gain_data=b""))
    assert not rep.ok
    failed = {c.control for c in rep.failures()}
    assert failed == {"identify", "get-setup", "read output A gain"}


def test_readonly_probe_distinguishes_muted_raw_zero_from_failed_read():
    rep = _readonly_probe(_StubDev(ident_raw=b"\x01fw", setup=1,
                                   gain_data=b"\x00\x00\x00\x00"))
    assert rep.ok, rep.summary()
    out = next(c for c in rep.checks if c.control == "read output A gain")
    assert out.ok and "muted" in str(out.actual).lower()
    # a real gain decodes to dB
    raw = encoding.to_bytes_be(encoding.gain_db_to_raw(-6.0))
    rep2 = _readonly_probe(_StubDev(ident_raw=b"\x01fw", setup=1, gain_data=raw))
    out2 = next(c for c in rep2.checks if c.control == "read output A gain")
    assert out2.ok and out2.actual == pytest.approx(-6.0, abs=0.05)
    # short read fails
    rep3 = _readonly_probe(_StubDev(ident_raw=b"\x01fw", setup=1, gain_data=b"\x00"))
    out3 = next(c for c in rep3.checks if c.control == "read output A gain")
    assert not out3.ok and "short read" in str(out3.actual)


# --- non-destructive mute/unmute ---------------------------------------------------
def test_output_muted_context_preserves_inverted_gain():
    pm = _m54_pm()
    dev = Device(link=Link(dry_run=True, mem={}), param_map=pm, model="MATCH M 5.4DSP")
    oc = dev.model.output("A")
    addr = oc.resolve_gain().addr
    raw = -encoding.gain_db_to_raw(-6.0)          # inverted -6 dB
    dev.link.mem[addr] = encoding.to_bytes_be(raw)
    assert oc.read_gain_cell() == raw
    with oc.muted():
        assert oc.read_gain_cell() == 0
        assert dev.link.mem[addr] == b"\x00\x00\x00\x00"
    assert oc.read_gain_cell() == raw
    assert oc.gain_db() == pytest.approx(-6.0, abs=0.05)
    assert oc.is_inverted() is True
    # restore_gain_cell is also usable directly
    oc.restore_gain_cell(encoding.gain_db_to_raw(-3.0))
    assert oc.read_gain_cell() == encoding.gain_db_to_raw(-3.0)


def test_virtual_muted_context_preserves_gain():
    pm = _m54_pm()
    dev = Device(link=Link(dry_run=True, mem={}), param_map=pm, model="MATCH M 5.4DSP")
    vc = dev.model.virtual("A")
    addr = vc.resolve_gain().addr
    raw = encoding.gain_db_to_raw(-9.0)
    dev.link.mem[addr] = encoding.to_bytes_be(raw)
    with vc.muted():
        assert vc.read_gain_cell() == 0
    assert vc.read_gain_cell() == raw


def test_muted_context_refuses_before_write_when_snapshot_read_fails():
    pm = _m54_pm()
    dev = Device(link=Link(dry_run=True), param_map=pm, model="MATCH M 5.4DSP")
    with pytest.raises(ChannelModelError, match="failed to read gain cell"):
        with dev.model.output("A").muted():
            pass
    ops = _tx_ops(dev.link)
    assert ops and 0x03 not in ops               # no mute write was emitted
