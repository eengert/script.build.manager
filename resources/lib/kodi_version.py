"""Kodi 21.3 add-on version semantics (``xbmc/addons/AddonVersion.cpp``) and its dependency-compatibility rule.

D-054 must judge whether replacing an installed add-on keeps the add-ons that import it working. Kodi decides that
with ``CAddonInfo::MeetsVersion``; a simplified "greater or equal" comparison is not the same rule, so the real
one is ported here and checked against the compiled C++ source in the tests.

Kodi's version syntax is Debian-like: ``[epoch:]upstream[-revision]``, compared component by component, with ``~``
sorting before everything. An empty or invalid version is ``0.0.0``. Nothing here raises on odd text, because Kodi
itself never does: it normalises. Callers that must *refuse* unparseable input check the text before comparing.
"""
from __future__ import annotations

from typing import Tuple

_VALID = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.+_@~")
_LONG_MAX = 2 ** 63 - 1                      # C ``strtol`` saturates instead of overflowing


def _isdigit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _ascii_lower(text: str) -> str:
    return "".join(chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch for ch in text)


def _strtol_at(text: str, index: int) -> Tuple[int, int]:
    """C ``strtol(text + index, &end, 10)``: optional white space and sign, then digits.

    Returns ``(value, index after the number)``; with no digits it is ``(0, index)``, like ``strtol`` leaving ``end``
    at the start. Note that Kodi calls it even when the other string is exhausted, so a sign is consumed there too
    (``"1.+0"`` equals ``"1."`` in Kodi).
    """
    start = index
    while index < len(text) and text[index] in " \t\n\v\f\r":
        index += 1
    negative = False
    if index < len(text) and text[index] in "+-":
        negative = text[index] == "-"
        index += 1
    first = index
    while index < len(text) and _isdigit(text[index]):
        index += 1
    if index == first:
        return 0, start
    value = min(int(text[first:index]), _LONG_MAX)
    return (-value if negative else value), index


def _strtol_prefix(text: str) -> int:
    """``strtol(text, nullptr, 10)``: the value of the leading number, 0 when there is none."""
    return _strtol_at(text, 0)[0]


def _as_int32(value: int) -> int:
    """Kodi keeps the epoch in a 32-bit ``int`` that ``strtol``'s ``long`` result is narrowed into."""
    return (value + 2 ** 31) % 2 ** 32 - 2 ** 31


def _compare_component(a: str, b: str) -> int:
    """``CAddonVersion::CompareComponent``: -1, 0 or 1."""
    i = j = 0
    while i < len(a) and j < len(b):
        while i < len(a) and j < len(b) and not _isdigit(a[i]) and not _isdigit(b[j]):
            if a[i] != b[j]:
                if a[i] == "~":
                    return -1
                if b[j] == "~":
                    return 1
                return -1 if a[i] < b[j] else 1
            i += 1
            j += 1
        if i < len(a) and j < len(b) and (not _isdigit(a[i]) or not _isdigit(b[j])):
            if a[i] == "~":
                return -1
            if b[j] == "~":
                return 1
            return -1 if _isdigit(a[i]) else 1
        num_a, i = _strtol_at(a, i)
        num_b, j = _strtol_at(b, j)
        if num_a != num_b:
            return -1 if num_a < num_b else 1
    if i >= len(a) and j >= len(b):
        return 0
    if i < len(a):
        return -1 if a[i] == "~" else 1
    return 1 if b[j] == "~" else -1


class KodiVersion:
    """One parsed add-on version with Kodi's ordering."""

    __slots__ = ("epoch", "upstream", "revision")

    def __init__(self, text: str = ""):
        upstream = "0.0.0" if not text else _ascii_lower(text)
        epoch, revision = 0, ""
        if ":" in upstream:
            epoch = _as_int32(_strtol_prefix(upstream))
            upstream = upstream.split(":", 1)[1]
        if "-" in upstream:
            upstream, revision = upstream.split("-", 1)
            if any(ch not in _VALID for ch in revision):
                revision = ""
        if any(ch not in _VALID for ch in upstream):
            upstream = "0.0.0"
        self.epoch, self.upstream, self.revision = epoch, upstream, revision

    def _cmp(self, other: "KodiVersion") -> int:
        if self.epoch != other.epoch:
            return -1 if self.epoch < other.epoch else 1
        result = _compare_component(self.upstream, other.upstream)
        if result:
            return result
        return _compare_component(self.revision, other.revision)

    def __lt__(self, other: "KodiVersion") -> bool:
        return self._cmp(other) < 0

    def __le__(self, other: "KodiVersion") -> bool:
        return self._cmp(other) <= 0

    def __gt__(self, other: "KodiVersion") -> bool:
        return not self <= other

    def __ge__(self, other: "KodiVersion") -> bool:
        return not self < other

    def __eq__(self, other: object) -> bool:
        return isinstance(other, KodiVersion) and self._cmp(other) == 0

    __hash__ = None                          # equal versions can be spelled differently; never a dict key


def compare(a: str, b: str) -> int:
    """-1, 0 or 1 as Kodi orders the two versions."""
    return KodiVersion(a)._cmp(KodiVersion(b))


def versions_equal(a, b) -> bool:
    """Do two version *texts* name the same version to Kodi? Kodi reports versions normalised (lower case, ...),
    while a package or ``addon.xml`` carries the author's spelling, so a raw ``==`` can disagree with Kodi.

    ``None`` (no such add-on) and ``""`` (a directory with no readable version) equal only themselves, so an absent
    or anonymous directory can never be mistaken for a version, even ``0.0.0``."""
    if a is None or b is None or a == "" or b == "":
        return a == b
    return a == b or compare(a, b) == 0


def meets_version(dependency_version: str, dependency_abi_floor: str, import_minversion: str, import_version: str
                  ) -> bool:
    """``CAddonInfo::MeetsVersion(versionMin, version)`` for a dependency at ``dependency_version`` that declares
    ``dependency_abi_floor`` (its ``<backwards-compatibility abi>``).

    An importing add-on's ``<import minversion version>`` is satisfied when BOTH ends hold: the dependency is not
    older than the importer's ``minversion``, and the dependency's ABI floor is not newer than the ``version`` the
    importer was written against. Kodi: ``!(versionMin > m_version || version < m_minversion)``.
    """
    return not (KodiVersion(import_minversion) > KodiVersion(dependency_version)
                or KodiVersion(import_version) < KodiVersion(dependency_abi_floor))
