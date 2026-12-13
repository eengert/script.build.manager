"""Verified source paths for add-ons installed by a frozen Build Manager run.

The resolver accepts installation identity only. It always derives the source
path from Kodi's active ``special://home/addons`` root and a validated add-on
ID; public manifest data never supplies an executable path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
import re
from pathlib import Path
from pathlib import PurePosixPath
from typing import Callable, Optional
import xml.etree.ElementTree as ET

from resources.lib.readonly_io import read_regular_file


_ADDON_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
_UUID = re.compile(r"^[0-9a-fA-F-]{36}$")
_MAX_ADDON_XML_BYTES = 1024 * 1024
_SOURCE_VERIFICATION_TOKEN = object()


class InstalledAddonSourceError(ValueError):
    """Safe, bounded failure to resolve one managed installed source."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ManagedAddonSourceIdentity:
    """Identity copied from a validated frozen resolution record."""

    addon_id: str
    version: str
    artifact_sha256: str
    artifact_size: Optional[int]
    frozen_transaction_id: str
    manifest_fingerprint: str
    installed_metadata_sha256: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.addon_id, str) or not _ADDON_ID.fullmatch(self.addon_id):
            raise ValueError("managed source add-on ID is invalid")
        if not isinstance(self.version, str) or not self.version or len(self.version) > 128:
            raise ValueError("managed source version is invalid")
        if self.installed_metadata_sha256 != "":
            if (not isinstance(self.installed_metadata_sha256, str)
                    or not _SHA256.fullmatch(self.installed_metadata_sha256)
                    or self.artifact_sha256 != "" or self.artifact_size is not None):
                raise ValueError("retained source descriptor identity is invalid")
        elif (not isinstance(self.artifact_sha256, str) or not _SHA256.fullmatch(self.artifact_sha256)
              or type(self.artifact_size) is not int or self.artifact_size <= 0):
            raise ValueError("managed source artifact identity is invalid")
        if not isinstance(self.frozen_transaction_id, str) or not _UUID.fullmatch(self.frozen_transaction_id):
            raise ValueError("managed source transaction identity is invalid")
        if not isinstance(self.manifest_fingerprint, str) or not _FINGERPRINT.fullmatch(self.manifest_fingerprint):
            raise ValueError("managed source manifest identity is invalid")

    @classmethod
    def from_resolution(cls, record, transaction):
        from resources.lib.frozen_resolution import InstallResolution

        if (record.resolution not in (InstallResolution.EXACT, InstallResolution.RETAINED)
                or (record.resolution is InstallResolution.RETAINED and record.installed_origin != "home")):
            raise ValueError("managed source resolution does not identify a home add-on")
        return cls(record.addon_id, record.resolved_version, record.artifact_sha256, record.artifact_size,
                   transaction.transaction_id, transaction.manifest_fingerprint,
                   record.installed_metadata_sha256)


@dataclass(frozen=True, repr=False)
class VerifiedInstalledAddonSource:
    """Canonical Kodi add-on source tied to the transaction's resolution.

    An exact source carries the archive identity recorded by BM-022. A
    retained source carries the verified installed descriptor identity.
    """

    addon_id: str
    version: str
    installed_root: Path
    addons_root: Path
    artifact_sha256: str
    artifact_size: Optional[int]
    frozen_transaction_id: str
    manifest_fingerprint: str
    _verification_token: object = field(default=None, repr=False, compare=False)
    installed_metadata_sha256: str = ""
    _descriptor_xml: bytes = field(default=b"", repr=False, compare=False)

    @property
    def verified(self) -> bool:
        return self._verification_token is _SOURCE_VERIFICATION_TOKEN

    def safe_dict(self) -> dict:
        result = {
            "addon_id": self.addon_id,
            "version": self.version,
            "artifact_sha256": self.artifact_sha256,
            "artifact_size": self.artifact_size,
            "frozen_transaction_id": self.frozen_transaction_id,
            "manifest_fingerprint": self.manifest_fingerprint,
            "verified": self.verified,
        }
        if self.installed_metadata_sha256:
            result["installed_metadata_sha256"] = self.installed_metadata_sha256
        return result

    def revalidate(self) -> "VerifiedInstalledAddonSource":
        """Repeat path and add-on metadata checks immediately before import."""
        if not self.verified:
            raise InstalledAddonSourceError(
                "INSTALLED_SOURCE_UNVERIFIED", "installed add-on source is not verified"
            )
        identity = ManagedAddonSourceIdentity(
            self.addon_id,
            self.version,
            self.artifact_sha256,
            self.artifact_size,
            self.frozen_transaction_id,
            self.manifest_fingerprint,
            self.installed_metadata_sha256,
        )
        return _resolve_under_root(identity, self.addons_root, canonical_root=self.addons_root)

    def dependency_edges(self):
        """Use the same verified descriptor bytes that established source identity."""
        from resources.lib.frozen import _parse_dependency_edges

        return _parse_dependency_edges(self.revalidate()._descriptor_xml, self.addon_id)

    def python_module_roots(self) -> tuple[Path, ...]:
        """Return Python module roots declared by this verified package.

        The roots are read from the verified installed ``addon.xml`` and must
        resolve to real directories below that add-on's canonical install
        root. Public manifest paths are never involved.
        """
        verified = self.revalidate()
        metadata = ET.fromstring(verified._descriptor_xml)
        roots = []
        for extension in metadata.findall("extension"):
            if extension.get("point") != "xbmc.python.module":
                continue
            library = extension.get("library")
            if not isinstance(library, str) or not library:
                raise InstalledAddonSourceError(
                    "PYTHON_MODULE_ROOT_INVALID",
                    "managed Python module root is not declared",
                )
            roots.append(_canonical_addon_descendant(verified.installed_root, library))
        if not roots:
            raise InstalledAddonSourceError(
                "PYTHON_MODULE_ROOT_MISSING",
                "managed add-on does not declare a Python module root",
            )
        if len(roots) != len(set(roots)):
            raise InstalledAddonSourceError(
                "PYTHON_MODULE_ROOT_INVALID",
                "managed add-on declares duplicate Python module roots",
            )
        return tuple(roots)

    def resources_lib_root(self) -> Path:
        """Return Red Light's canonical ``resources/lib`` import root."""
        verified = self.revalidate()
        expected = _canonical_addon_descendant(
            verified.installed_root, "resources/lib"
        )
        if expected not in verified.python_module_roots():
            raise InstalledAddonSourceError(
                "PYTHON_MODULE_ROOT_MISMATCH",
                "managed add-on Python module declaration does not match resources/lib",
            )
        return expected


