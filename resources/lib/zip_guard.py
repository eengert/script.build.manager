"""Bounded ZIP metadata inspection, done BEFORE ``zipfile.ZipFile`` sees an untrusted archive (D-052 remaining
corrections).

Why this exists: ``zipfile.ZipFile`` trusts the end-of-central-directory record. It reads ``size_cd`` bytes in one call
(``fp.read(size_cd)``, a buffer sized by the archive's own claim, up to 4 GiB, or any 64-bit value for ZIP64) and then
builds one ``ZipInfo`` object per central record until those bytes are used up. It never compares that loop with the
entry count the record declares. A small archive can therefore make the *constructor* allocate or loop without bound
before any caller-side ``len(infolist())`` check runs.

``inspect_zip`` reads the tail of the archive (at most 64 KiB + 22 bytes), applies the same end-record selection
``zipfile`` applies, refuses ZIP64 explicitly (nothing Build Manager writes or accepts is large enough to need it),
checks the declared central-directory size and entry count against caller limits, and then walks the central records
once, streaming: one fixed-size header plus at most one extra field (64 KiB) in memory at a time, whatever the archive
claims. It requires exactly the declared number of records to fill exactly the declared size. Only an archive that
passes can be handed to ``zipfile.ZipFile``, whose work is then bounded by the same two numbers.
"""
from __future__ import annotations

import io
import struct
from dataclasses import dataclass

_EOCD_SIG = b"PK\x05\x06"
_CD_SIG = b"PK\x01\x02"
_ZIP64_LOCATOR_SIG = b"PK\x06\x07"
_EOCD = struct.Struct("<4s4H2LH")                 # same layout zipfile uses
_CD = struct.Struct("<4s4B4HL2L5H2L")
_EOCD_SIZE = _EOCD.size                           # 22
_CD_SIZE = _CD.size                               # 46
_LOCATOR_SIZE = 20
_MAX_COMMENT = 1 << 16
_ZIP64_ID = 0x0001
_U16, _U32 = 0xFFFF, 0xFFFFFFFF


class ZipMetadataError(ValueError):
    """The archive's own metadata is refused. ``reason`` is one of ``malformed``, ``zip64``, ``entries``, ``size``."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ZipSummary:
    entries: int
    directory_bytes: int


def _end_record(fp):
    """The end record exactly as ``zipfile._EndRecData`` selects it: ``(fields, position)`` or None."""
    fp.seek(0, io.SEEK_END)
    filesize = fp.tell()
    if filesize < _EOCD_SIZE:
        return None
    fp.seek(filesize - _EOCD_SIZE)
    tail = fp.read(_EOCD_SIZE)
    if len(tail) == _EOCD_SIZE and tail[:4] == _EOCD_SIG and tail[-2:] == b"\x00\x00":
        return _EOCD.unpack(tail), filesize - _EOCD_SIZE
    start = max(filesize - _MAX_COMMENT - _EOCD_SIZE, 0)
    fp.seek(start)
    window = fp.read(filesize - start)
    found = window.rfind(_EOCD_SIG)
    if found < 0:
        return None
    record = window[found:found + _EOCD_SIZE]
    if len(record) != _EOCD_SIZE:
        return None
    return _EOCD.unpack(record), start + found


def _has_zip64_extra(extra):
    pos = 0
    while pos + 4 <= len(extra):
        ident, length = struct.unpack_from("<HH", extra, pos)
        if ident == _ZIP64_ID:
            return True
        pos += 4 + length
    return False


def inspect_zip(source, *, max_entries, max_directory_bytes):
    """Validate a ZIP's end record and central directory against bounds; ``ZipSummary`` or ``ZipMetadataError``.

    ``source`` is a seekable binary file object or ``bytes``. Memory use is bounded by ``max_directory_bytes`` plus the
    64 KiB end-record window, whatever the archive claims. The position of ``source`` is left unspecified."""
    fp = io.BytesIO(source) if isinstance(source, (bytes, bytearray, memoryview)) else source
    try:
        located = _end_record(fp)
        if located is None:
            raise ZipMetadataError("malformed")
        (_sig, _disk, _start_disk, _entries_here, entries, size_cd, offset_cd, _comment), position = located
        if position >= _LOCATOR_SIZE:
            fp.seek(position - _LOCATOR_SIZE)
            if fp.read(4) == _ZIP64_LOCATOR_SIG:
                raise ZipMetadataError("zip64")
        if entries == _U16 or size_cd == _U32 or offset_cd == _U32:
            raise ZipMetadataError("zip64")
        if entries > max_entries:
            raise ZipMetadataError("entries")
        if size_cd > max_directory_bytes:
            raise ZipMetadataError("size")
        start = position - size_cd
        if start < 0 or (entries == 0) != (size_cd == 0):
            raise ZipMetadataError("malformed")
        count = _walk_directory(fp, start, size_cd, max_entries)
    except ZipMetadataError:
        raise
    except (OSError, ValueError, struct.error, OverflowError, MemoryError):
        raise ZipMetadataError("malformed") from None
    if count != entries:
        raise ZipMetadataError("malformed")
    return ZipSummary(count, size_cd)


def _read_exact(fp, count):
    data = fp.read(count)
    if len(data) != count:
        raise ZipMetadataError("malformed")
    return data


def _walk_directory(fp, start, size_cd, max_entries):
    """Stream the central records at ``start``: exactly ``size_cd`` bytes of whole records. Returns their number."""
    fp.seek(start)
    pos, count = 0, 0
    while pos < size_cd:
        if size_cd - pos < _CD_SIZE:
            raise ZipMetadataError("malformed")
        fields = _CD.unpack(_read_exact(fp, _CD_SIZE))
        if fields[0] != _CD_SIG:
            raise ZipMetadataError("malformed")
        compress_size, file_size = fields[10], fields[11]
        name_length, extra_length, comment_length = fields[12], fields[13], fields[14]
        header_offset = fields[18]
        if _U32 in (compress_size, file_size, header_offset):
            raise ZipMetadataError("zip64")
        end = pos + _CD_SIZE + name_length + extra_length + comment_length
        if end > size_cd:
            raise ZipMetadataError("malformed")
        if extra_length:
            fp.seek(name_length, io.SEEK_CUR)
            if _has_zip64_extra(_read_exact(fp, extra_length)):
                raise ZipMetadataError("zip64")
            fp.seek(comment_length, io.SEEK_CUR)
        else:
            fp.seek(name_length + comment_length, io.SEEK_CUR)
        count += 1
        if count > max_entries:
            raise ZipMetadataError("entries")
        pos = end
    return count
