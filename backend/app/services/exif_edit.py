"""Change single EXIF fields of a JPEG and leave every other byte alone.

Rebuilding the whole EXIF block loses what the library does not know: maker
notes, unknown tags, damaged fields. Here the new directory goes behind the
existing data, which keeps its place, so everything else stays readable exactly
as before. Data that does not add up raises ``ValueError``; nothing is written.
"""

from __future__ import annotations

import struct
from collections.abc import Callable

DATE_TIME, XP_KEYWORDS = 0x0132, 0x9C9E
DATE_TIME_ORIGINAL, DATE_TIME_DIGITIZED = 0x9003, 0x9004
_EXIF_POINTER, _GPS_POINTER, _INTEROP_POINTER = 0x8769, 0x8825, 0xA005
_SUB_DIRECTORIES, _THUMBNAIL, _STRIPS = 0x014A, (0x0201, 0x0202), {0x0111, 0x0117, 0x0144, 0x0145}
_POINTERS = {_EXIF_POINTER, _GPS_POINTER, _INTEROP_POINTER}
_BYTE, _ASCII, _LONG, _UTF8 = 1, 2, 4, 129
_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, _UTF8: 1}

_HEADER = b"Exif\x00\x00"
_EMPTY = b"MM\x00\x2a\x00\x00\x00\x08\x00\x00\x00\x00\x00\x00"

Fields = dict[int, tuple[int, bytes]]