def _resolve_under_root(
    identity: ManagedAddonSourceIdentity,
    addons_root: Path,
    *,
    canonical_root: Optional[Path] = None,
) -> VerifiedInstalledAddonSource:
    try:
        root_text = str(addons_root)
        if not root_text or "://" in root_text:
            raise ValueError("Kodi add-ons root must be a local path")
        root = Path(root_text).resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise InstalledAddonSourceError(
            "KODI_ADDONS_ROOT_UNAVAILABLE", "Kodi add-ons root is unavailable"
        ) from exc
    if not root.is_dir() or (canonical_root is not None and root != canonical_root):
        raise InstalledAddonSourceError(
            "KODI_ADDONS_ROOT_UNAVAILABLE", "Kodi add-ons root is unavailable"
        )

    expected_root = root / identity.addon_id
    try:
        installed_root = expected_root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise InstalledAddonSourceError(
            "INSTALLED_ADDON_SOURCE_MISSING", "managed installed add-on source is missing"
        ) from exc
    if (
        not expected_root.is_dir()
        or expected_root.is_symlink()
        or installed_root != expected_root
        or installed_root.parent != root
    ):
        raise InstalledAddonSourceError(
            "INSTALLED_ADDON_SOURCE_OUTSIDE_ROOT",
            "managed installed add-on source is outside Kodi's add-ons root",
        )

    addon_xml = installed_root / "addon.xml"
    try:
        if addon_xml.is_symlink() or addon_xml.resolve(strict=True).parent != installed_root:
            raise InstalledAddonSourceError(
                "INSTALLED_ADDON_XML_OUTSIDE_ROOT",
                "managed add-on metadata is outside its installed root",
            )
        from resources.lib.frozen import _open_canonical_directory

        fd = _open_canonical_directory(installed_root)
        try:
            raw_xml = read_regular_file("addon.xml", limit=_MAX_ADDON_XML_BYTES, dir_fd=fd)
        finally:
            os.close(fd)
        if raw_xml is None:
            raise InstalledAddonSourceError(
                "INSTALLED_ADDON_XML_INVALID", "managed add-on metadata is unavailable"
            )
        if (identity.installed_metadata_sha256
                and hashlib.sha256(raw_xml).hexdigest() != identity.installed_metadata_sha256):
            raise InstalledAddonSourceError(
                "INSTALLED_ADDON_METADATA_CHANGED", "retained add-on descriptor differs from the frozen record"
            )
        from resources.lib.addon_zip import _NoDTD
        metadata = ET.fromstring(raw_xml, parser=ET.XMLParser(target=_NoDTD()))
    except InstalledAddonSourceError:
        raise
    except (OSError, RuntimeError, ET.ParseError, ValueError) as exc:
        raise InstalledAddonSourceError(
            "INSTALLED_ADDON_XML_INVALID", "managed add-on metadata is invalid"
        ) from exc
    if metadata.tag != "addon" or metadata.get("id") != identity.addon_id:
        raise InstalledAddonSourceError(
            "INSTALLED_ADDON_ID_MISMATCH", "installed add-on ID does not match the frozen record"
        )
    from resources.lib.kodi_version import versions_equal
    declared_version = metadata.get("version")
    version_matches = (versions_equal(declared_version, identity.version)
                       if identity.installed_metadata_sha256
                       else declared_version == identity.version)
    if not version_matches:
        raise InstalledAddonSourceError(
            "INSTALLED_ADDON_VERSION_MISMATCH",
            "installed add-on version does not match the frozen record",
        )
    return VerifiedInstalledAddonSource(
        identity.addon_id,
        identity.version,
        installed_root,
        root,
        identity.artifact_sha256,
        identity.artifact_size,
        identity.frozen_transaction_id,
        identity.manifest_fingerprint,
        _SOURCE_VERIFICATION_TOKEN,
        identity.installed_metadata_sha256,
        raw_xml,
    )


