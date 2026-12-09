"""Read-only discovery of where an installed add-on came from (D-039).

Kodi records the repository an add-on was installed from in the ``origin`` column of the ``installed`` table of its
add-ons database. That is evidence, not authority: it only names which installed repository's metadata to consult, and
every archive taken from any source must still equal the installed content before it is accepted. The other helpers
read the user's File Manager sources and classify repository-only add-ons from verified ``addon.xml`` metadata.

Nothing here touches the network, writes anything, or returns a path or a URL beyond the configured source strings,
which are validated again before any use.
"""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import xml.etree.ElementTree as ET
from typing import Dict, Tuple

ORIGIN_DB_MAX_ROWS = 5000
SOURCES_MAX_BYTES = 1024 * 1024
SOURCES_MAX_COUNT = 32
_ADDON_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_ADDON_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+~-]{0,63}")

# Extension points a repository-only add-on may declare. Anything else (a script, a service, a plugin, a module,
# a skin, a program entry) means the add-on does more than carry repository metadata.
REPOSITORY_ONLY_POINTS = frozenset({"xbmc.addon.repository", "xbmc.addon.metadata", "kodi.addon.metadata"})


def read_installed_origins(database_path: str) -> Dict[str, str]:
    """Map add-on id to the repository id Kodi recorded as its origin. Empty when it cannot be read safely.

    The database is opened read-only through a URI. It is refused unless it is a regular file that is not a
    symbolic link. Any error means "no origin evidence", never a guess.
    """
    try:
        info = os.lstat(database_path)
        if not stat.S_ISREG(info.st_mode):
            return {}
        uri = "file:" + database_path.replace("?", "%3f").replace("#", "%23") + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=2.0)
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {}
    try:
        rows = connection.execute(
            "SELECT addonID, origin FROM installed WHERE origin != '' LIMIT ?", (ORIGIN_DB_MAX_ROWS,)
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        connection.close()
    result: Dict[str, str] = {}
    for addon_id, origin in rows:
        if (isinstance(addon_id, str) and isinstance(origin, str)
                and _ADDON_ID.fullmatch(addon_id) and _ADDON_ID.fullmatch(origin)):
            result[addon_id] = origin
    return result


def read_file_sources(sources_xml_path: str) -> Tuple[str, ...]:
    """Distinct ``sources/files/source/path`` values of the configured File Manager sources, bounded and unvalidated.

    Only strings that could be an HTTPS directory or an absolute local directory are returned; the caller validates
    each one again before using it. ``special://``, network-share and other schemes are ignored.
    """
    try:
        info = os.lstat(sources_xml_path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > SOURCES_MAX_BYTES:
            return ()
        with open(sources_xml_path, "rb") as handle:
            data = handle.read(SOURCES_MAX_BYTES + 1)
        if len(data) > SOURCES_MAX_BYTES or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            return ()
        root = ET.fromstring(data)
    except (OSError, ET.ParseError, ValueError):
        return ()
    # Only File Manager sources are candidates: sources/files/source/path. Video, music, picture and program
    # sources are media locations, never places to look for add-on archives, and are never contacted.
    found = []
    if root.tag != "sources":
        return ()
    for files in root.findall("files"):
        for source in files.findall("source"):
            path = source.find("path")
            text = (path.text or "").strip() if path is not None else ""
            if not text or text in found:
                continue
            if text.startswith("https://") or (text.startswith("/") and "://" not in text):
                found.append(text)
            if len(found) >= SOURCES_MAX_COUNT:
                return tuple(found)
    return tuple(found)


def is_repository_only(addon_xml: bytes, addon_id: str, version: str) -> bool:
    """True when verified ``addon.xml`` metadata names exactly this add-on and declares only repository metadata.

    The decision rests on the declared extension points, not on the id beginning with ``repository.``.
    """
    if (not isinstance(addon_xml, bytes) or not addon_xml or b"<!DOCTYPE" in addon_xml or b"<!ENTITY" in addon_xml
            or not _ADDON_ID.fullmatch(addon_id or "") or not _ADDON_VERSION.fullmatch(version or "")):
        return False
    try:
        root = ET.fromstring(addon_xml)
    except ET.ParseError:
        return False
    if root.tag != "addon" or root.get("id") != addon_id or root.get("version") != version:
        return False
    points = [item.get("point") for item in root.findall("extension")]
    return ("xbmc.addon.repository" in points
            and all(point in REPOSITORY_ONLY_POINTS for point in points)
            and not any(item.get("library") for item in root.findall("extension")))
