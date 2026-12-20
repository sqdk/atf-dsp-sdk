"""V EIGHT Ultimate USB setup slots (firmware filememory types 02, 03, 05, 06)."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
from struct import Struct
from typing import TYPE_CHECKING

from atf_dsp.pct6 import Setup, encrypt
from atf_dsp.protocol import FILE_READ_CHUNK, FILE_WRITE_CHUNK, encode_read_param

if TYPE_CHECKING:
    from atf_dsp.device import Device

DSP = 0x02
AUX = 0x03
METADATA = 0x05
VALID = 0x06
USB_PID = 0x2012

_INDEX = Struct(">HHB")
_DSP_EXTENT = (0, 16842)
_AUX_EXTENT = (43724, 43769)
# Contiguous unions of the per-slot DSP objects emitted by PC-Tool. The gaps
# contain firmware defaults, derived values and shared objects: retain them
# from a valid slot on this device. Startup delay at 16685 is derived on save.
_LIVE_RANGES = (
    (11283, 11287), (11447, 11455), (11484, 11559), (11564, 11639),
    (11644, 11646), (11669, 11697), (11703, 11731), (11739, 12027),
    (12028, 12056), (12073, 12074), (12084, 12124), (12127, 12128),
    (12138, 12178), (12183, 12558), (12626, 13001), (13009, 13014),
    (13056, 13719), (13734, 14364), (14365, 15490), (15495, 15570),
    (15575, 15650), (15655, 15730), (15735, 15810), (15815, 15890),
    (15895, 15970), (15975, 16050), (16055, 16130), (16135, 16210),
    (16215, 16290), (16295, 16370), (16375, 16450), (16455, 16530),
    (16535, 16563), (16579, 16611), (16680, 16684), (16686, 16687),
    (16689, 16690), (16697, 16698), (16737, 16738), (16763, 16764),
    (16770, 16771), (16782, 16784), (16830, 16831),
)


def _uint(data: bytes) -> int:
    return int.from_bytes(data, "big")


def _u16(value: int) -> bytes:
    return value.to_bytes(2, "big")


def _index(table: bytes) -> list[tuple[int, int, int]]:
    count = _uint(table[:2])
    if not 1 <= count <= 1024 or len(table) != 2 + count * _INDEX.size:
        raise ValueError("invalid setup slot index table")
    return list(_INDEX.iter_unpack(table[2:]))


def _decode_words(blob: bytes, extent: tuple[int, int]) -> bytes:
    cursor = 2 + _uint(blob[:2]) * _INDEX.size
    address, end = extent
    words = bytearray()
    for offset, size, kind in _index(blob[:cursor]):
        if (offset != cursor or size < 6 or (size - 2) % 4 or kind not in (0, 1)
                or _uint(blob[offset:offset + 2]) != address):
            raise ValueError("invalid setup slot DSP record")
        count = (size - 2) // 4
        address += count
        cursor += 3 if kind else size
        if address > end or cursor > len(blob) or (kind and blob[cursor - 1] != 0):
            raise ValueError("invalid setup slot DSP extent")
        words.extend(bytes(count * 4) if kind else blob[offset + 2:cursor])
    if cursor != len(blob) or address != end:
        raise ValueError("incomplete setup slot DSP image")
    return bytes(words)


def _encode_words(words: bytes) -> bytes:
    # Compress long zero runs; short ones cost less inside a literal record.
    # Layout: count, five-byte index entries, then the addressed records.
    records = []
    start = begin = 0
    offsets = range(0, len(words), 4)
    for zero, run in groupby(offsets, lambda offset: words[offset:offset + 4] == b"\0" * 4):
        end = begin + 4 * sum(1 for _ in run)
        if zero and end - begin >= 32:
            if begin > start:
                records.append((0, start, begin))
            for offset in range(begin, end, 65532):
                records.append((1, offset, min(end, offset + 65532)))
            start = end
        begin = end
    if start < len(words):
        records.append((0, start, len(words)))

    table = bytearray(_u16(len(records)))
    data = bytearray()
    base = 2 + len(records) * _INDEX.size
    for kind, begin, end in records:
        if base + len(data) + (3 if kind else 2 + end - begin) > 0x10000:
            raise ValueError("DSP image exceeds the flash address range")
        table.extend(_INDEX.pack(base + len(data), 2 + end - begin, kind))
        data.extend(_u16(begin // 4))
        data.extend(b"\0" if kind else words[begin:end])
    return bytes(table + data)


def _metadata_checksum(payload: bytes) -> bytes:
    return sum(byte if byte < 128 else byte - 256 for byte in payload).to_bytes(
        4, "big", signed=True
    )


def _metadata(setup: Setup, name: str) -> bytes:
    label = name.encode("ascii")
    if not 1 <= len(label) <= 16 or not all(32 <= byte < 127 for byte in label):
        raise ValueError("setup slot name must be 1–16 printable ASCII characters")
    payload = encrypt(setup.to_xml(), level=9)
    return _u16(len(payload)) + label.ljust(16, b" ") + payload + _metadata_checksum(payload)


def _slot_name(field: bytes) -> str:
    return field.rstrip(b" \0").decode("latin-1")


@dataclass(frozen=True)
class SetupSlotImage:
    """The three per-slot blocks of a HELIX V EIGHT DSP ULTIMATE setup.

    The auxiliary DSP image is specific to the device configuration; use
    images from the same amplifier. The shared/global blocks are separate.
    """

    dsp: bytes
    auxiliary: bytes
    metadata: bytes

    @property
    def name(self) -> str:
        return _slot_name(self.metadata[2:18])

    def _validate(self) -> None:
        _decode_words(self.dsp, _DSP_EXTENT)
        _decode_words(self.auxiliary, _AUX_EXTENT)
        payload = self.metadata[18:-4]
        if (not payload or len(self.metadata) > 0x10000
                or _uint(self.metadata[:2]) != len(payload)
                or self.metadata[-4:] != _metadata_checksum(payload)):
            raise ValueError("invalid setup slot metadata length or checksum")


def _slot_index(device: Device, slot: int) -> int:
    if device.link.pid != USB_PID:
        raise ValueError("USB setup slots are supported only on HELIX V EIGHT DSP ULTIMATE")
    if not 1 <= slot <= 10:
        raise ValueError("setup slot must be 1–10")
    return slot - 1


def _read_block(device: Device, kind: int, index: int, size: int, start: int = 0) -> bytes:
    if not start <= size <= 0x10000:
        raise ValueError("invalid setup slot block size")
    return b"".join(
        device.proto.read_file_chunk(kind, index, offset, min(FILE_READ_CHUNK, size - offset))
        for offset in range(start, size, FILE_READ_CHUNK)
    )


def _valid(device: Device, index: int) -> bool:
    flag = _read_block(device, VALID, index, 1)
    if flag not in (b"\x00", b"\x01"):
        raise RuntimeError(f"unexpected validity flag for setup slot {index + 1}")
    return flag == b"\x01"


def read_setup_slot_name(device: Device, slot: int) -> str | None:
    index = _slot_index(device, slot)
    if not _valid(device, index):
        return None
    return _slot_name(_read_block(device, METADATA, index, 18, start=2))


def _read_dsp(device: Device, kind: int, index: int) -> bytes:
    count = _read_block(device, kind, index, 2)
    if not 1 <= _uint(count) <= 1024:
        raise ValueError("invalid setup slot index count")
    table = count + _read_block(device, kind, index, 2 + _uint(count) * _INDEX.size, 2)
    cursor = len(table)
    for offset, size, flag in _index(table):
        if offset != cursor or flag not in (0, 1) or size < 6 or (size - 2) % 4:
            raise ValueError("invalid setup slot DSP index")
        cursor += 3 if flag else size
    return table + _read_block(device, kind, index, cursor, len(table))


def read_setup_slot(device: Device, slot: int) -> SetupSlotImage | None:
    index = _slot_index(device, slot)
    if not _valid(device, index):
        return None
    header = _read_block(device, METADATA, index, 2)
    image = SetupSlotImage(
        _read_dsp(device, DSP, index),
        _read_dsp(device, AUX, index),
        header + _read_block(device, METADATA, index, 22 + _uint(header), 2),
    )
    image._validate()
    return image


def _require_inactive(device: Device, slot: int) -> None:
    active = device.get_setup()
    if active not in range(1, 11):
        raise RuntimeError("cannot modify a slot with unknown active setup")
    if active == slot:
        raise RuntimeError(f"cannot modify the active setup (slot {slot})")


def _invalidate_slot(device: Device, index: int) -> None:
    device.proto.write_file_chunk(VALID, index, 0, b"\x00")
    if _valid(device, index):
        raise RuntimeError(f"setup slot {index + 1} could not be marked invalid")


def delete_setup_slot(device: Device, slot: int) -> bool:
    index = _slot_index(device, slot)
    if not _valid(device, index):
        return False
    _require_inactive(device, slot)
    _invalidate_slot(device, index)
    return True


def _write_image(device: Device, index: int, image: SetupSlotImage) -> None:
    _invalidate_slot(device, index)
    for kind, data in ((METADATA, image.metadata), (DSP, image.dsp), (AUX, image.auxiliary)):
        for offset in range(0, len(data), FILE_WRITE_CHUNK):
            device.proto.write_file_chunk(kind, index, offset, data[offset:offset + FILE_WRITE_CHUNK])
        if _read_block(device, kind, index, len(data)) != data:
            raise RuntimeError(f"setup slot block {kind:#04x} failed readback")
    device.proto.write_file_chunk(VALID, index, 0, b"\x01")
    if not _valid(device, index):
        raise RuntimeError("stored setup slot did not become valid")


def write_setup_slot(device: Device, slot: int, image: SetupSlotImage, *, overwrite: bool) -> None:
    index = _slot_index(device, slot)
    image._validate()
    backup = None
    if _valid(device, index):
        if not overwrite:
            raise ValueError(f"setup slot {slot} is occupied")
        backup = read_setup_slot(device, slot)
        if backup is None:
            raise RuntimeError(f"setup slot {slot} changed during backup")
    _require_inactive(device, slot)
    try:
        _write_image(device, index, image)
    except (Exception, KeyboardInterrupt) as original:
        try:
            if backup is None:
                _invalidate_slot(device, index)
            else:
                _write_image(device, index, backup)
        except (Exception, KeyboardInterrupt) as recovery:
            raise RuntimeError(
                f"setup slot {slot} write failed ({original}); recovery failed ({recovery})"
            ) from original
        raise


def capture_setup_slot(device: Device, template_slot: int, name: str) -> SetupSlotImage:
    template = read_setup_slot(device, template_slot)
    if template is None:
        raise ValueError(f"template slot {template_slot} is empty")
    words = bytearray(_decode_words(template.dsp, _DSP_EXTENT))
    for start, end in _LIVE_RANGES:
        # Stay within one ACO frame and require the exact DSP-read echo.
        for addr in range(start, end, 50):
            width = 4 * min(end - addr, 50)
            header = encode_read_param(0, addr, 0)
            response = device.proto.read_param(addr, nbytes=width)
            if len(response) != len(header) + width or not response.startswith(header):
                raise RuntimeError(f"could not capture live DSP words at {addr:#06x}")
            words[addr * 4:addr * 4 + width] = response[len(header):]
    return SetupSlotImage(_encode_words(bytes(words)), template.auxiliary,
                          _metadata(Setup.from_device(device), name))