def _canonical_addon_descendant(installed_root: Path, relative_path: str) -> Path:
    """Resolve a declared package directory while rejecting path/symlink escapes."""
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or "\\" in relative_path
        or ":" in relative_path
    ):
        raise InstalledAddonSourceError(
            "PYTHON_MODULE_ROOT_INVALID", "managed Python module root is invalid"
        )
    posix = PurePosixPath(relative_path)
    parts = tuple(part for part in posix.parts if part not in ("", "."))
    if posix.is_absolute() or not parts or any(part == ".." for part in parts):
        raise InstalledAddonSourceError(
            "PYTHON_MODULE_ROOT_INVALID", "managed Python module root is invalid"
        )
    current = installed_root
    try:
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise InstalledAddonSourceError(
                    "PYTHON_MODULE_ROOT_OUTSIDE_ROOT",
                    "managed Python module root is outside its installed add-on",
                )
        canonical = current.resolve(strict=True)
        canonical.relative_to(installed_root)
    except InstalledAddonSourceError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise InstalledAddonSourceError(
            "PYTHON_MODULE_ROOT_UNAVAILABLE",
            "managed Python module root is unavailable",
        ) from exc
    if not canonical.is_dir():
        raise InstalledAddonSourceError(
            "PYTHON_MODULE_ROOT_UNAVAILABLE",
            "managed Python module root is unavailable",
        )
    return canonical


class InstalledAddonSourceResolver:
    """Resolve a frozen identity below the active Kodi add-ons directory."""

    def __init__(self, addons_root_provider: Callable[[], str | Path]):
        self._addons_root_provider = addons_root_provider

    def resolve(
        self, identity: ManagedAddonSourceIdentity
    ) -> VerifiedInstalledAddonSource:
        if not isinstance(identity, ManagedAddonSourceIdentity):
            raise InstalledAddonSourceError(
                "INSTALLED_SOURCE_IDENTITY_INVALID", "managed source identity is invalid"
            )
        try:
            root = self._addons_root_provider()
        except Exception as exc:
            raise InstalledAddonSourceError(
                "KODI_ADDONS_ROOT_UNAVAILABLE", "Kodi add-ons root is unavailable"
            ) from exc
        return _resolve_under_root(identity, root)


class KodiInstalledAddonSourceResolver(InstalledAddonSourceResolver):
    """Runtime resolver deriving its root from Kodi VFS, never the manifest."""

    def __init__(self, path_translator: Optional[Callable[[str], str]] = None):
        def _addons_root() -> str:
            translate = path_translator
            if translate is None:
                import xbmcvfs
                translate = xbmcvfs.translatePath
            return translate("special://home/addons")

        super().__init__(_addons_root)


@dataclass(frozen=True, repr=False)
class PrivateResourceOwnerContext:
    """In-memory proof supplied by Build Manager to a lifecycle resource."""

    owner_addon_id: str
    expected_version: str
    registry_version: str
    owner_enabled: bool
    activation_held: bool
    installed_source: VerifiedInstalledAddonSource
    python_dependency_sources: tuple[VerifiedInstalledAddonSource, ...] = ()

    def matches(self, addon_id: str, version: str) -> bool:
        source = self.installed_source
        return bool(
            isinstance(source, VerifiedInstalledAddonSource)
            and source.verified
            and self.owner_addon_id == addon_id
            and self.expected_version == version
            and self.registry_version == version
            and self.owner_enabled is False
            and self.activation_held is True
            and source.addon_id == addon_id
            and source.version == version
            and isinstance(self.python_dependency_sources, tuple)
            and all(
                isinstance(item, VerifiedInstalledAddonSource)
                and item.verified
                and item.frozen_transaction_id == source.frozen_transaction_id
                and item.manifest_fingerprint == source.manifest_fingerprint
                for item in self.python_dependency_sources
            )
            and len({item.addon_id for item in self.python_dependency_sources})
            == len(self.python_dependency_sources)
        )
