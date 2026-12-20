import struct
from types import SimpleNamespace

import pytest

from atf_dsp import Device, Setup, SetupSlotImage
from atf_dsp.cli import main
from atf_dsp.protocol import encode_file_read, encode_file_write
from atf_dsp.slots import _decode_words, _encode_words, _metadata


class FlashLink:
    pid = 0x2012

    def __init__(self):
        self.files = {}
        self.writes = []
        self.fail_readback = None

    def command(self, request, read_timeout=0.3):
        if request == b"\x28\x40":
            return b"\x28\x40\x01"
        op, offset, kind, width, slot, _ = struct.unpack(">BHBBBB", request[:7])
        key = (kind, slot)
        region = self.files.setdefault(key, bytearray(0x10000))
        if op == 0x1E:
            data = bytes(region[offset:offset + width])
            if self.fail_readback == kind:
                self.fail_readback = None
                data = bytes([data[0] ^ 1]) + data[1:]
            return request + data
        data = request[8:]
        assert len(data) == width
        self.writes.append((kind, slot, offset, data))
        region[offset:offset + width] = data
        return request[:4] + bytes([0, slot, 0, 0])


def image(name, value=1):
    words = bytearray(16842 * 4)
    words[4 * 11739:4 * 11739 + 4] = value.to_bytes(4, "big")
    # One addressed zero run for the auxiliary address range.
    auxiliary = bytes.fromhex("0001000700b601aacc00")
    setup = Setup.from_xml(b'<ATF Dev="44" />')
    return SetupSlotImage(_encode_words(bytes(words)), auxiliary, _metadata(setup, name))


def test_setup_file_frames():
    assert encode_file_read(0x05, 2, 0x80, 200) == bytes.fromhex("1e008005c80200")
    assert encode_file_write(0x06, 2, 0, b"\x01") == bytes.fromhex("1f0000060102000001")


def test_list_setups_reads_labels_without_loading_images(monkeypatch, capsys):
    link = FlashLink()
    link.close = lambda: None
    link.files[6, 0] = bytearray(b"\x01")
    link.files[6, 1] = bytearray(b"\x01")
    link.files[5, 0] = bytearray(b"\x00\x01" + b" " * 16)
    link.files[5, 1] = bytearray(b"\x00\x01" + b"Measurement".ljust(16))
    command = link.command
    requests = []

    def record(request, read_timeout=0.3):
        requests.append(request)
        return command(request, read_timeout)

    link.command = record
    monkeypatch.setattr(Device, "connect", lambda **kwargs: Device(link))
    assert main(["list-setups", "--port", "/dev/test"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "slot 1: (unnamed) [active]", "slot 2: Measurement",
        *(f"slot {n}: empty" for n in range(3, 11)),
    ]
    assert [request for request in requests if request[0] == 0x1E] == [
        encode_file_read(kind, index, offset, count)
        for index in range(10)
        for kind, offset, count in ([(6, 0, 1), (5, 2, 16)] if index < 2 else [(6, 0, 1)])
    ]
    assert not link.writes


def test_setup_slot_round_trip_and_guards():
    link = FlashLink()
    dev = Device(link)
    saved = image("Measurement")
    assert dev.read_setup_slot(4) is None
    with pytest.raises(RuntimeError, match="active setup"):
        dev.write_setup_slot(1, saved)
    assert link.writes == []
    dev.write_setup_slot(4, saved)
    assert dev.read_setup_slot(4) == saved
    assert link.writes[0] == (6, 3, 0, b"\0")
    assert link.writes[-1] == (6, 3, 0, b"\1")
    assert {write[0] for write in link.writes} == {2, 3, 5, 6}
    with pytest.raises(ValueError, match="occupied"):
        dev.write_setup_slot(4, saved)
    with pytest.raises(ValueError, match="only on HELIX"):
        Device(SimpleNamespace(pid=0x2008)).read_setup_slot(4)


def test_delete_setup_requires_confirmation_and_only_clears_validity(monkeypatch, capsys):
    link = FlashLink()
    link.close = lambda: None
    dev = Device(link)
    dev.write_setup_slot(3, image("Retain"))
    dev.write_setup_slot(4, image("Delete"))
    link.files[6, 0] = bytearray(b"\x01")
    link.writes.clear()
    monkeypatch.setattr(Device, "connect", lambda **kwargs: dev)

    with pytest.raises(SystemExit) as exc:
        main(["delete-setup", "4"])
    assert exc.value.code == 2
    assert main(["delete-setup", "1", "--yes"]) == 1
    assert not link.writes

    assert main(["delete-setup", "4", "--yes"]) == 0
    assert main(["delete-setup", "4", "--yes"]) == 0
    assert capsys.readouterr().out.splitlines() == ["slot 4: deleted", "slot 4: already empty"]
    assert link.writes == [(6, 3, 0, b"\x00")]
    assert dev.read_setup_slot(4) is None
    assert dev.read_setup_slot(3).name == "Retain"
    assert dev.get_setup() == 1


@pytest.mark.parametrize("occupied", [False, True])
def test_setup_slot_failed_readback_recovers(occupied):
    link = FlashLink()
    dev = Device(link)
    original = image("Original")
    if occupied:
        dev.write_setup_slot(4, original)
    # Arm the corruption only once the intended DSP image has been written.
    command = link.command

    def fail_after_write(request, read_timeout=0.3):
        response = command(request, read_timeout)
        if request[:4] == b"\x1f\0\0\x02" and request[8:] != original.dsp[:request[4]]:
            link.fail_readback = 2
        return response

    link.command = fail_after_write
    with pytest.raises(RuntimeError, match="failed readback"):
        dev.write_setup_slot(4, image("Replacement", 2), overwrite=True)
    assert dev.read_setup_slot(4) == (original if occupied else None)


def test_dsp_records_preserve_word_alignment():
    words = b"\x01\0\0\0" + bytes(32) + b"\0\0\0\x02"
    blob = _encode_words(words)
    assert blob[:2] == b"\0\3"
    assert _decode_words(blob, (0, 10)) == words
    with pytest.raises(ValueError):
        _decode_words(blob[:-1], (0, 10))