def _exif_segment(jpeg: bytes) -> tuple[int, int, bytes]:
    """Start and end of the EXIF segment and its content; an empty one without."""
    if jpeg[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    position = place = 2
    found: tuple[int, int, bytes] | None = None
    while jpeg[position : position + 2] != b"\xff\xda":
        marker, length = struct.unpack_from(">HH", jpeg, position)
        end = position + 2 + length
        if marker < 0xFFC0 or length < 2 or end > len(jpeg):
            raise ValueError("damaged JPEG header")
        content = jpeg[position + 4 : end]
        if marker == 0xFFE1 and content.startswith(_HEADER):
            if found is not None:
                raise ValueError("more than one EXIF block")
            found = position, end, content[len(_HEADER) :]
        elif marker == 0xFFE2 and content.startswith(b"MPF\x00"):
            # It records where the other pictures of the file start.
            raise ValueError("more than one picture")
        elif marker == 0xFFE0 and position == place:
            place = end
        position = end
    return found or (place, place, _EMPTY)


class _Tiff:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.order = {b"II": "<", b"MM": ">"}.get(data[:2], "")
        if not self.order or self.read("H", 2) != 42:
            raise ValueError("damaged EXIF header")

    def read(self, kind: str, offset: int) -> int:
        value: int = struct.unpack_from(self.order + kind, self.data, offset)[0]
        return value

    def directory(self, offset: int) -> tuple[list[tuple[int, bytes]], bytes]:
        """The raw entries of one directory and what follows it.

        That is the pointer to the thumbnail's directory after the first one.
        Programs often leave it out elsewhere, so nothing else may rely on it.
        """
        start, count = offset + 2, self.read("H", offset)
        end = start + 12 * count
        if offset < 8 or end > len(self.data):
            raise ValueError("damaged EXIF directory")
        entries = [
            (self.read("H", at), self.data[at + 2 : at + 12]) for at in range(start, end, 12)
        ]
        return entries, self.data[end : end + 4]

    def check(self) -> None:
        """Every field must lie inside the block, before anything is added to it.

        A pointer that leads behind the end would find the new bytes there, and
        a program would show them as the camera's name.
        """
        first = self.read("I", 4)
        following = self.directory(first)[1]
        waiting, seen = [first], set[int]()
        if thumbnails := struct.unpack(self.order + "I", following)[0]:
            waiting.append(thumbnails)
        while waiting:
            offset = waiting.pop()
            if offset in seen:
                raise ValueError("EXIF directory leads back to itself")
            seen.add(offset)
            entries, following = self.directory(offset)
            if offset == thumbnails and struct.unpack(self.order + "I", following)[0]:
                raise ValueError("EXIF thumbnail of an unusual kind")
            if _STRIPS & {tag for tag, _ in entries}:
                raise ValueError("EXIF block with raw picture data")
            for tag, raw in entries:
                kind, count, place = struct.unpack(self.order + "HII", raw)
                size = _SIZES.get(kind, 1) * count
                if size > 4 and (place < 8 or place + size > len(self.data)):
                    raise ValueError("EXIF field outside its block")
                if tag in _POINTERS:
                    waiting.append(place)
                elif tag == _SUB_DIRECTORIES:
                    raise ValueError("EXIF directories of an unusual kind")
            thumbnail = [
                struct.unpack_from(self.order + "I", raw, 6)[0]
                for wanted in _THUMBNAIL
                for tag, raw in entries
                if tag == wanted
            ]
            if sum(thumbnail) > len(self.data):
                raise ValueError("thumbnail outside the EXIF block")

    def value(self, entries: list[tuple[int, bytes]], tag: int, kinds: set[int]) -> bytes | None:
        """The content of a field, None without one."""
        raw = [entry for number, entry in entries if number == tag]
        if not raw:
            return None
        kind, count = struct.unpack_from(self.order + "HI", raw[0])
        if len(raw) > 1 or kind not in kinds:
            raise ValueError("unexpected EXIF field")
        size = _SIZES[kind] * count
        if size <= 4:
            return raw[0][6 : 6 + size]
        offset = struct.unpack_from(self.order + "I", raw[0], 6)[0]
        if offset < 8 or offset + size > len(self.data):
            raise ValueError("EXIF field outside its block")
        return self.data[offset : offset + size]

    def _append(self, content: bytes) -> int:
        self.data += b"\x00" * (len(self.data) % 2)
        offset = len(self.data)
        self.data += content
        return offset

    def rewrite(self, entries: list[tuple[int, bytes]], following: bytes, fields: Fields) -> int:
        """Append the directory with ``fields`` set and return where it starts."""
        kept = [entry for entry in entries if entry[0] not in fields]
        for tag, (kind, content) in fields.items():
            inline = (
                content.ljust(4, b"\x00")
                if len(content) <= 4
                else struct.pack(self.order + "I", self._append(content))
            )
            count = len(content) // _SIZES[kind]
            kept.append((tag, struct.pack(self.order + "HI", kind, count) + inline))
        kept.sort(key=lambda entry: entry[0])
        packed = b"".join(struct.pack(self.order + "H", tag) + raw for tag, raw in kept)
        return self._append(struct.pack(self.order + "H", len(kept)) + packed + following)


def _changed(jpeg: bytes, change: Callable[[_Tiff], None]) -> bytes:
    try:
        start, end, content = _exif_segment(jpeg)
        tiff = _Tiff(content)
        tiff.check()
        change(tiff)
    except struct.error as exc:
        raise ValueError("damaged EXIF") from exc
    block = _HEADER + tiff.data
    if len(block) + 2 > 0xFFFF:
        raise ValueError("no room left in the EXIF block")
    segment = b"\xff\xe1" + struct.pack(">H", len(block) + 2) + block
    return jpeg[:start] + segment + jpeg[end:]


def _point_to(tiff: _Tiff, offset: int) -> None:
    tiff.data = tiff.data[:4] + struct.pack(tiff.order + "I", offset) + tiff.data[8:]


def _text(content: bytes | None) -> str:
    return (content or b"").decode("utf-16-le").rstrip("\x00")


def with_keywords(jpeg: bytes, merge: Callable[[list[str]], list[str]]) -> bytes:
    """Add keywords to those the photo has."""

    def change(tiff: _Tiff) -> None:
        entries, following = tiff.directory(tiff.read("I", 4))
        existing = _text(tiff.value(entries, XP_KEYWORDS, {_BYTE, 7}))
        words = merge([word for word in existing.split(";") if word.strip()])
        fields: Fields = {
            XP_KEYWORDS: (_BYTE, ";".join(words).encode("utf-16-le") + b"\x00\x00"),
        }
        _point_to(tiff, tiff.rewrite(entries, following, fields))

    return _changed(jpeg, change)


def with_dates(jpeg: bytes, date: str) -> bytes:
    """Set the three dates of a photo."""
    value = (_ASCII, date.encode("ascii") + b"\x00")

    def change(tiff: _Tiff) -> None:
        entries, following = tiff.directory(tiff.read("I", 4))
        pointer = tiff.value(entries, _EXIF_POINTER, {_LONG})
        inner = (
            []
            if pointer is None
            else tiff.directory(struct.unpack(tiff.order + "I", pointer)[0])[0]
        )
        dates: Fields = {DATE_TIME_ORIGINAL: value, DATE_TIME_DIGITIZED: value}
        offset = tiff.rewrite(inner, b"\x00" * 4, dates)
        fields = {DATE_TIME: value, _EXIF_POINTER: (_LONG, struct.pack(tiff.order + "I", offset))}
        _point_to(tiff, tiff.rewrite(entries, following, fields))

    return _changed(jpeg, change)
