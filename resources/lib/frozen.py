"""Frozen-build inventory and capture core (BM-021B).

This module creates immutable software snapshots; it does not install add-ons,
change Kodi settings, or read/write Kodi databases.  Acquisition is limited to
an existing artifact store, exact package-cache ZIPs, the exact official repository
archive, and (D-033) one explicitly authorised, controlled local capture that is used
only when the official index proves the exact original is absent. Installed-directory
zipping is otherwise intentionally absent.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import re
import stat
import unicodedata
import urllib.parse
import weakref
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from resources.lib.addon_zip import case_collision_only
from resources.lib.artifacts import (
    ArtifactMetadata,
    ArtifactStore,
    ArtifactValidationError,
    validate_addon_zip,
)
from resources.lib.dependencies import _is_system_dependency, _strict_version_satisfies
from resources.lib.failure_diagnostics import emit
from resources.lib.official_repository import (
    ARCHIVE_MAX_BYTES,
    OFFICIAL_REPOSITORY_ID,
    BoundedHttpsGetter,
    OfficialRepositoryProvider,
    RepositoryArtifactNotFound,
    RepositoryArtifactRefusal,
    RepositoryArtifactUnavailable,
    RepositoryArtifactUnlisted,
    parse_official_repository_config,
    parse_repository_directories,
    validate_https_directory,
)
from resources.lib import failure_catalog as fc
from resources.lib.failure_catalog import FAILURE_REASONS, safe_detail
from resources.lib.local_capture import (
    LOCAL_CAPTURE_MAX_BYTES,
    LOCAL_CAPTURE_SOURCE,
    LOCAL_REPOSITORY_CAPTURE_SOURCE,
    LocalCaptureRefusal,
    NotRepositoryOnly,
    build_local_capture_zip,
)
from resources.lib.source_discovery import is_repository_only as _is_repository_only_xml
from resources.lib.readonly_io import read_regular_file

if TYPE_CHECKING:
    from resources.lib.frozen_resolution import FrozenBuildRecoverabilitySummary
    from resources.lib.manifest import FrozenInstallPolicy


class RepositoryArtifactMismatch(RepositoryArtifactRefusal):
    """An exact, otherwise valid original whose content differs from the installed copy (D-045).

    The only integrity refusal that may lead to a controlled local capture. It proves nothing about why the files differ."""


class RepositoryArtifactCollision(RepositoryArtifactRefusal):
    """An original whose only structural defect is entry names that differ merely by letter case (D-045).

    The archive stays rejected; this marks it as a representation problem, not a malformed or hostile archive."""


class CaptureError(Exception):
    """Base class for inventory and capture errors."""


class ExclusionAuthorizationVoid(CaptureError):
    """The identities a user authorised to be left out no longer match the installed inventory (D-045)."""


class PlatformBinaryError(CaptureError):
    """An add-on that imports a ``kodi.binary.*`` interface: native, platform-specific code (D-045)."""


class CaptureStatus(str, Enum):
    COMPLETE = "complete"
    INCOMPLETE_ARTIFACT = "incomplete_artifact"
    INCOMPLETE_PROVENANCE = "incomplete_provenance"
    INVALID_PACKAGE = "invalid_package"
    UNSUPPORTED = "unsupported"
    MISSING = "missing"
    SYSTEM = "system"
    PLATFORM_PROVIDED = "platform_provided"


class ProvenanceStatus(str, Enum):
    VERIFIED_REPOSITORY = "verified_repository"
    REPOSITORY_EVIDENCE = "repository_evidence"
    MANUAL_OR_UNKNOWN = "manual_or_unknown"
    UNKNOWN = "unknown"


class InstalledOrigin(str, Enum):
    """Which trusted root an installed add-on's metadata was read from."""

    HOME = "home"
    APPLICATION = "application"


@dataclass(frozen=True)
class InstalledMetadata:
    """Installed addon.xml bytes together with the trusted origin that proved them.

    The origin is assigned only after the trusted root, identity and safe read
    have all succeeded in the same operation. It is never serialized.
    """

    xml_bytes: bytes
    origin: InstalledOrigin


@dataclass(frozen=True)
class DependencyEdge:
    addon_id: str
    min_version: str = ""
    optional: bool = False
    required_by: Tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "addon_id": self.addon_id,
            "min_version": self.min_version,
            "optional": self.optional,
            "required_by": list(self.required_by),
        }


@dataclass(frozen=True)
class ArtifactAcquisition:
    status: CaptureStatus
    metadata: Optional[ArtifactMetadata] = None
    source: str = ""
    error: str = ""
    # True only when the checksum-verified official index proved the exact original is absent
    # and an explicit per-add-on local capture has not been authorised (D-033).
    local_capture_eligible: bool = False
    # Fixed failure vocabulary (see ``FAILURE_REASONS``) and a sanitized, code-authored explanation. Never raw
    # exception text, paths or URLs; neither field takes part in manifest or fingerprint truth.
    reason: str = ""
    detail: str = ""


_REFUSAL_RULES = (
    # (needle in the code-authored refusal wording, reason, fixed detail); first match wins.
    ("case-colliding", "INVALID_ARCHIVE", fc.D_COLLISION),
    ("differs from the", "CONTENT_MISMATCH", fc.D_MISMATCH),
    ("checksum", "CONTENT_MISMATCH", fc.D_CHECKSUM),
    ("size is invalid", "CONTENT_MISMATCH", fc.D_CHECKSUM),
    ("failed exact validation", "INVALID_ARCHIVE", fc.D_DOWNLOAD_INVALID),
    ("archive", "INVALID_ARCHIVE", fc.D_ARCHIVE_BAD),
    ("TLS", "NETWORK", fc.D_TLS),
    ("could not be resolved", "NETWORK", fc.D_DNS),
    ("redirect", "NETWORK", fc.D_REDIRECT),
    ("request failed", "NETWORK", fc.D_TRANSFER),
    ("truncated", "NETWORK", fc.D_TRANSFER),
    ("time budget", "NETWORK", fc.D_TRANSFER),
    ("unexpected status", "NETWORK", fc.D_TRANSFER),
    ("unapproved address", "NETWORK", fc.D_TRANSFER),
    ("response ", "NETWORK", fc.D_TRANSFER),
    ("ambiguous", "SOURCE_REFUSED", fc.D_AMBIGUOUS),
    # Specific explanations instead of the generic refusal (fixed sentences; the message is only matched).
    ("redirected to an unrelated", "NETWORK", fc.D_REDIRECT_UNRELATED),
    ("official repository URL", "SOURCE_REFUSED", fc.D_URL_REFUSED),
    ("official index is invalid", "SOURCE_REFUSED", fc.D_INDEX_INVALID),
    ("repository configuration", "SOURCE_REFUSED", fc.D_REPO_CONFIG),
    ("bundled repository", "SOURCE_REFUSED", fc.D_REPO_CONFIG),
    ("repository datadir", "SOURCE_REFUSED", fc.D_REPO_CONFIG),
    ("repository index", "SOURCE_REFUSED", fc.D_REPO_CONFIG),
    ("repository must declare", "SOURCE_REFUSED", fc.D_REPO_CONFIG),
    ("is not a repository", "SOURCE_REFUSED", fc.D_REPO_CONFIG),
    ("names another add-on", "SOURCE_REFUSED", fc.D_REPO_CONFIG),
    ("exact add-on identity", "SOURCE_REFUSED", fc.D_IDENTITY_INVALID),
    ("platform-provided add-ons", "SOURCE_REFUSED", fc.D_PLATFORM_NEVER),
)
_LOCAL_RULES = (
    ("changed during", fc.D_CONTENT_CHANGED),
    ("private or local-state", fc.D_LOCAL_PRIVATE),
    ("bytecode", fc.D_LOCAL_BYTECODE),
    ("platform-specific", fc.D_LOCAL_BINARY),
    ("size limit", fc.D_LOCAL_SIZE),
    ("safe size", fc.D_LOCAL_SIZE),
    ("symbolic link", fc.D_LOCAL_LINK),
    ("unsupported file type", fc.D_LOCAL_LINK),
    ("link or special file", fc.D_LOCAL_LINK),
)


def classify_refusal(exc) -> Tuple[str, str]:
    """Map a refusal to ``(reason, detail)``. Both come from fixed tables; the exception's wording is only matched
    against needles, never returned, and a foreign exception is never inspected at all."""
    authored = isinstance(exc, (RepositoryArtifactRefusal, LocalCaptureRefusal))
    message = str(exc) if authored else ""
    if isinstance(exc, RepositoryArtifactUnavailable):
        text = str(exc)
        if "unrelated location" in text:
            return "NETWORK", fc.D_REDIRECT_UNRELATED
        return "NETWORK", fc.D_DNS if "resolved" in message or "resolved" in text else fc.D_UNAVAILABLE
    if authored and "stored or cached package" in message:
        return "CONTENT_MISMATCH", fc.D_DIFF_PACKAGE
    if authored and "differs from the" in message:
        found = re.search(r"\[((?:changed|extra|missing)(?:,(?:changed|extra|missing))*)\]$", message)
        kinds = frozenset(found.group(1).split(",")) if found else frozenset()
        return "CONTENT_MISMATCH", fc.MISMATCH_DETAILS.get(kinds, fc.D_MISMATCH)
    for needle, reason, detail in _REFUSAL_RULES:
        if needle in message:
            return reason, detail
    for needle, detail in _LOCAL_RULES:
        if needle in message:
            return "SOURCE_REFUSED", detail
    if "installed add-on" in message:
        return "SOURCE_REFUSED", fc.D_INSTALLED_UNSAFE
    return "SOURCE_REFUSED", fc.D_REFUSED


@dataclass(frozen=True)
class ArtifactFailure:
    """One add-on whose exact original could not be saved: what, which version, why."""
    addon_id: str
    version: str
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class AddonCaptureNode:
    addon_id: str
    version: str
    addon_type: str
    desired_enabled: bool
    provenance: ProvenanceStatus
    provenance_detail: Mapping[str, str] = field(default_factory=dict)
    artifact: Optional[ArtifactMetadata] = None
    dependency_edges: Tuple[DependencyEdge, ...] = ()
    system: bool = False
    optional: bool = False
    status: CaptureStatus = CaptureStatus.COMPLETE
    error: str = ""
    platform_provided: bool = False

    def __post_init__(self) -> None:
        """Reject contradictory combinations at construction, so no path can carry one."""
        if not self.platform_provided:
            if self.status is CaptureStatus.PLATFORM_PROVIDED:
                raise CaptureError("platform-provided status requires the platform marker")
            return
        if self.status is not CaptureStatus.PLATFORM_PROVIDED:
            raise CaptureError("platform-provided add-on must have platform-provided status")
        if self.system:
            raise CaptureError("platform-provided add-on cannot be a system dependency")
        if self.artifact is not None:
            raise CaptureError("platform-provided add-on cannot carry an artifact")
        if not self.addon_id or not self.version or not self.addon_type:
            raise CaptureError("platform-provided add-on requires identity, version and type")

    @property
    def required_dependency_ids(self) -> Tuple[str, ...]:
        return tuple(edge.addon_id for edge in self.dependency_edges if not edge.optional)

    @property
    def optional_dependency_ids(self) -> Tuple[str, ...]:
        return tuple(edge.addon_id for edge in self.dependency_edges if edge.optional)

    @property
    def is_absent_optional_dependency(self) -> bool:
        """Whether this node records an optional dependency absent at capture."""
        return (
            not self.system
            and self.optional
            and self.status is CaptureStatus.MISSING
            and not self.desired_enabled
            and self.artifact is None
        )

    def to_dict(self, schema_version: int = 1) -> dict:
        result = {
            "addon_id": self.addon_id,
            "version": self.version,
            "addon_type": self.addon_type,
            "desired_enabled": self.desired_enabled,
            "provenance": self.provenance.value,
            "provenance_detail": dict(sorted(self.provenance_detail.items())),
            "artifact_sha256": self.artifact.sha256 if self.artifact else None,
            "artifact_size": self.artifact.size if self.artifact else None,
            "required_dependency_ids": list(self.required_dependency_ids),
            "optional_dependency_ids": list(self.optional_dependency_ids),
            "dependency_edges": [edge.to_dict() for edge in self.dependency_edges],
            "system": self.system,
            "optional": self.optional,
            "capture_status": self.status.value,
        }
        if schema_version >= 2:
            # Schema v1 has no platform marker; its serialized bytes must not change.
            result["platform_provided"] = self.platform_provided
        if self.artifact is not None:
            result["artifact_filename"] = self.artifact.filename
        if self.error:
            result["error"] = self.error
        return result


@dataclass(frozen=True)
class FrozenBuildManifest:
    """Versioned, serializable frozen software graph."""

    schema_version: int
    build_id: str
    name: str
    created_at: str
    kodi_version: str
    platform: str
    capture_status: CaptureStatus
    addons: Tuple[AddonCaptureNode, ...]
    configuration_packages: Tuple[str, ...] = ()
    source_metadata: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Schema v2 exists only to carry platform-provided meaning (D-028)."""
        if self.schema_version not in (1, 2) or isinstance(self.schema_version, bool):
            raise CaptureError("unsupported frozen manifest schema")
        platform = any(node.platform_provided for node in self.addons)
        if self.schema_version == 1 and platform:
            raise CaptureError("frozen manifest schema 1 cannot carry platform-provided add-ons")
        if self.schema_version == 2 and not platform:
            raise CaptureError("frozen manifest schema 2 requires a platform-provided add-on")

    def software_graph(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "kodi_version": self.kodi_version,
            "platform": self.platform,
            "addons": [
                node.to_dict(self.schema_version)
                for node in sorted(self.addons, key=lambda item: item.addon_id)
            ],
            "configuration_packages": sorted(self.configuration_packages),
        }

    def fingerprint(self) -> str:
        encoded = json.dumps(
            self.software_graph(), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "build_id": self.build_id,
            "name": self.name,
            "created_at": self.created_at,
            "source": {
                "kodi_version": self.kodi_version,
                "platform": self.platform,
                "metadata": dict(sorted(self.source_metadata.items())),
            },
            "software_fingerprint": self.fingerprint(),
            "capture_status": self.capture_status.value,
            "addons": [
                node.to_dict(self.schema_version)
                for node in sorted(self.addons, key=lambda item: item.addon_id)
            ],
            "configuration_packages": sorted(self.configuration_packages),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"

    @classmethod
    def from_dict(cls, value: object) -> "FrozenBuildManifest":
        """Parse the exact manifest-v1 representation emitted by ``to_dict``.

        The installer accepts only the typed, versioned representation.  It
        does not interpret arbitrary runtime state or silently fill in missing
        artifact identity fields.
        """
        if not isinstance(value, dict):
            raise CaptureError("frozen manifest must be an object")
        required = {
            "schema_version", "build_id", "name", "created_at", "source",
            "software_fingerprint", "capture_status", "addons",
            "configuration_packages",
        }
        if set(value) != required:
            raise CaptureError("frozen manifest fields are not exactly supported")
        schema_version = value["schema_version"]
        if schema_version not in (1, 2) or isinstance(schema_version, bool):
            raise CaptureError("unsupported frozen manifest schema")
        source = value["source"]
        if not isinstance(source, dict) or set(source) != {
            "kodi_version", "platform", "metadata"
        }:
            raise CaptureError("frozen manifest source is malformed")
        metadata = source["metadata"]
        if not isinstance(metadata, dict) or any(
            not isinstance(k, str) or not isinstance(v, str)
            for k, v in metadata.items()
        ):
            raise CaptureError("frozen manifest source metadata is malformed")
        addons = value["addons"]
        if not isinstance(addons, list):
            raise CaptureError("frozen manifest addons must be a list")
        nodes = tuple(_node_from_dict(item, schema_version) for item in addons)
        packages = value["configuration_packages"]
        if not isinstance(packages, list) or any(
            not isinstance(item, str) or not item for item in packages
        ):
            raise CaptureError("frozen manifest configuration packages are malformed")
        manifest = cls(
            schema_version=schema_version,
            build_id=_manifest_string(value, "build_id"),
            name=_manifest_string(value, "name"),
            created_at=_manifest_string(value, "created_at"),
            kodi_version=_manifest_string(source, "kodi_version"),
            platform=_manifest_string(source, "platform"),
            capture_status=CaptureStatus(value["capture_status"]),
            addons=nodes,
            configuration_packages=tuple(packages),
            source_metadata=dict(metadata),
        )
        if value["software_fingerprint"] != manifest.fingerprint():
            raise CaptureError("frozen manifest fingerprint does not match content")
        return manifest

    @classmethod
    def from_json(cls, text: str) -> "FrozenBuildManifest":
        try:
            value = json.loads(text)
        except (TypeError, json.JSONDecodeError) as exc:
            raise CaptureError("frozen manifest JSON is invalid") from exc
        return cls.from_dict(value)


@dataclass(frozen=True)
class FrozenBuildCaptureResult:
    manifest: FrozenBuildManifest
    errors: Tuple[str, ...] = ()
    recoverability: Optional["FrozenBuildRecoverabilitySummary"] = None
    # Fixed diagnostic categories only; excluded from manifest/fingerprint truth.
    diagnostic_categories: Tuple[str, ...] = ()
    # (addon_id, version) pairs whose exact original is demonstrably unavailable and that
    # may be offered for explicit local capture. Excluded from manifest/fingerprint truth.
    local_capture_candidates: Tuple[Tuple[str, str], ...] = ()
    # Every add-on that blocked the capture, with a fixed reason; excluded from manifest/fingerprint truth.
    failures: Tuple[ArtifactFailure, ...] = ()
    # D-045: platform-specific binary add-ons. They are never packaged; the user may only leave them out.
    exclusion_only_candidates: Tuple[Tuple[str, str], ...] = ()

    @property
    def complete(self) -> bool:
        # Any capture error is blocking, so it can never coexist with a complete graph.
        return self.manifest.capture_status == CaptureStatus.COMPLETE and not self.errors

    @property
    def exact_frozen_coverage(self) -> Optional[str]:
        return self.recoverability.exact_frozen_coverage if self.recoverability else None

    def to_dict(self) -> dict:
        return {
            "build_id": self.manifest.build_id,
            "capture_complete": self.complete,
            "captured_desired_state": (
                self.recoverability.captured_desired_state if self.recoverability else "unknown"
            ),
            "exact_frozen_coverage": self.exact_frozen_coverage,
            "install_recoverability": (
                self.recoverability.install_recoverability if self.recoverability else "unknown"
            ),
            "recoverability": (
                self.recoverability.to_dict() if self.recoverability else None
            ),
            "errors": list(self.errors),
        }


def _manifest_string(value: Mapping[str, object], field: str) -> str:
    result = value.get(field)
    if not isinstance(result, str) or not result:
        raise CaptureError(f"frozen manifest {field} must be a non-empty string")
    return result


def _node_from_dict(value: object, schema_version: int = 1) -> AddonCaptureNode:
    if not isinstance(value, dict):
        raise CaptureError("frozen manifest add-on node must be an object")
    required = {
        "addon_id", "version", "addon_type", "desired_enabled", "provenance",
        "provenance_detail", "artifact_sha256", "artifact_size",
        "required_dependency_ids", "optional_dependency_ids", "dependency_edges",
        "system", "optional", "capture_status",
    }
    if schema_version == 2:
        required = required | {"platform_provided"}
    optional = {"artifact_filename", "error"}
    if set(value) - required - optional or not required.issubset(value):
        raise CaptureError("frozen manifest add-on node fields are not supported")
    addon_id = _manifest_string(value, "addon_id")
    try:
        status = CaptureStatus(value["capture_status"])
    except (TypeError, ValueError) as exc:
        raise CaptureError("frozen manifest add-on capture status is invalid") from exc
    version = value["version"]
    addon_type = value["addon_type"]
    if not isinstance(version, str):
        raise CaptureError("frozen manifest add-on version is malformed")
    if status is CaptureStatus.MISSING:
        if version not in ("", "not-installed"):
            raise CaptureError("missing frozen manifest add-on has a version")
    elif not version:
        raise CaptureError("frozen manifest add-on version is malformed")
    if not isinstance(addon_type, str) or (not addon_type and status is not CaptureStatus.MISSING):
        raise CaptureError("frozen manifest add-on type is malformed")
    if not isinstance(value["desired_enabled"], bool):
        raise CaptureError("frozen manifest desired_enabled must be boolean")
    if status is CaptureStatus.MISSING and value["desired_enabled"]:
        raise CaptureError("missing frozen manifest add-on cannot be enabled")
    detail = value["provenance_detail"]
    if not isinstance(detail, dict) or any(
        not isinstance(k, str) or not isinstance(v, str)
        for k, v in detail.items()
    ):
        raise CaptureError("frozen manifest provenance_detail is malformed")
    required_ids = value["required_dependency_ids"]
    optional_ids = value["optional_dependency_ids"]
    if (
        not isinstance(required_ids, list)
        or not isinstance(optional_ids, list)
        or any(not isinstance(item, str) or not item for item in required_ids + optional_ids)
    ):
        raise CaptureError("frozen manifest dependency IDs are malformed")
    raw_edges = value["dependency_edges"]
    if not isinstance(raw_edges, list):
        raise CaptureError("frozen manifest dependency edges must be a list")
    edges = []
    for raw in raw_edges:
        if not isinstance(raw, dict) or set(raw) != {
            "addon_id", "min_version", "optional", "required_by"
        }:
            raise CaptureError("frozen manifest dependency edge is malformed")
        required_by = raw["required_by"]
        if (
            not isinstance(raw["addon_id"], str) or not raw["addon_id"]
            or not isinstance(raw["min_version"], str)
            or not isinstance(raw["optional"], bool)
            or not isinstance(required_by, list)
            or any(not isinstance(item, str) or not item for item in required_by)
        ):
            raise CaptureError("frozen manifest dependency edge has invalid fields")
        edges.append(DependencyEdge(
            addon_id=raw["addon_id"],
            min_version=raw["min_version"],
            optional=raw["optional"],
            required_by=tuple(required_by),
        ))
    artifact = None
    if value["artifact_sha256"] is not None or value["artifact_size"] is not None:
        if (
            not isinstance(value["artifact_sha256"], str)
            or not isinstance(value["artifact_size"], int)
            or isinstance(value["artifact_size"], bool)
            or value["artifact_size"] < 0
            or not isinstance(value.get("artifact_filename"), str)
            or not value["artifact_filename"]
        ):
            raise CaptureError("frozen manifest artifact metadata is malformed")
        artifact = ArtifactMetadata(
            sha256=value["artifact_sha256"],
            size=value["artifact_size"],
            addon_id=addon_id,
            version=version,
            filename=value["artifact_filename"],
            source=str(detail.get("artifact_source", "")),
        )
    elif "artifact_filename" in value:
        raise CaptureError("frozen manifest artifact filename has no artifact")
    if value["system"] and artifact is not None:
        raise CaptureError("system dependency cannot have a frozen artifact")
    if not isinstance(value["system"], bool) or not isinstance(value["optional"], bool):
        raise CaptureError("frozen manifest system/optional fields must be boolean")
    error = value.get("error", "")
    if not isinstance(error, str):
        raise CaptureError("frozen manifest node error must be a string")
    platform_provided = value.get("platform_provided", False)
    if not isinstance(platform_provided, bool):
        raise CaptureError("frozen manifest platform marker must be boolean")
    return AddonCaptureNode(
        addon_id=addon_id,
        version=version,
        addon_type=addon_type,
        desired_enabled=value["desired_enabled"],
        provenance=ProvenanceStatus(value["provenance"]),
        provenance_detail=dict(detail),
        artifact=artifact,
        dependency_edges=tuple(edges),
        system=value["system"],
        optional=value["optional"],
        status=status,
        error=error,
        platform_provided=platform_provided,
    )


class InventoryBackend:
    """Read-only source interface for installed add-on capture."""

    def get_installed_addons(self) -> Sequence[Mapping[str, object]]:
        raise NotImplementedError

    def read_addon_xml(self, addon_id: str) -> Optional[bytes]:
        raise NotImplementedError

    def read_installed_metadata(
        self, addon_id: str, *, installed: Optional[Sequence[Mapping[str, object]]] = None,
    ) -> Optional[InstalledMetadata]:
        """Installed addon.xml with its trusted origin. A backend without roots is HOME-only."""
        xml_bytes = self.read_addon_xml(addon_id)
        return None if xml_bytes is None else InstalledMetadata(xml_bytes, InstalledOrigin.HOME)

    def get_package_cache(self, addon_id: str, version: str) -> Sequence[Tuple[str, bytes]]:
        return ()

    def get_repository_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes]]:
        return None

    def capture_installed_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes]]:
        """Last-resort controlled package of the installed add-on (D-033). Unsupported by default."""
        return None

    # D-039 source-aware acquisition. A backend without these simply has no third-party sources.
    def reset_source_cache(self) -> None:
        """Forget every source lookup remembered for one operation."""

    def get_origin_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes, str]]:
        """(filename, bytes, label) from the installed repository Kodi recorded as the add-on's origin, or None."""
        return None

    def get_file_source_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes, str]]:
        """(filename, bytes, label) from a configured File Manager source (exact file name only), or None."""
        return None

    def capture_repository_only_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes]]:
        """Automatic package of a repository-only add-on (D-039). The Kodi backend classifies the very bytes it
        packages; a backend without a snapshot simply packages what ``capture_installed_artifact`` returns."""
        return self.capture_installed_artifact(addon_id, version)

    def is_repository_only(self, addon_id: str, version: str) -> bool:
        """True only for an installed add-on whose verified metadata declares nothing but repository metadata."""
        return False

    def get_provenance(self, addon_id: str) -> Tuple[ProvenanceStatus, Mapping[str, str]]:
        return ProvenanceStatus.UNKNOWN, {}

    def get_source_metadata(self) -> Mapping[str, str]:
        return {}

    def read_verified_builtin_metadata(self, edge: DependencyEdge) -> Optional[InstalledMetadata]:
        """Native builtin authority is unavailable unless explicitly supplied."""
        return None


class InMemoryInventoryBackend(InventoryBackend):
    """Small deterministic backend for tests and disposable harness fixtures."""

    def __init__(
        self,
        addons: Sequence[Mapping[str, object]],
        addon_xml: Mapping[str, bytes],
        package_cache: Optional[Mapping[Tuple[str, str], Sequence[Tuple[str, bytes]]]] = None,
        repository: Optional[Mapping[Tuple[str, str], Tuple[str, bytes]]] = None,
        provenance: Optional[Mapping[str, Tuple[ProvenanceStatus, Mapping[str, str]]]] = None,
        source_metadata: Optional[Mapping[str, str]] = None,
        application_addon_ids: Sequence[str] = (),
    ):
        self.application_addon_ids = frozenset(application_addon_ids)
        self.addons = tuple(dict(item) for item in addons)
        self.addon_xml = dict(addon_xml)
        self.package_cache = dict(package_cache or {})
        self.repository = dict(repository or {})
        self.provenance = dict(provenance or {})
        self.source_metadata = dict(source_metadata or {})

    def get_installed_addons(self) -> Sequence[Mapping[str, object]]:
        return self.addons

    def read_addon_xml(self, addon_id: str) -> Optional[bytes]:
        return self.addon_xml.get(addon_id)

    def read_installed_metadata(
        self, addon_id: str, *, installed: Optional[Sequence[Mapping[str, object]]] = None,
    ) -> Optional[InstalledMetadata]:
        xml_bytes = self.addon_xml.get(addon_id)
        if xml_bytes is None:
            return None
        origin = (
            InstalledOrigin.APPLICATION if addon_id in self.application_addon_ids else InstalledOrigin.HOME
        )
        return InstalledMetadata(xml_bytes, origin)

    def get_package_cache(self, addon_id: str, version: str) -> Sequence[Tuple[str, bytes]]:
        return self.package_cache.get((addon_id, version), ())

    def get_repository_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes]]:
        return self.repository.get((addon_id, version))

    def get_provenance(self, addon_id: str) -> Tuple[ProvenanceStatus, Mapping[str, str]]:
        return self.provenance.get(addon_id, (ProvenanceStatus.UNKNOWN, {}))

    def get_source_metadata(self) -> Mapping[str, str]:
        return self.source_metadata


_ADDON_XML_LIMIT = 1024 * 1024
_SAFE_ADDON_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,159}")
_HOME_ADDONS_PREFIX = "special://home/addons/"
_APPLICATION_ADDONS_PREFIX = "special://xbmc/addons/"
_SAFE_ADDON_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+~-]{0,63}")
_CACHE_DIRECTORY = "__pycache__"
# CPython's own cache file names: <module>.<tag>[.opt-N].pyc. A cache file is only ever written
# next to the module source it was compiled from, so a cache entry with no source is not a cache.
_CACHE_FILE = re.compile(r"(?P<module>[^.]+)\.[A-Za-z0-9_-]+(?:\.opt-[12])?\.pyc")
_TREE_MAX_ENTRIES = 20000
_TREE_MAX_DEPTH = 32
_TREE_MAX_FILE_BYTES = 128 * 1024 * 1024
_TREE_MAX_BYTES = 512 * 1024 * 1024
_TREE_READ_CHUNK = 65536


def _open_canonical_directory(canonical: Path) -> int:
    """Open an absolute canonical directory one component at a time, never following a link.

    Each component is opened relative to the previous descriptor with O_NOFOLLOW,
    so the walk never re-resolves a pathname from the top and cannot be redirected
    by a symlink that appears in an ancestor during the walk.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in canonical.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


class _TrustedRoot:
    """A canonical add-ons root whose authority is pinned by one held descriptor.

    The held descriptor keeps the inode allocated, so the recorded (st_dev, st_ino)
    cannot be recycled into a different directory while this object lives. The
    descriptor is released by close() or when the object is garbage collected.
    """

    def __init__(self, canonical: Path, anchor_fd: int, identity: Tuple[int, int]):
        self.canonical = canonical
        self.identity = identity
        self._finalizer = weakref.finalize(self, os.close, anchor_fd)

    @classmethod
    def establish(cls, path: Path) -> Optional["_TrustedRoot"]:
        """Record authority over the object the canonical root names right now, or None."""
        canonical = Path(path).resolve()
        try:
            fd = _open_canonical_directory(canonical)
        except OSError:
            return None
        try:
            info = os.fstat(fd)
        except OSError:
            os.close(fd)
            return None
        return cls(canonical, fd, (info.st_dev, info.st_ino))

    def reacquire(self) -> Optional[int]:
        """A fresh root descriptor, only if the canonical path still names the recorded object."""
        if not self._finalizer.alive:
            return None
        try:
            fd = _open_canonical_directory(self.canonical)
        except OSError:
            return None
        try:
            info = os.fstat(fd)
        except OSError:
            os.close(fd)
            return None
        if (info.st_dev, info.st_ino) != self.identity:
            os.close(fd)
            return None
        return fd

    def close(self) -> None:
        self._finalizer()


def _is_tolerated_cache(
    parts: Tuple[str, ...],
    installed: Mapping[Tuple[str, ...], object],
    archive: Mapping[Tuple[str, ...], object],
) -> bool:
    """True only for an installed-only CPython cache file whose source is in both trees.

    Bytecode is executable. The archive side is never filtered, and a loose or sourceless
    .pyc/.pyo, an unrecognised name inside __pycache__, or a cache whose source is missing
    or differs is compared like any other file and so fails closed.
    """
    if len(parts) < 2 or parts[-2] != _CACHE_DIRECTORY:
        return False
    match = _CACHE_FILE.fullmatch(parts[-1])
    if match is None:
        return False
    source = parts[:-2] + (match.group("module") + ".py",)
    return source in installed and source in archive


def _is_safe_entry_name(name: str) -> bool:
    if name in ("", ".", "..") or "/" in name or "\\" in name:
        return False
    return not any(unicodedata.category(ch) in ("Cc", "Cf") for ch in name)


def _normalized_digests(
    digests: Mapping[Tuple[str, ...], Tuple[int, str]], label: str,
) -> Dict[Tuple[str, ...], Tuple[int, str]]:
    normalized: Dict[Tuple[str, ...], Tuple[int, str]] = {}
    for parts, value in digests.items():
        key = tuple(unicodedata.normalize("NFC", part) for part in parts)
        if key in normalized:
            raise RepositoryArtifactRefusal(f"{label} has ambiguous names")
        normalized[key] = value
    return normalized


def _entry_stamp(info: os.stat_result) -> Tuple[int, int, int, int]:
    return (info.st_ino, info.st_size if stat.S_ISREG(info.st_mode) else 0, info.st_mtime_ns, info.st_ctime_ns)


def _open_identical(directory_fd: int, name: str, info: os.stat_result, *, directory: bool) -> int:
    """Open one entry without following links, then prove it is still the object that was inspected."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    flags |= os.O_DIRECTORY if directory else os.O_NONBLOCK
    fd = os.open(name, flags, dir_fd=directory_fd)
    try:
        current = os.fstat(fd)
        expected_type = stat.S_ISDIR(current.st_mode) if directory else stat.S_ISREG(current.st_mode)
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or not expected_type:
            raise RepositoryArtifactRefusal("installed add-on content changed during inspection")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _digest_bounded(
    file_fd: int, info: os.stat_result, totals: Dict[str, int], sink: Optional[bytearray] = None,
) -> Tuple[int, str]:
    """Hash one open file, refusing if the file changes while it is being read.

    ``sink`` additionally keeps the exact bytes that were hashed (local capture only).
    """
    if _entry_stamp(os.fstat(file_fd)) != _entry_stamp(info):
        raise RepositoryArtifactRefusal("installed add-on content changed during inspection")
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = os.read(file_fd, _TREE_READ_CHUNK)
        if not chunk:
            break
        size += len(chunk)
        totals["bytes"] += len(chunk)
        if size > _TREE_MAX_FILE_BYTES or totals["bytes"] > _TREE_MAX_BYTES:
            raise RepositoryArtifactRefusal("installed add-on content exceeds its safe size limit")
        digest.update(chunk)
        if sink is not None:
            if totals["bytes"] > LOCAL_CAPTURE_MAX_BYTES:
                raise RepositoryArtifactRefusal("installed add-on exceeds the local capture size limit")
            sink.extend(chunk)
    if size != info.st_size or _entry_stamp(os.fstat(file_fd)) != _entry_stamp(info):
        raise RepositoryArtifactRefusal("installed add-on content changed during inspection")
    return size, digest.hexdigest()


@dataclass(frozen=True)
class _InstalledSnapshot:
    """Content digests plus the identity stamps of every entry that was read.

    Two snapshots are equal only if every file has the same bytes, inode, size and
    modification/change times and every directory has the same inode, entry list stamp
    and times. Restoring original bytes after a write therefore does not hide the write.
    """

    digests: Mapping[Tuple[str, ...], Tuple[int, str]]
    stamps: Mapping[Tuple[str, ...], Tuple[str, int, Tuple[int, int, int, int]]]
    # Exact scanned bytes, kept only on request; never part of snapshot equality.
    contents: Optional[Mapping[Tuple[str, ...], bytes]] = field(default=None, compare=False, repr=False)


def _walk_installed_directory(
    directory_fd: int,
    parts: Tuple[str, ...],
    digests: Dict[Tuple[str, ...], Tuple[int, str]],
    stamps: Dict[Tuple[str, ...], Tuple[str, int, Tuple[int, int, int, int]]],
    totals: Dict[str, int],
    depth: int,
    contents: Optional[Dict[Tuple[str, ...], bytes]] = None,
) -> None:
    if depth > _TREE_MAX_DEPTH:
        raise RepositoryArtifactRefusal("installed add-on content is too deeply nested")
    folded: Dict[str, str] = {}
    listing_before = os.fstat(directory_fd)
    for name in sorted(os.listdir(directory_fd)):
        if not _is_safe_entry_name(name):
            raise RepositoryArtifactRefusal("installed add-on content has an unsafe name")
        key = unicodedata.normalize("NFC", name).casefold()
        if key in folded:
            raise RepositoryArtifactRefusal("installed add-on content has ambiguous names")
        folded[key] = name
        totals["entries"] += 1
        if totals["entries"] > _TREE_MAX_ENTRIES:
            raise RepositoryArtifactRefusal("installed add-on content has too many entries")
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        child = parts + (name,)
        if stat.S_ISLNK(info.st_mode):
            raise RepositoryArtifactRefusal("installed add-on contains a symbolic link")
        if stat.S_ISDIR(info.st_mode):
            child_fd = _open_identical(directory_fd, name, info, directory=True)
            try:
                _walk_installed_directory(child_fd, child, digests, stamps, totals, depth + 1, contents)
            finally:
                os.close(child_fd)
        elif not stat.S_ISREG(info.st_mode):
            raise RepositoryArtifactRefusal("installed add-on contains an unsupported file type")
        else:
            file_fd = _open_identical(directory_fd, name, info, directory=False)
            try:
                if contents is None:
                    digests[child] = _digest_bounded(file_fd, info, totals)
                else:
                    sink = bytearray()
                    digests[child] = _digest_bounded(file_fd, info, totals, sink)
                    contents[child] = bytes(sink)
                stamps[child] = ("f", info.st_dev, _entry_stamp(info))
            finally:
                os.close(file_fd)
    listing_after = os.fstat(directory_fd)
    if _entry_stamp(listing_after) != _entry_stamp(listing_before) or listing_after.st_ino != listing_before.st_ino:
        raise RepositoryArtifactRefusal("installed add-on content changed during inspection")
    stamps[parts] = ("d", listing_after.st_dev, _entry_stamp(listing_after))


def _confirm_root_binding(root: "_TrustedRoot", addon_id: str, scanned: os.stat_result) -> None:
    """After a scan, prove the canonical path still names the trusted root and the scanned add-on.

    The scan reads through descriptors, which stay valid on a tree that was renamed away. The
    root is therefore reacquired from the canonical path (every ancestor opened without following
    links, identity compared with the originally trusted object) and the add-on directory is
    reopened beneath it and compared with the one that was scanned.
    """
    fresh_fd = root.reacquire()
    if fresh_fd is None:
        raise RepositoryArtifactRefusal("installed add-on location changed during inspection")
    try:
        try:
            again = os.open(
                addon_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fresh_fd,
            )
        except OSError as exc:
            raise RepositoryArtifactRefusal("installed add-on location changed during inspection") from exc
        try:
            current = os.fstat(again)
        finally:
            os.close(again)
    finally:
        os.close(fresh_fd)
    if (current.st_dev, current.st_ino) != (scanned.st_dev, scanned.st_ino):
        raise RepositoryArtifactRefusal("installed add-on location changed during inspection")


def _installed_addon_snapshot(
    root: "_TrustedRoot", addon_id: str, *, collect: bool = False,
) -> _InstalledSnapshot:
    """Digest every file of one installed add-on without following any link.

    The trusted root must still be the recorded object, every entry must be the object that
    was inspected, and no file or directory may change while it is read. Nothing is skipped.
    """
    root_fd = root.reacquire()
    if root_fd is None:
        raise RepositoryArtifactRefusal("installed add-on location changed during inspection")
    digests: Dict[Tuple[str, ...], Tuple[int, str]] = {}
    stamps: Dict[Tuple[str, ...], Tuple[str, int, Tuple[int, int, int, int]]] = {}
    totals = {"entries": 0, "bytes": 0}
    contents: Optional[Dict[Tuple[str, ...], bytes]] = {} if collect else None
    try:
        try:
            addon_fd = os.open(
                addon_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root_fd,
            )
        except OSError as exc:
            raise RepositoryArtifactRefusal("installed add-on content could not be read safely") from exc
        try:
            scanned = os.fstat(addon_fd)
            _walk_installed_directory(addon_fd, (), digests, stamps, totals, 0, contents)
            _confirm_root_binding(root, addon_id, scanned)
        except OSError as exc:
            raise RepositoryArtifactRefusal("installed add-on content could not be read safely") from exc
        finally:
            os.close(addon_fd)
    finally:
        os.close(root_fd)
    return _InstalledSnapshot(
        digests=_normalized_digests(digests, "installed add-on content"),
        stamps=dict(stamps),
        contents=(
            {tuple(unicodedata.normalize("NFC", part) for part in key): value for key, value in contents.items()}
            if contents is not None else None
        ),
    )


def _installed_matches_archive(
    installed: Mapping[Tuple[str, ...], Tuple[int, str]],
    archive: Mapping[Tuple[str, ...], Tuple[int, str]],
) -> bool:
    remaining = {
        parts: value for parts, value in installed.items()
        if parts in archive or not _is_tolerated_cache(parts, installed, archive)
    }
    return remaining == dict(archive)


def _plain_pair(addon_id, version) -> bool:
    """Only plain identifiers and versions may become consent candidates: a display placeholder or a malformed value
    is never an authorization key."""
    return (isinstance(addon_id, str) and isinstance(version, str) and bool(version)
            and fc.safe_addon_id(addon_id) == addon_id and fc.safe_version(version) == version
            and addon_id != fc.UNREADABLE_ID and version != fc.UNREADABLE_VERSION)


def _collision_text(exc) -> bool:
    text = str(exc)
    return "duplicate/colliding" in text or "ambiguous package path spelling" in text


def _difference_kinds(installed, archive) -> Tuple[str, ...]:
    """Which kinds of difference separate the installed tree from the archive: a subset of changed/extra/missing.

    Counts and names stay out of the result on purpose; only these three fixed words may reach a message."""
    remaining = {
        parts: value for parts, value in installed.items()
        if parts in archive or not _is_tolerated_cache(parts, installed, archive)
    }
    kinds = []
    if any(parts in archive and archive[parts] != value for parts, value in remaining.items()):
        kinds.append("changed")
    if any(parts not in archive for parts in remaining):
        kinds.append("extra")
    if any(parts not in remaining for parts in archive):
        kinds.append("missing")
    return tuple(kinds)


def _archive_addon_digests(archive_bytes: bytes, addon_id: str) -> Dict[Tuple[str, ...], Tuple[int, str]]:
    """Digest every file member of an exact official archive, CRC-checked and size-bounded. Nothing is skipped."""
    digests: Dict[Tuple[str, ...], Tuple[int, str]] = {}
    totals = {"bytes": 0}
    top = None
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            for info in archive.infolist():
                parts = tuple(info.filename.rstrip("/").split("/"))
                # D-045: the archive's one top folder is metadata, not identity. Its name only has to be a safe single
                # component and the same for every member; identity comes from the addon.xml validated before this.
                if not parts or not _is_safe_entry_name(parts[0]) or (top is not None and parts[0] != top):
                    raise RepositoryArtifactRefusal("official archive has an unsafe or ambiguous top folder")
                top = parts[0]
                if info.is_dir():
                    continue
                relative = parts[1:]
                if not relative or not all(_is_safe_entry_name(part) for part in relative):
                    raise RepositoryArtifactRefusal("official archive has an unsafe path")
                if relative in digests:
                    raise RepositoryArtifactRefusal("official archive has duplicate entries")
                if info.file_size > _TREE_MAX_FILE_BYTES:
                    raise RepositoryArtifactRefusal("official archive exceeds its safe size limit")
                digest = hashlib.sha256()
                size = 0
                with archive.open(info) as member:
                    while True:
                        chunk = member.read(_TREE_READ_CHUNK)
                        if not chunk:
                            break
                        size += len(chunk)
                        totals["bytes"] += len(chunk)
                        if size > _TREE_MAX_FILE_BYTES or totals["bytes"] > _TREE_MAX_BYTES:
                            raise RepositoryArtifactRefusal("official archive exceeds its safe size limit")
                        digest.update(chunk)
                if size != info.file_size:
                    raise RepositoryArtifactRefusal("official archive is malformed")
                digests[relative] = (size, digest.hexdigest())
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, RuntimeError, ValueError, EOFError, zlib.error) as exc:
        raise RepositoryArtifactRefusal("official archive is malformed") from exc
    return _normalized_digests(digests, "official archive")


class KodiInventoryBackend(InventoryBackend):
    """Read-only Kodi JSON-RPC/filesystem adapter.

    ``rpc`` must return the JSON-RPC result object, as the project's disposable
    harness does.  Internal database origin evidence is accepted only through
    the optional read-only ``origin_reader`` callback.

    Installed ``addon.xml`` is read only from an explicit trusted root: the home
    add-ons directory, and optionally the Kodi application add-ons directory
    (``special://xbmc/addons``) for bundled add-ons. Kodi's reported path is
    never authority by itself. Authority over each root is recorded at
    construction and re-verified on every read, so replacing a root, an ancestor,
    or the root path fails closed.
    """

    def __init__(
        self,
        rpc: Callable[[str, dict], Mapping[str, object]],
        *,
        addons_dir: Path,
        package_cache_dir: Path,
        origin_reader: Optional[Callable[[str], Tuple[ProvenanceStatus, Mapping[str, str]]]] = None,
        application_addons_dir: Optional[Path] = None,
        https_connect: Optional[Callable[[str, str, int, float], object]] = None,
        https_resolve: Optional[Callable[[str, int], Sequence[str]]] = None,
        installed_origins: Optional[Callable[[], Mapping[str, str]]] = None,
        file_sources: Optional[Callable[[], Sequence[str]]] = None,
    ):
        self.rpc = rpc
        self._https_connect = https_connect
        self._https_resolve = https_resolve
        self._installed_origins = installed_origins
        self._file_sources = file_sources
        self._official_provider: Optional[OfficialRepositoryProvider] = None
        self.reset_source_cache()
        self.addons_dir = Path(addons_dir).resolve()
        self.package_cache_dir = Path(package_cache_dir).resolve()
        self.origin_reader = origin_reader
        if application_addons_dir is not None and not os.path.isabs(str(application_addons_dir)):
            raise ValueError("application add-ons root must be an absolute path")
        self.application_addons_dir = (
            Path(application_addons_dir).resolve() if application_addons_dir is not None else None
        )
        # Authority over each configured root is recorded once, here; reads re-verify it.
        self._home = _TrustedRoot.establish(self.addons_dir)
        self._application = (
            _TrustedRoot.establish(self.application_addons_dir)
            if self.application_addons_dir is not None else None
        )

    def get_installed_addons(self) -> Sequence[Mapping[str, object]]:
        result = self.rpc(
            "Addons.GetAddons",
            {
                "installed": True,
                "properties": ["name", "version", "path", "enabled", "installed", "broken", "dependencies"],
            },
        )
        addons = result.get("addons") if isinstance(result, Mapping) else None
        if not isinstance(addons, list):
            raise CaptureError("Kodi returned malformed installed add-on inventory")
        return tuple(item for item in addons if isinstance(item, Mapping))

    def read_addon_xml(self, addon_id: str) -> Optional[bytes]:
        metadata = self.read_installed_metadata(addon_id)
        return None if metadata is None else metadata.xml_bytes

    def read_installed_metadata(
        self, addon_id: str, *, installed: Optional[Sequence[Mapping[str, object]]] = None,
    ) -> Optional[InstalledMetadata]:
        """Read addon.xml from its trusted root and report which root proved it.

        The origin is assigned only after the trusted root, identity and safe read
        have all succeeded in this one operation. Kodi's reported path is still
        never authority by itself. ``installed`` may carry a listing already read
        from Kodi, so callers that classify many add-ons make one inventory call.
        """
        # An identifier must be exactly one safe directory name, so it can never
        # traverse out of a trusted root.
        if not isinstance(addon_id, str) or not _SAFE_ADDON_COMPONENT.fullmatch(addon_id):
            return None
        listing = self.get_installed_addons() if installed is None else installed
        details = next((item for item in listing if item.get("addonid") == addon_id), None)
        path_value = details.get("path") if details else None
        root = self._trusted_root(addon_id, path_value)
        if root is None:
            return None
        xml_bytes = self._read_addon_xml_in(root, addon_id)
        if xml_bytes is None:
            return None
        origin = InstalledOrigin.APPLICATION if root is self._application else InstalledOrigin.HOME
        return InstalledMetadata(xml_bytes, origin)

    def read_verified_builtin_metadata(self, edge: DependencyEdge) -> Optional[InstalledMetadata]:
        # Reuse the same native registration/origin/ABI proof as admission. Lazy
        # import avoids the frozen/frozen_install module dependency at import time.
        from resources.lib.frozen_install import KodiRuntimeFrozenArtifactBackend
        verifier = KodiRuntimeFrozenArtifactBackend()
        try:
            return verifier.read_verified_builtin_metadata(edge)
        finally:
            verifier.close()

    def _trusted_roots(self):
        roots = [(_HOME_ADDONS_PREFIX, self._home)]
        if self.application_addons_dir is not None:
            roots.append((_APPLICATION_ADDONS_PREFIX, self._application))
        return tuple(roots)

    def read_application_builtin_metadata(
        self, addon_id: str, path_value, *, validate=None,
    ) -> Optional[InstalledMetadata]:
        """Read a builtin absent from JSON-RPC inventory, with pinned origin and no home shadow.

        The caller must independently supply the required native authority: Python
        execution proof or the approved pinned passive registration contract. These
        filesystem checks alone prove no API functional usability. The reported path
        only selects the already-pinned application root; it grants no
        filesystem authority. Any home entry, including a dangling link, blocks proof.
        """
        if (not isinstance(addon_id, str) or not _SAFE_ADDON_COMPONENT.fullmatch(addon_id)
                or self._application is None or self._home is None
                or self._trusted_root(addon_id, path_value) is not self._application):
            return None

        def unshadowed():
            fd = self._home.reacquire()
            if fd is None:
                return False
            try:
                try:
                    os.stat(addon_id, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    return True
                except OSError:
                    return False
                return False
            finally:
                os.close(fd)

        if not unshadowed():
            return None
        # Hold both objects through the proof, preventing inode reuse from making
        # an atomic replacement look like the original authority.
        descriptors = []
        try:
            root_fd = self._application.reacquire()
            if root_fd is None:
                return None
            descriptors.append(root_fd)
            flags = os.O_RDONLY | os.O_NOFOLLOW
            directory_fd = os.open(addon_id, flags | os.O_DIRECTORY, dir_fd=root_fd)
            descriptors.append(directory_fd)
            file_fd = os.open("addon.xml", flags | os.O_NONBLOCK, dir_fd=directory_fd)
            descriptors.append(file_fd)

            def binding(info):
                return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                        info.st_mtime_ns, info.st_ctime_ns)

            directory_identity = binding(os.fstat(directory_fd))
            file_info = os.fstat(file_fd)
            if not stat.S_ISREG(file_info.st_mode) or file_info.st_size > _ADDON_XML_LIMIT:
                return None
            file_identity = binding(file_info)
            xml_bytes = read_regular_file("addon.xml", limit=_ADDON_XML_LIMIT,
                                          dir_fd=directory_fd)
            if xml_bytes is None:
                return None
            # Bind the safe reader's bytes to the held metadata object as well as
            # its pathname; equal bytes never replace the identity checks below.
            held_bytes = bytearray()
            while len(held_bytes) <= _ADDON_XML_LIMIT:
                chunk = os.read(file_fd, min(65536, _ADDON_XML_LIMIT + 1 - len(held_bytes)))
                if not chunk:
                    break
                held_bytes.extend(chunk)
            if bytes(held_bytes) != xml_bytes:
                return None
            metadata = InstalledMetadata(xml_bytes, InstalledOrigin.APPLICATION)
            # Runtime validation happens before the final filesystem check, while
            # the original directory and metadata descriptors remain held.
            if validate is not None and validate(metadata) is not True:
                return None
            current_root = self._application.reacquire()
            if current_root is None:
                return None
            descriptors.append(current_root)
            current_directory = os.open(addon_id, flags | os.O_DIRECTORY, dir_fd=current_root)
            descriptors.append(current_directory)
            if (binding(os.fstat(current_directory)) != directory_identity
                    or binding(os.fstat(file_fd)) != file_identity
                    or binding(os.stat("addon.xml", dir_fd=current_directory,
                                       follow_symlinks=False)) != file_identity
                    or not unshadowed()):
                return None
            return metadata
        except Exception:
            return None
        finally:
            for fd in reversed(descriptors):
                os.close(fd)

    def _trusted_root(self, addon_id: str, path_value) -> Optional["_TrustedRoot"]:
        """Return the explicit trusted root that directly holds this add-on, or None.

        A Kodi-reported special path must name exactly the requested add-on's
        directory under a configured root. An absolute path must resolve, after
        symlinks and ``..`` are removed, to ``<trusted root>/<addon_id>``. Any other
        value, including traversal, sibling and prefix-confusion paths, is rejected.
        """
        if path_value is None or path_value == "":
            return self._home
        if not isinstance(path_value, str):
            return None
        for prefix, root in self._trusted_roots():
            if path_value.startswith(prefix):
                name = path_value[len(prefix):]
                if name.endswith("/"):
                    name = name[:-1]
                return root if root is not None and name == addon_id else None
        if not os.path.isabs(path_value):
            return None
        try:
            resolved = Path(path_value).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        for _, root in self._trusted_roots():
            if root is not None and resolved.parent == root.canonical and resolved.name == addon_id:
                return root
        return None

    def _read_addon_xml_in(self, trusted: "_TrustedRoot", addon_id: str) -> Optional[bytes]:
        """Read ``<trusted root>/<addon_id>/addon.xml`` from a freshly verified root descriptor.

        The root is re-walked from its canonical path and must still be the recorded
        object. Only then is the add-on directory opened relative to that descriptor,
        and addon.xml relative to the directory. No link is followed at any step.
        """
        root_fd = trusted.reacquire()
        if root_fd is None:
            return None
        try:
            try:
                directory_fd = os.open(
                    addon_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd,
                )
            except OSError:
                return None
            try:
                return read_regular_file("addon.xml", limit=_ADDON_XML_LIMIT, dir_fd=directory_fd)
            except Exception:
                return None
            finally:
                os.close(directory_fd)
        finally:
            os.close(root_fd)

    def close(self) -> None:
        """Release the pinned root descriptors. Metadata reads after close fail closed."""
        for root in (self._home, self._application):
            if root is not None:
                root.close()

    def _official_repository(self) -> OfficialRepositoryProvider:
        """Build the official provider once, from the bundled repository add-on under the trusted root."""
        if self._official_provider is None:
            if self._application is None:
                raise RepositoryArtifactRefusal("trusted application repository configuration is unavailable")
            xml_bytes = self._read_addon_xml_in(self._application, OFFICIAL_REPOSITORY_ID)
            if xml_bytes is None:
                raise RepositoryArtifactRefusal("bundled official repository configuration is unavailable")
            config = parse_official_repository_config(xml_bytes)
            self._official_provider = OfficialRepositoryProvider(
                config, transport=BoundedHttpsGetter(connect=self._https_connect, resolve=self._https_resolve),
            )
        return self._official_provider

    def get_repository_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes]]:
        """Return one exact official archive only after the installed content is proven equal.

        Order: identity, trusted installed location, platform exclusion, bundled trust
        anchor, bounded local digest, then the network. Any failure raises
        RepositoryArtifactRefusal and registers nothing (D-003, D-004, D-028).
        """
        if (not isinstance(addon_id, str) or not _SAFE_ADDON_COMPONENT.fullmatch(addon_id)
                or not isinstance(version, str) or not _SAFE_ADDON_VERSION.fullmatch(version)):
            raise RepositoryArtifactRefusal("exact add-on identity is invalid")
        listing = self.get_installed_addons()
        details = next((item for item in listing if item.get("addonid") == addon_id), None)
        root = self._trusted_root(addon_id, details.get("path") if details else None)
        if root is None:
            raise RepositoryArtifactRefusal("installed add-on location is not trusted")
        if root is self._application:
            raise RepositoryArtifactRefusal("platform-provided add-ons are never acquired")
        provider = self._official_repository()
        before = _installed_addon_snapshot(root, addon_id)
        filename, archive = provider.fetch_archive(addon_id, version)
        self._accept_archive(addon_id, version, root, before, archive, "repository", "official archive")
        return filename, archive

    def _accept_archive(self, addon_id, version, root, before, archive, label, noun) -> None:
        """Exact validation and installed-content equality: the one gate every acquired archive passes."""
        try:
            validate_addon_zip(archive, expected_addon_id=addon_id, expected_version=version, source=label)
        except ArtifactValidationError as exc:
            if _collision_text(exc) and case_collision_only(archive, addon_id, version):
                raise RepositoryArtifactCollision(f"{noun} has case-colliding entries") from exc
            raise RepositoryArtifactRefusal(f"{noun} failed exact validation") from exc
        archive_digests = _archive_addon_digests(archive, addon_id)
        # Freshness boundary: the installed evidence is read again immediately before acceptance,
        # through the same trusted root. Anything that changed while the network was in use
        # (bytes, inode, size, times, directory stamps, trusted root identity) refuses the archive.
        after = _installed_addon_snapshot(root, addon_id)
        if after != before:
            raise RepositoryArtifactRefusal("installed add-on content changed during acquisition")
        if not _installed_matches_archive(after.digests, archive_digests):
            kinds = _difference_kinds(after.digests, archive_digests)
            raise RepositoryArtifactMismatch(
                f"installed add-on content differs from the {noun} [{','.join(kinds)}]" if kinds
                else f"installed add-on content differs from the {noun}")

    def installed_content_matches(self, addon_id: str, version: str, data: bytes) -> Optional[bool]:
        """D-045: does the installed copy equal this package's content?

        ``True``/``False`` only after a complete, stable, no-follow scan of the installed tree through its trusted root.
        Anything that prevents that (untrusted or replaced root, link, unreadable or unsafe entry, unstable snapshot,
        a platform-provided add-on) raises ``RepositoryArtifactRefusal``: it is never an answer, so it can never be
        read as permission to reuse a stored or cached package."""
        try:
            details = next((i for i in self.get_installed_addons() if i.get("addonid") == addon_id), None)
            root = self._trusted_root(addon_id, details.get("path") if details else None)
            if root is None:
                raise RepositoryArtifactRefusal("installed add-on location is not trusted")
            if root is self._application:
                raise RepositoryArtifactRefusal("platform-provided add-ons are never acquired")
            before = _installed_addon_snapshot(root, addon_id)
            digests = _archive_addon_digests(data, addon_id)
            after = _installed_addon_snapshot(root, addon_id)
        except RepositoryArtifactRefusal:
            raise
        except (CaptureError, OSError, ValueError) as exc:
            raise RepositoryArtifactRefusal("installed add-on content could not be read safely") from exc
        if after != before:
            raise RepositoryArtifactRefusal("installed add-on content changed during inspection")
        return _installed_matches_archive(after.digests, digests)

    # ---- D-039: source-aware acquisition -------------------------------------------------------------------

    def reset_source_cache(self) -> None:
        """Start of one operation: forget remembered lookups, failed hosts and origin evidence."""
        self._tp_providers: Dict[str, object] = {}
        self._failed_hosts: set = set()
        self._tp_getter = None
        self._origins_cache: Optional[Mapping[str, str]] = None
        self._sources_cache: Optional[Tuple[str, ...]] = None
        self._kodi_version_cache: Optional[str] = None
        self._kodi_version_read = False
        self._official_provider = None

    def _origin_of(self, addon_id: str) -> Optional[str]:
        """The installed third-party repository Kodi recorded for this add-on, or None. Evidence, not proof."""
        if self._installed_origins is None:
            return None
        if self._origins_cache is None:
            try:
                self._origins_cache = dict(self._installed_origins())
            except Exception:
                self._origins_cache = {}
        origin = self._origins_cache.get(addon_id)
        if not origin or origin in (OFFICIAL_REPOSITORY_ID, addon_id) or not _SAFE_ADDON_COMPONENT.fullmatch(origin):
            return None
        return origin

    def _configured_sources(self) -> Tuple[str, ...]:
        if self._sources_cache is None:
            try:
                self._sources_cache = tuple(str(item) for item in (self._file_sources() if self._file_sources else ()))
            except Exception:
                self._sources_cache = ()
        return self._sources_cache

    def _kodi_version(self) -> Optional[str]:
        if not self._kodi_version_read:
            self._kodi_version_read = True
            try:
                self._kodi_version_cache = self.get_source_metadata().get("kodi_version")
            except Exception:
                self._kodi_version_cache = None
        return self._kodi_version_cache

    def _tp_transport(self):
        if self._tp_getter is None:
            self._tp_getter = _OperationTransport(
                BoundedHttpsGetter(connect=self._https_connect, resolve=self._https_resolve), self._failed_hosts)
        return self._tp_getter

    def _origin_providers(self, origin: str):
        """Providers for the usable HTTPS directories of an installed repository, built once per operation."""
        cached = self._tp_providers.get(origin)
        if cached is None:
            try:
                xml_bytes = self._read_addon_xml_in(self._home, origin)
                if xml_bytes is None:
                    raise RepositoryArtifactUnavailable("origin repository is not installed")
                try:
                    configs, _skipped = parse_repository_directories(xml_bytes, origin, self._kodi_version())
                except RepositoryArtifactRefusal as exc:
                    raise RepositoryArtifactUnavailable("origin repository descriptor is not usable") from exc
                if not configs:
                    raise RepositoryArtifactUnavailable("origin repository has no usable HTTPS directory")
                cached = [OfficialRepositoryProvider(config, transport=self._tp_transport(), require_sidecar=False)
                          for config in configs]
            except RepositoryArtifactUnavailable as exc:
                cached = exc
            except (CaptureError, OSError):
                cached = RepositoryArtifactUnavailable("origin repository could not be read")
            self._tp_providers[origin] = cached
        if isinstance(cached, Exception):
            raise type(cached)(str(cached))
        return cached

    def _fetch_from_origin(self, origin: str, addon_id: str, version: str):
        providers = self._origin_providers(origin)
        unavailable = None
        for provider in providers:
            try:
                return provider.fetch_archive(addon_id, version)
            except RepositoryArtifactUnlisted:
                continue
            except RepositoryArtifactUnavailable as exc:
                unavailable = exc
        if unavailable is not None:
            raise unavailable
        raise RepositoryArtifactUnlisted("exact version is not listed by the origin repository")

    def _fetch_from_source(self, source: str, addon_id: str, version: str):
        """Exact file names only, in the source directory and one level below it. Never a listing, never a crawl."""
        filename = f"{addon_id}-{version}.zip"
        if source.startswith("https://"):
            try:
                base = validate_https_directory(source)
            except RepositoryArtifactRefusal as exc:
                raise RepositoryArtifactUnavailable("configured source is not a usable HTTPS directory") from exc
            transport = self._tp_transport()
            for url, tail in ((base + filename, (filename,)), (base + addon_id + "/" + filename, (addon_id, filename))):
                try:
                    return filename, transport.get(url, max_bytes=ARCHIVE_MAX_BYTES, tail=tail)
                except RepositoryArtifactNotFound:
                    continue
            raise RepositoryArtifactNotFound("configured source does not hold the exact archive")
        return filename, _read_local_source_archive(source, addon_id, filename)

    def _acquire_from(self, addon_id: str, version: str, suppliers):
        """Try the suppliers in order; the first archive that passes the exact-content gate wins.

        Raises ``RepositoryArtifactUnavailable`` when nothing could be supplied and nothing wrong was seen, and a
        plain ``RepositoryArtifactRefusal`` when an integrity or security problem was seen (never a fallback).
        """
        if (not isinstance(addon_id, str) or not _SAFE_ADDON_COMPONENT.fullmatch(addon_id)
                or not isinstance(version, str) or not _SAFE_ADDON_VERSION.fullmatch(version)):
            raise RepositoryArtifactRefusal("exact add-on identity is invalid")
        suppliers = tuple(suppliers)
        if not suppliers:
            raise RepositoryArtifactUnavailable("there is no source to look at")     # no Kodi call, no network
        details = next((item for item in self.get_installed_addons() if item.get("addonid") == addon_id), None)
        root = self._trusted_root(addon_id, details.get("path") if details else None)
        if root is None:
            raise RepositoryArtifactRefusal("installed add-on location is not trusted")
        if root is self._application:
            raise RepositoryArtifactRefusal("platform-provided add-ons are never acquired")
        before = None
        hard: Optional[RepositoryArtifactRefusal] = None
        soft: Optional[RepositoryArtifactRefusal] = None
        for label, supply in suppliers:
            if before is None:
                before = _installed_addon_snapshot(root, addon_id)
            try:
                filename, archive = supply()
            except (RepositoryArtifactUnlisted, RepositoryArtifactUnavailable):
                continue
            except RepositoryArtifactRefusal as exc:
                hard = hard or exc
                continue
            try:
                self._accept_archive(addon_id, version, root, before, archive, label, "archive")
            except (RepositoryArtifactMismatch, RepositoryArtifactCollision) as exc:
                soft = soft or exc          # D-045: may lead to a controlled local copy, never to the archive itself
                continue
            except RepositoryArtifactRefusal as exc:
                hard = hard or exc
                continue
            return filename, archive, label
        if hard is not None:
            raise RepositoryArtifactRefusal(str(hard))      # any genuine refusal outranks a fallback-eligible one
        if soft is not None:
            raise type(soft)(str(soft))
        raise RepositoryArtifactUnavailable("no source supplied the exact original")

    def get_origin_artifact(self, addon_id: str, version: str):
        """Exact original from the installed repository Kodi recorded as this add-on's origin (evidence, not proof)."""
        origin = self._origin_of(addon_id) if isinstance(addon_id, str) else None
        suppliers = () if origin is None else (
            ("origin_repository", lambda: self._fetch_from_origin(origin, addon_id, version)),)
        return self._acquire_from(addon_id, version, suppliers)

    def get_file_source_artifact(self, addon_id: str, version: str):
        """Exact original from a configured File Manager source: exact file names only, never a listing."""
        suppliers = tuple(("file_source", (lambda src=source: self._fetch_from_source(src, addon_id, version)))
                          for source in self._configured_sources())
        return self._acquire_from(addon_id, version, suppliers)

    def is_repository_only(self, addon_id: str, version: str) -> bool:
        try:
            metadata = self.read_installed_metadata(addon_id)
        except (CaptureError, OSError):
            return False
        if metadata is None or metadata.origin is not InstalledOrigin.HOME:
            return False
        return _is_repository_only_xml(metadata.xml_bytes, addon_id, version)

    def capture_repository_only_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes]]:
        """D-039: the same controlled package, authorised only if the packaged addon.xml is repository-only."""
        return self._capture_installed(addon_id, version, require_repository_only=True)

    def capture_installed_artifact(self, addon_id: str, version: str) -> Optional[Tuple[str, bytes]]:
        return self._capture_installed(addon_id, version, require_repository_only=False)

    def _capture_installed(self, addon_id: str, version: str, *, require_repository_only: bool):
        """Package the installed add-on's own files, only for its exact installed ID and version.

        Reached solely through an explicit per-add-on authorisation after the official index
        proved the exact original absent (D-033). Platform-provided add-ons are never packaged.
        The scan uses the same trusted root, no-follow traversal, bounded reads, identity and
        freshness checks as the official provider: the content that is packaged is read once,
        then the whole tree is scanned again and must be identical before the ZIP is returned.
        Any failure raises LocalCaptureRefusal or RepositoryArtifactRefusal and returns nothing.
        """
        if (not isinstance(addon_id, str) or not _SAFE_ADDON_COMPONENT.fullmatch(addon_id)
                or not isinstance(version, str) or not _SAFE_ADDON_VERSION.fullmatch(version)):
            raise LocalCaptureRefusal("exact add-on identity is invalid")
        details = next((item for item in self.get_installed_addons() if item.get("addonid") == addon_id), None)
        if details is None or details.get("version") != version:
            raise LocalCaptureRefusal("installed add-on is not the exact requested version")
        root = self._trusted_root(addon_id, details.get("path"))
        if root is None:
            raise LocalCaptureRefusal("installed add-on location is not trusted")
        if root is self._application:
            raise LocalCaptureRefusal("platform-provided add-ons are never packaged")
        first = _installed_addon_snapshot(root, addon_id, collect=True)
        files = first.contents or {}
        xml_bytes = files.get(("addon.xml",))
        if xml_bytes is None:
            raise LocalCaptureRefusal("installed add-on has no addon.xml")
        try:
            _check_addon_xml_identity(xml_bytes, addon_id, version)
        except CaptureError as exc:
            raise LocalCaptureRefusal("installed add-on metadata does not match its identity") from exc
        if require_repository_only and not _is_repository_only_xml(xml_bytes, addon_id, version):
            # Classified on the exact bytes that go into the package: replaced metadata cannot bypass consent.
            raise NotRepositoryOnly("installed add-on metadata is not repository-only")
        archive, _dropped = build_local_capture_zip(addon_id, files)
        second = _installed_addon_snapshot(root, addon_id)
        if second != first:
            raise LocalCaptureRefusal("installed add-on content changed during capture")
        try:
            validate_addon_zip(archive, expected_addon_id=addon_id, expected_version=version,
                               source=LOCAL_CAPTURE_SOURCE)
        except ArtifactValidationError as exc:
            raise LocalCaptureRefusal("local package failed exact validation") from exc
        return f"{addon_id}-{version}.zip", archive

    def get_package_cache(self, addon_id: str, version: str) -> Sequence[Tuple[str, bytes]]:
        if not self.package_cache_dir.is_dir():
            return ()
        result = []
        for path in sorted(self.package_cache_dir.glob("*.zip")):
            try:
                result.append((path.name, path.read_bytes()))
            except OSError:
                continue
        return tuple(result)

    def get_provenance(self, addon_id: str) -> Tuple[ProvenanceStatus, Mapping[str, str]]:
        if self.origin_reader is None:
            return ProvenanceStatus.UNKNOWN, {}
        return self.origin_reader(addon_id)

    def get_source_metadata(self) -> Mapping[str, str]:
        result = self.rpc("Application.GetProperties", {"properties": ["version"]})
        version = result.get("version") if isinstance(result, Mapping) else None
        if isinstance(version, Mapping):
            major = version.get("major")
            minor = version.get("minor")
            if isinstance(major, int) and isinstance(minor, int):
                return {"kodi_version": f"{major}.{minor}"}
        return {}


def _exact_local_approvals(approvals: Iterable[Tuple[str, str]]) -> frozenset:
    """Exact (addon_id, version) pairs approved for the D-033 local capture.

    A bare add-on ID, or anything else that is not a pair of non-empty strings, is refused
    outright. An ID-only approval would authorise whichever version happens to be installed.
    """
    pairs = set()
    for pair in approvals:
        if not (isinstance(pair, tuple) and len(pair) == 2
                and all(isinstance(part, str) and part for part in pair)):
            raise ValueError("local capture approvals must be exact (addon_id, version) pairs")
        pairs.add(pair)
    return frozenset(pairs)


class _OperationTransport:
    """Shares one failed-host memory across third-party lookups: a host that timed out, refused the connection or
    did not resolve is not contacted again in the same operation, so one dead repository costs one wait, not one
    wait per add-on. A 404 is a normal answer and never marks a host."""

    def __init__(self, base: BoundedHttpsGetter, failed_hosts: set):
        self._base = base
        self._failed = failed_hosts

    def get(self, url: str, **kwargs) -> bytes:
        host = urllib.parse.urlsplit(url).hostname or ""
        if host in self._failed:
            raise RepositoryArtifactUnavailable("source host was unavailable earlier in this operation")
        try:
            return self._base.get(url, **kwargs)
        except RepositoryArtifactNotFound:
            raise
        except RepositoryArtifactUnavailable:
            self._failed.add(host)
            raise


_DIR_FLAGS = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
_FILE_FLAGS = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))


def _step_open(name: str, flags: int, parent: int, *, directory: bool) -> int:
    """One descriptor-relative, no-follow open. A link or a special file is a refusal, never "missing"."""
    try:
        return os.open(name, flags, dir_fd=parent)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENXIO, errno.EOPNOTSUPP, errno.EISDIR):
            raise RepositoryArtifactRefusal("configured source holds a link or special file") from exc
        raise RepositoryArtifactUnavailable("configured source is not readable") from exc


def _read_local_source_archive(directory: str, addon_id: str, filename: str) -> bytes:
    """Read one exact file from a configured local directory.

    Every component of the directory path, and of the candidate's own path, is opened relative to the previous
    descriptor with no-follow semantics, so a link anywhere on the path (or the file itself) is refused instead of
    followed. The candidate is opened non-blocking and must be a regular file before anything is read, so a FIFO or
    another special file can neither block nor be read. Reads are bounded; every descriptor is closed.
    """
    if (not isinstance(directory, str) or not os.path.isabs(directory) or "\x00" in directory
            or os.open not in os.supports_dir_fd):
        raise RepositoryArtifactUnavailable("configured source is not a usable local directory")
    parts = [part for part in directory.split(os.sep) if part]
    if any(part in (".", "..") for part in parts):
        raise RepositoryArtifactUnavailable("configured source is not a usable local directory")
    opened = []

    def descend(start: int, names, *, last_is_file: bool) -> int:
        current = start
        for index, name in enumerate(names):
            is_file = last_is_file and index == len(names) - 1
            fd = _step_open(name, _FILE_FLAGS if is_file else _DIR_FLAGS, current, directory=not is_file)
            opened.append(fd)
            current = fd
        return current

    try:
        root = os.open(os.sep, _DIR_FLAGS)
        opened.append(root)
        try:
            base = descend(root, parts, last_is_file=False)
        except (FileNotFoundError, RepositoryArtifactRefusal) as exc:
            # A link (or missing piece) in the configured directory's own path makes the whole source unusable: it
            # is skipped, nothing is read through it, and it does not count as a security failure of any archive.
            raise RepositoryArtifactUnavailable("configured source is not a usable local directory") from exc
        for relative in ((filename,), (addon_id, filename)):
            before = len(opened)
            try:
                descriptor = descend(base, relative, last_is_file=True)
            except FileNotFoundError:
                for fd in opened[before:]:
                    os.close(fd)
                del opened[before:]
                continue
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode):
                raise RepositoryArtifactRefusal("configured source holds a link or special file")
            if details.st_size > ARCHIVE_MAX_BYTES:
                raise RepositoryArtifactRefusal("configured source file exceeds its size limit")
            chunks, total = [], 0
            while True:
                chunk = os.read(descriptor, min(65536, ARCHIVE_MAX_BYTES + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > ARCHIVE_MAX_BYTES:
                    raise RepositoryArtifactRefusal("configured source file exceeds its size limit")
            return b"".join(chunks)
        raise RepositoryArtifactNotFound("configured source does not hold the exact archive")
    except OSError as exc:
        if isinstance(exc, RepositoryArtifactUnavailable):
            raise
        raise RepositoryArtifactUnavailable("configured source is not readable") from exc
    finally:
        for fd in opened:
            try:
                os.close(fd)
            except OSError:
                pass


class ArtifactAcquirer:
    """Acquire exact artifacts in the BM-021A priority order."""

    def __init__(
        self, store: ArtifactStore, backend: InventoryBackend,
        local_capture_approvals: Iterable[Tuple[str, str]] = (),
    ):
        self.store = store
        self.backend = backend
        # Exact (addon_id, version) pairs the user approved for the D-033 last-resort local capture.
        self.local_capture_approvals = _exact_local_approvals(local_capture_approvals)

    def acquire(self, addon_id: str, version: str) -> ArtifactAcquisition:
        # D-045: a stored or cached package is only used after its exact identity and integrity are verified and, where the
        # backend can compare, its content equals the installed files. A comparison that cannot be completed safely is a
        # hard refusal (never permission to reuse); a verified difference is remembered as fallback-eligible.
        compare = getattr(self.backend, "installed_content_matches", None)
        soft: Optional[Exception] = None      # fallback-eligible evidence seen so far (never outranks a hard refusal)
        hard: Optional[Exception] = None      # a genuine refusal seen so far: no fallback

        def verdict(data) -> Optional[bool]:
            """True: use it; False: verified difference; raises RepositoryArtifactRefusal when it cannot be verified."""
            if not callable(compare):
                return True
            answer = compare(addon_id, version, data)
            return False if answer is False else True

        finder = getattr(self.store, "find_all", None)
        stored = tuple(finder(addon_id, version)) if callable(finder) else tuple(
            item for item in (self.store.find(addon_id, version),) if item is not None)
        for existing in stored:
            try:
                data = self.store.read_bytes(existing.sha256)
                validate_addon_zip(data, expected_addon_id=addon_id, expected_version=version, source="artifact_store")
            except Exception as exc:
                return ArtifactAcquisition(CaptureStatus.INVALID_PACKAGE, error=str(exc), reason="INVALID_ARCHIVE",
                                           detail=fc.D_STORE_UNREADABLE)
            try:
                usable = verdict(data)
            except RepositoryArtifactRefusal as exc:
                return self._refused(addon_id, version, exc)
            if usable:
                return ArtifactAcquisition(CaptureStatus.COMPLETE, existing, "artifact_store")
            soft = soft or RepositoryArtifactMismatch("installed add-on content differs from a stored or cached package")

        for filename, data in self.backend.get_package_cache(addon_id, version):
            try:
                validate_addon_zip(data, expected_addon_id=addon_id, expected_version=version, source="package_cache")
            except ArtifactValidationError:
                continue                                  # not this add-on's exact package: never compared, never used
            try:
                usable = verdict(data)
            except RepositoryArtifactRefusal as exc:
                return self._refused(addon_id, version, exc)
            if not usable:
                soft = soft or RepositoryArtifactMismatch("installed add-on content differs from a stored or cached package")
                continue
            try:
                metadata = self.store.import_zip(
                    data, expected_addon_id=addon_id, expected_version=version, source="package_cache"
                )
                return ArtifactAcquisition(CaptureStatus.COMPLETE, metadata, "package_cache")
            except ArtifactValidationError:
                continue
            except Exception as exc:
                return ArtifactAcquisition(CaptureStatus.INVALID_PACKAGE, error=f"{filename}: {exc}",
                                           reason="INVALID_ARCHIVE", detail=fc.D_CACHE_STORE)

        # Source-aware acquisition (D-039). The origin repository Kodi recorded for a third-party add-on is looked at
        # first, then the official repository, then configured File Manager sources; the first archive that passes exact
        # validation and equals the installed content wins. Only an unproven absence may lead to local packaging.
        unavailable_note: Optional[Exception] = None
        official_unlisted = False
        # Order: recorded origin repository -> official repository -> configured File Manager sources. A step
        # that has nothing to look at (no recorded origin, no configured source) is skipped without network use.
        for step in ("origin", "official", "file_source"):
            if step == "official":
                try:
                    candidate = self.backend.get_repository_artifact(addon_id, version)
                except RepositoryArtifactUnlisted:
                    # The only proof of unavailability from the official repository.
                    official_unlisted = True
                    continue
                except RepositoryArtifactUnavailable as exc:
                    unavailable_note = unavailable_note or exc    # proves nothing, and nothing wrong was seen
                    continue
                except (RepositoryArtifactMismatch, RepositoryArtifactCollision) as exc:
                    soft = soft or exc          # D-045: the original is valid but cannot stand for the installed copy
                    continue
                except RepositoryArtifactRefusal as exc:
                    # Integrity, security, transport and ambiguity refusals never fall back.
                    hard = hard or exc
                    continue
                if candidate is not None:
                    done = self._accept_original(addon_id, version, candidate, "repository")
                    if done.status == CaptureStatus.COMPLETE:
                        return done
                    if done.detail == fc.D_COLLISION:
                        soft = soft or RepositoryArtifactCollision("downloaded archive has case-colliding entries")
                    elif hard is None and soft is None:
                        return done
                    else:
                        # An earlier fallback-eligible result must not hide this acceptance or import failure.
                        hard = hard or RepositoryArtifactRefusal("downloaded archive failed exact validation")
                continue
            lookup = self.backend.get_origin_artifact if step == "origin" else self.backend.get_file_source_artifact
            try:
                found = lookup(addon_id, version)
            except RepositoryArtifactUnavailable:
                continue
            except (RepositoryArtifactMismatch, RepositoryArtifactCollision) as exc:
                soft = soft or exc
                continue
            except RepositoryArtifactRefusal as exc:
                hard = hard or exc
                continue
            if found is not None:
                filename, data, label = found
                done = self._accept_original(addon_id, version, (filename, data), label)
                if done.status == CaptureStatus.COMPLETE:
                    return done
                if done.detail == fc.D_COLLISION:
                    soft = soft or RepositoryArtifactCollision("downloaded archive has case-colliding entries")
                else:
                    hard = hard or RepositoryArtifactRefusal("downloaded archive failed exact validation")
        if hard is not None:
            reason, detail = classify_refusal(hard)
            return ArtifactAcquisition(
                CaptureStatus.INCOMPLETE_ARTIFACT,
                error=f"exact artifact unavailable for {addon_id} {version}: {hard}",
                reason=reason, detail=detail,
            )
        # Nothing wrong was seen and no source supplied the original. A repository add-on is packaged from its own
        # installed copy without a question: it carries only repository metadata, and the same exact, bounded,
        # twice-scanned local capture rules apply. Any other add-on still needs the user's per-add-on approval,
        # and only once the official index proved the exact original absent (D-033).
        if self.backend.is_repository_only(addon_id, version):
            # The classification above is only a hint. The authority is the addon.xml in the very snapshot that is
            # packaged: if that is not repository-only metadata, nothing is packaged automatically and the add-on
            # stays on the per-add-on consent path below.
            automatic = self._acquire_local_capture(addon_id, version, automatic=True)
            if automatic is not None:
                return automatic
        if official_unlisted or soft is not None:
            # D-045: an absent original, an original that differs from the installed copy, and an original that cannot be
            # unpacked exactly here are all answered the same way: a controlled copy of the installed files, only with
            # the per-add-on approval. Nothing here claims to know why the files differ.
            if (addon_id, version) not in self.local_capture_approvals:
                if soft is not None:
                    reason, detail = classify_refusal(soft)
                    note = f": {soft}"
                else:
                    reason, detail = "NOT_IN_OFFICIAL_INDEX", fc.D_NOT_LISTED
                    note = ": exact version is not listed in the official index"
                return ArtifactAcquisition(
                    CaptureStatus.INCOMPLETE_ARTIFACT,
                    error=f"exact artifact unavailable for {addon_id} {version}{note}",
                    local_capture_eligible=True, reason=reason, detail=detail,
                )
            return self._acquire_local_capture(addon_id, version)
        suffix = f": {unavailable_note}" if unavailable_note is not None else ""
        return ArtifactAcquisition(
            CaptureStatus.INCOMPLETE_ARTIFACT,
            error=f"exact artifact unavailable for {addon_id} {version}{suffix}",
            reason="NETWORK" if unavailable_note is not None else "ORIGINAL_UNAVAILABLE",
            detail=(classify_refusal(unavailable_note)[1] if unavailable_note is not None else fc.D_NO_SOURCE),
        )

    @staticmethod
    def _refused(addon_id: str, version: str, exc: Exception) -> ArtifactAcquisition:
        reason, detail = classify_refusal(exc)
        return ArtifactAcquisition(
            CaptureStatus.INCOMPLETE_ARTIFACT,
            error=f"exact artifact unavailable for {addon_id} {version}: {exc}", reason=reason, detail=detail)

    def _accept_original(self, addon_id: str, version: str, candidate, label: str) -> ArtifactAcquisition:
        filename, data = candidate
        try:
            validate_addon_zip(data, expected_addon_id=addon_id, expected_version=version, source=label)
            metadata = self.store.import_zip(data, expected_addon_id=addon_id, expected_version=version, source=label)
            return ArtifactAcquisition(CaptureStatus.COMPLETE, metadata, label)
        except ArtifactValidationError as exc:
            collision = _collision_text(exc) and case_collision_only(
                data, addon_id, version)                       # exact repeats and look-alike names stay refusals
            return ArtifactAcquisition(CaptureStatus.INVALID_PACKAGE, error=f"{filename}: {exc}",
                                       reason="INVALID_ARCHIVE",
                                       detail=fc.D_COLLISION if collision else fc.D_DOWNLOAD_INVALID)
        except Exception as exc:
            return ArtifactAcquisition(CaptureStatus.INVALID_PACKAGE, error=f"{filename}: {exc}",
                                       reason="INVALID_ARCHIVE", detail=fc.D_DOWNLOAD_STORE)

    def _acquire_local_capture(self, addon_id: str, version: str, *, automatic: bool = False):
        """D-033: store a controlled package of the installed files, recorded as local capture.

        ``automatic`` is only for a repository-only add-on (D-039): no approval is asked, and the artifact is
        recorded under its own source name so the summary can say how many were packaged this way."""
        # The gate comes before any package is created or imported, and checks the exact pair only.
        if not automatic and (addon_id, version) not in self.local_capture_approvals:
            return ArtifactAcquisition(
                CaptureStatus.INCOMPLETE_ARTIFACT,
                error=f"local capture is not approved for {addon_id} {version}",
                reason="LOCAL_COPY_NOT_APPROVED", detail=fc.D_NOT_APPROVED,
            )
        try:
            if automatic:
                candidate = self.backend.capture_repository_only_artifact(addon_id, version)
            else:
                candidate = self.backend.capture_installed_artifact(addon_id, version)
        except NotRepositoryOnly:
            return None
        except (LocalCaptureRefusal, RepositoryArtifactRefusal) as exc:
            return ArtifactAcquisition(
                CaptureStatus.INCOMPLETE_ARTIFACT,
                error=f"local capture refused for {addon_id} {version}: {exc}",
                reason="LOCAL_CAPTURE_REFUSED", detail=classify_refusal(exc)[1],
            )
        if candidate is None:
            return ArtifactAcquisition(
                CaptureStatus.INCOMPLETE_ARTIFACT,
                error=f"exact artifact unavailable for {addon_id} {version}",
                reason="ORIGINAL_UNAVAILABLE", detail=fc.D_NO_LOCAL,
            )
        filename, data = candidate
        try:
            source = LOCAL_REPOSITORY_CAPTURE_SOURCE if automatic else LOCAL_CAPTURE_SOURCE
            metadata = self.store.import_zip(
                data, expected_addon_id=addon_id, expected_version=version, source=source,
            )
        except Exception as exc:
            return ArtifactAcquisition(CaptureStatus.INVALID_PACKAGE, error=f"{filename}: {exc}",
                                       reason="INVALID_ARCHIVE", detail=fc.D_LOCAL_INVALID)
        return ArtifactAcquisition(CaptureStatus.COMPLETE, metadata, source)


_IMPORT_RE = re.compile(r"^import$")


def _check_addon_xml_identity(xml_bytes: bytes, addon_id: str, installed_version) -> None:
    """Refuse metadata that does not describe the inventory add-on it was read for."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise CaptureError(f"{addon_id}: malformed addon.xml") from exc
    if root.tag.rsplit("}", 1)[-1] != "addon" or root.get("id") != addon_id:
        raise CaptureError(f"{addon_id}: addon.xml identity does not match the installed add-on")
    if isinstance(installed_version, str) and installed_version and root.get("version") != installed_version:
        raise CaptureError(f"{addon_id}: addon.xml version does not match the installed add-on")


def _dependency_requires(root, addon_id):
    """Select exactly one ordinary direct requires block, or no dependencies.

    Namespace-stripped matching detects ambiguous siblings in either order;
    qualified blocks cannot supply trusted Kodi dependency declarations.
    """
    groups = [child for child in root if child.tag.rsplit("}", 1)[-1] == "requires"]
    if len(groups) > 1:
        raise CaptureError(f"{addon_id}: ambiguous requires declarations")
    if groups and groups[0].tag != "requires":
        raise CaptureError(f"{addon_id}: namespace-qualified requires declaration")
    return groups[0] if groups else None


def _parse_dependency_edges(xml_bytes: bytes, addon_id: str) -> Tuple[DependencyEdge, ...]:
    """One interpretation for capture and admission; retain every incoming minimum."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise CaptureError(f"{addon_id}: malformed addon.xml") from exc
    requires = _dependency_requires(root, addon_id)
    if requires is None:
        return ()
    edges = []
    for child in requires:
        if child.tag != "import":
            raise CaptureError(f"{addon_id}: malformed or namespace-qualified import declaration")
        target = child.attrib.get("addon", "")
        if target.startswith("kodi.binary."):
            # D-045: native platform code, recognised before any acquisition, with or without a minversion.
            raise PlatformBinaryError(f"{addon_id}: platform binary interface imports are unsupported")
        if target.startswith(("xbmc.", "kodi.")) and any(
                key.rsplit("}", 1)[-1] == "minversion" for key in child.attrib):
            raise CaptureError(f"{addon_id}: builtin minversion declarations are unsupported")
        optional_value = child.get("optional", "false")
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", target) or
                optional_value not in ("true", "True", "TRUE", "false", "False", "FALSE")):
            raise CaptureError(f"{addon_id}: malformed dependency declaration")
        optional = optional_value in ("true", "True", "TRUE")
        if not optional and target.startswith(("xbmc.", "kodi.")) and not child.get("version", "").strip():
            raise CaptureError(f"{addon_id}: mandatory builtin dependency requires a version")
        edges.append(
            DependencyEdge(target, child.attrib.get("version", ""), optional, (addon_id,))
        )
    return tuple(sorted(edges, key=lambda edge: (edge.addon_id, edge.optional, edge.min_version)))


def _builtin_version_satisfies(version: str, minimum: str) -> bool:
    """Kodi ordering on a deliberately narrow dotted-decimal subset (no padding).

    CAddonVersion compares numeric runs, but an extra dotted component sorts
    after the exhausted string: 5.17 < 5.17.0. Reject other Kodi grammars here.
    """
    def parse(value):
        if (not isinstance(value, str) or len(value) > 100 or
                not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", value)):
            return None
        parts = tuple(int(part) for part in value.split("."))
        # Stay below native signed numeric limits rather than approximate overflow.
        return parts if all(part <= 2147483647 for part in parts) else None
    actual = parse(version)
    required = () if minimum == "" else parse(minimum)
    return actual is not None and required is not None and actual >= required


def _declared_extension_points(xml_bytes: bytes, addon_id: str) -> Tuple[str, ...]:
    """Extension points an addon.xml declares. Kodi derives an add-on's type from them (D-028)."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise CaptureError(f"{addon_id}: malformed addon.xml") from exc
    return tuple(
        child.attrib.get("point", "")
        for child in root
        if child.tag.rsplit("}", 1)[-1] == "extension"
    )


def _combine_edges(edges: Iterable[DependencyEdge]) -> Tuple[DependencyEdge, ...]:
    grouped: Dict[Tuple[str, bool, str], set] = {}
    for edge in edges:
        grouped.setdefault((edge.addon_id, edge.optional, edge.min_version), set()).update(edge.required_by)
    return tuple(
        DependencyEdge(addon_id, min_version, optional, tuple(sorted(required_by)))
        for (addon_id, optional, min_version), required_by in sorted(grouped.items())
    )


def _platform_node(
    addon_id: str,
    raw: Mapping[str, object],
    optional: bool,
    edges: Sequence[DependencyEdge],
    incoming_minima: Sequence[str],
    declared_points: Sequence[str],
) -> AddonCaptureNode:
    """Record a trusted application add-on as a verified platform requirement (D-028).

    Capture records the observed identity and dependency closure only. It never
    acquires, installs, enables or disables anything. Any defect makes the node
    UNSUPPORTED, so the capture cannot complete with it.
    """
    version = raw.get("version")
    addon_type = raw.get("type", "")
    enabled = raw.get("enabled", False)
    broken = raw.get("broken", False)

    def unsupported(reason: str) -> AddonCaptureNode:
        return AddonCaptureNode(
            addon_id=addon_id,
            version=str(version or ""),
            addon_type=str(addon_type or ""),
            desired_enabled=bool(enabled),
            provenance=ProvenanceStatus.UNKNOWN,
            optional=optional,
            status=CaptureStatus.UNSUPPORTED,
            error=reason,
        )

    if (
        not isinstance(version, str) or not version
        or not isinstance(addon_type, str) or not addon_type
        or not isinstance(enabled, bool) or not isinstance(broken, bool)
    ):
        return unsupported("installed metadata is malformed")
    if broken:
        return unsupported("platform-provided add-on is broken")
    if not enabled:
        return unsupported("platform-provided add-on is disabled")
    if addon_type not in declared_points:
        return unsupported("platform-provided add-on type is not declared by its trusted metadata")
    # The observed version is evidence, so it must be parseable and must already
    # meet every minimum that the build's incoming edges declare.
    if not _strict_version_satisfies(version, ""):
        return unsupported("platform-provided add-on version is unverifiable")
    if any(not _strict_version_satisfies(version, minimum) for minimum in incoming_minima):
        return unsupported("platform-provided add-on does not satisfy a required minimum")
    return AddonCaptureNode(
        addon_id=addon_id,
        version=version,
        addon_type=addon_type,
        desired_enabled=True,
        provenance=ProvenanceStatus.UNKNOWN,
        dependency_edges=_combine_edges(edges),
        optional=optional,
        status=CaptureStatus.PLATFORM_PROVIDED,
        platform_provided=True,
    )


class CaptureCancelled(Exception):
    """Capture stopped at a safe point between add-ons; nothing was registered."""


def capture_frozen_build(
    *,
    backend: InventoryBackend,
    store: ArtifactStore,
    root_addon_ids: Sequence[str],
    build_id: str,
    name: str,
    created_at: str,
    kodi_version: str = "",
    platform: str = "",
    configuration_packages: Sequence[str] = (),
    install_policies: Sequence["FrozenInstallPolicy"] = (),
    local_capture_approvals: Iterable[Tuple[str, str]] = (),
    progress: Optional[Callable[[tuple], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    excluded_addon_ids: Iterable[str] = (),
    excluded_pairs: Iterable[Tuple[str, str]] = (),
) -> FrozenBuildCaptureResult:
    """Capture exact installed software for selected roots and dependencies.

    ``local_capture_approvals`` explicitly authorises the D-033 last-resort local capture for
    exact (addon_id, version) pairs only. It is empty by default, so no add-on is ever captured
    locally silently. Consent is a snapshot: if any approved add-on is no longer installed at the
    approved version, local capture is refused for the whole pass and nothing is packaged.
    ``excluded_addon_ids`` names packages the user chose to leave out. They are never visited, so they cannot
    re-enter through any dependency path: an optional dependency is simply not captured (the parent's declared
    dependency metadata is unchanged), an optional add-on that *requires* an excluded package is pruned with
    the dependencies only it needed, and a required path to an excluded package is an incomplete capture
    (``excluded_required``), never a silent build. Nothing on the device is touched.

    ``progress(event)`` receives ``('discover',)``, ``('analyze', addon_id)`` while the dependency graph is
    walked, and ``('addon', addon_id, index, total)`` before each non-system add-on is examined; and
    ``should_cancel()`` is polled at the top of every iteration, the only safe cancellation points:
    nothing is registered until the caller commits. Both are optional and never alter results; a
    failing callback is ignored. A true ``should_cancel()`` raises :class:`CaptureCancelled`.
    """
    def report(event):
        if progress is not None:
            try:
                progress(event)
            except Exception:
                pass

    report(('discover',))
    listing = tuple(backend.get_installed_addons())
    installed = {}
    for raw in listing:
        addon_id = raw.get("addonid")
        if isinstance(addon_id, str) and addon_id not in installed:
            installed[addon_id] = dict(raw)

    # D-045: the exclusions were authorised for exact identities. They are checked here, against the very inventory
    # snapshot this capture uses and before any graph traversal or acquisition; a changed, missing or ambiguous
    # (duplicate) identity voids the whole authorisation and the capture stops.
    for pair_id, pair_version in tuple(excluded_pairs):
        rows = [raw for raw in listing if raw.get("addonid") == pair_id]
        if len(rows) != 1 or rows[0].get("version") != pair_version:
            raise ExclusionAuthorizationVoid("excluded identity changed, is missing or is ambiguous")

    edges_by_id: Dict[str, List[DependencyEdge]] = {}
    optional_by_id: Dict[str, bool] = {}
    system_min_versions: Dict[str, str] = {}
    builtin_versions: Dict[str, Tuple[str, str]] = {}
    metadata_errors = set()
    platform_ids = set()
    declared_points_by_id: Dict[str, Tuple[str, ...]] = {}
    visiting = set()
    visited = set()
    errors: List[str] = []
    diagnostic_categories = set()
    local_candidates: List[Tuple[str, str]] = []
    exclusion_only: List[Tuple[str, str]] = []
    failures: List[ArtifactFailure] = []

    def fail(addon_id, version, reason, detail=""):
        """Record one blocking add-on. Identifier, version, reason and detail are normalized here, once, so malformed
        installed metadata can never reach presentation or a log."""
        row = ArtifactFailure(*fc.normalize_failure(addon_id, version, reason, detail))
        if row not in failures:
            failures.append(row)

    metadata_detail: Dict[str, str] = {}
    platform_binary_ids = set()

    def installed_version(addon_id):
        return (installed.get(addon_id) or {}).get("version", "")
    acquisition_seen = False
    store_only = True
    excluded = frozenset(excluded_addon_ids)
    approvals = _exact_local_approvals(local_capture_approvals)
    if any((installed.get(addon_id) or {}).get("version") != version for addon_id, version in approvals):
        # A changed or removed approved add-on voids the authorisation for this whole pass, so no
        # approved add-on is packaged or imported beside it, and nothing is captured under a new version.
        approvals = frozenset()
        diagnostic_categories.add("local_capture_snapshot_changed")

    def walk(addon_id: str, optional: bool = False) -> None:
        if addon_id in excluded:
            if not optional:
                errors.append(f"{addon_id}: excluded but required")
                diagnostic_categories.add("excluded_required")
                fail(addon_id, installed_version(addon_id), "EXCLUDED_REQUIRED", fc.D_EXCLUDED_NEEDED)
            return
        optional_by_id[addon_id] = optional_by_id.get(addon_id, True) and optional
        if addon_id in visiting:
            errors.append(f"dependency cycle at {addon_id}")
            diagnostic_categories.add("dependency_cycle")
            fail(addon_id, installed_version(addon_id), "DEPENDENCY_CYCLE", fc.D_CYCLE)
            return
        if addon_id in visited:
            return
        visited.add(addon_id)
        if _is_system_dependency(addon_id):
            from resources.lib.frozen_install import _builtin_metadata_edges
            visiting.add(addon_id)
            try:
                metadata = backend.read_verified_builtin_metadata(
                    DependencyEdge(addon_id, system_min_versions.get(addon_id, "")))
                if not isinstance(metadata, InstalledMetadata) or metadata.origin is not InstalledOrigin.APPLICATION:
                    raise CaptureError("unverified builtin metadata")
                root = ET.fromstring(metadata.xml_bytes)
                version = root.get("version", "")
                _check_addon_xml_identity(metadata.xml_bytes, addon_id, version)
                floors = root.findall("backwards-compatibility")
                abi = floors[0].get("abi", "") if len(floors) == 1 else ""
                if not abi or not _builtin_version_satisfies(version, abi):
                    raise CaptureError("invalid builtin ABI interval")
                edges = _builtin_metadata_edges(metadata, addon_id)
                if addon_id in ("xbmc.python", "xbmc.gui", "kodi.resource", "xbmc.metadata") and not any(
                        e.addon_id == "xbmc.core" and not e.optional for e in edges):
                    raise CaptureError("missing mandatory core requirement")
                builtin_versions[addon_id] = (version, abi)
                edges_by_id[addon_id] = list(edges)
                for edge in edges:
                    if _is_system_dependency(edge.addon_id):
                        system_min_versions.setdefault(edge.addon_id, edge.min_version)
                    walk(edge.addon_id, optional or edge.optional)
            except Exception:
                # Never expose native exception details or infer a version from
                # an incoming requirement when trusted metadata is unavailable.
                errors.append(f"{addon_id}: trusted builtin closure unavailable")
                diagnostic_categories.add("builtin_closure_unavailable")
                fail(addon_id, "", "BUILTIN_UNAVAILABLE", fc.D_BUILTIN_UNAVAILABLE)
                metadata_errors.add(addon_id)
            finally:
                visiting.remove(addon_id)
            return
        raw = installed.get(addon_id)
        if raw is None:
            return
        visiting.add(addon_id)
        report(('analyze', addon_id))
        metadata = backend.read_installed_metadata(addon_id, installed=listing)
        xml_bytes = None if metadata is None else metadata.xml_bytes
        if xml_bytes is None:
            # Required metadata absence blocks exactly like malformed metadata.
            # Dependency edges are never inferred from inventory RPC data.
            errors.append(f"{addon_id}: addon.xml unavailable")
            diagnostic_categories.add("metadata_unavailable")
            metadata_errors.add(addon_id)
        else:
            try:
                _check_addon_xml_identity(xml_bytes, addon_id, raw.get("version"))
                edges = _parse_dependency_edges(xml_bytes, addon_id)
                edges_by_id[addon_id] = list(edges)
                if metadata.origin is InstalledOrigin.APPLICATION:
                    declared_points_by_id[addon_id] = _declared_extension_points(xml_bytes, addon_id)
                    platform_ids.add(addon_id)
                for edge in edges:
                    if _is_system_dependency(edge.addon_id):
                        current = system_min_versions.get(edge.addon_id, "")
                        if not current or edge.min_version > current:
                            system_min_versions[edge.addon_id] = edge.min_version
                    walk(edge.addon_id, optional or edge.optional)
            except CaptureError as exc:
                errors.append(str(exc))
                diagnostic_categories.add("metadata_invalid")
                if isinstance(exc, PlatformBinaryError):
                    metadata_detail[addon_id] = fc.D_PLATFORM_BINARY
                    platform_binary_ids.add(addon_id)
                elif "builtin minversion" in str(exc):
                    metadata_detail[addon_id] = fc.D_BUILTIN_MINVERSION
                metadata_errors.add(addon_id)
        visiting.remove(addon_id)

    for root in sorted(set(root_addon_ids)):
        walk(root, False)
    if excluded:
        pruned = set()
        changed = True
        while changed:
            changed = False
            for item in sorted(visited - pruned):
                if _is_system_dependency(item):
                    continue
                needs = {e.addon_id for e in edges_by_id.get(item, ()) if not e.optional}
                if needs & (excluded | pruned):
                    if optional_by_id.get(item, False):
                        pruned.add(item)
                        changed = True
                    elif item not in {r for r in root_addon_ids} or needs & pruned:
                        errors.append(f"{item}: requires a package left out of this build")
                        diagnostic_categories.add("excluded_required")
                        fail(item, installed_version(item), "EXCLUDED_REQUIRED", fc.D_EXCLUDED_REQ)
        for item in pruned:
            edges_by_id.pop(item, None)
        reachable, stack = set(), [r for r in sorted(set(root_addon_ids)) if r in visited]
        while stack:
            current = stack.pop()
            if current in reachable or current in pruned or current in excluded:
                continue
            reachable.add(current)
            stack.extend(e.addon_id for e in edges_by_id.get(current, ()) if e.addon_id in visited)
        visited = reachable
    for root in sorted(set(root_addon_ids)):
        if root in platform_ids:
            # Trusted application add-ons are dependencies, never ordinary managed roots (D-028).
            errors.append(f"{root}: platform-provided add-on cannot be an ordinary managed root")
            diagnostic_categories.add("application_root_refused")
            fail(root, installed_version(root), "APPLICATION_ROOT_REFUSED", fc.D_APP_ROOT)

    incoming_minima: Dict[str, List[str]] = {}
    for parent_edges in edges_by_id.values():
        for edge in parent_edges:
            if edge.min_version and not edge.optional:
                incoming_minima.setdefault(edge.addon_id, []).append(edge.min_version)

    for addon_id, (version, abi) in builtin_versions.items():
        if any(not _builtin_version_satisfies(version, minimum)
               or not _builtin_version_satisfies(minimum, abi)
               for minimum in incoming_minima.get(addon_id, ())):
            errors.append(f"{addon_id}: incompatible builtin requirement")
            diagnostic_categories.add("builtin_requirement_incompatible")
            fail(addon_id, version, "BUILTIN_INCOMPATIBLE", fc.D_BUILTIN_INCOMPATIBLE)

    nodes: List[AddonCaptureNode] = []
    reportable = [item for item in sorted(visited) if not _is_system_dependency(item)]
    for addon_id in sorted(visited):
        if should_cancel is not None:
            try:
                cancelled = bool(should_cancel())
            except Exception:
                cancelled = False
            if cancelled:
                raise CaptureCancelled()
        if addon_id in reportable:
            report(('addon', addon_id, reportable.index(addon_id) + 1, len(reportable)))
        if _is_system_dependency(addon_id):
            raw = installed.get(addon_id, {})
            nodes.append(
                AddonCaptureNode(
                    addon_id=addon_id,
                    version=builtin_versions.get(addon_id, ("", ""))[0],
                    addon_type=str(raw.get("type", "system")),
                    desired_enabled=True,
                    provenance=ProvenanceStatus.UNKNOWN,
                    system=True,
                    dependency_edges=_combine_edges(edges_by_id.get(addon_id, ())),
                    optional=optional_by_id.get(addon_id, False),
                    status=CaptureStatus.SYSTEM,
                )
            )
            continue
        raw = installed.get(addon_id)
        if raw is None:
            nodes.append(
                AddonCaptureNode(
                    addon_id=addon_id,
                    version="",
                    addon_type="",
                    desired_enabled=False,
                    provenance=ProvenanceStatus.UNKNOWN,
                    optional=optional_by_id.get(addon_id, False),
                    status=CaptureStatus.MISSING,
                    error="add-on is not installed",
                )
            )
            if not optional_by_id.get(addon_id, False):
                fail(addon_id, "", "NOT_INSTALLED", fc.D_NOT_INSTALLED)
            continue
        if addon_id in platform_ids and addon_id not in metadata_errors:
            # Platform-provided: no acquisition, provenance lookup, install or enablement.
            platform_node = _platform_node(
                addon_id, raw, optional_by_id.get(addon_id, False),
                edges_by_id.get(addon_id, ()), incoming_minima.get(addon_id, ()),
                declared_points_by_id.get(addon_id, ()),
            )
            nodes.append(platform_node)
            if platform_node.status is not CaptureStatus.PLATFORM_PROVIDED:
                errors.append(f"{addon_id}: {platform_node.error}")
                diagnostic_categories.add("platform_requirement_unsatisfied")
                fail(addon_id, raw.get("version", ""), "PLATFORM_RESTRICTED", fc.D_PLATFORM)
            continue
        if addon_id in metadata_errors:
            nodes.append(
                AddonCaptureNode(
                    addon_id=addon_id,
                    version=str(raw.get("version", "")),
                    addon_type=str(raw.get("type", "")),
                    desired_enabled=bool(raw.get("enabled", False)),
                    provenance=ProvenanceStatus.UNKNOWN,
                    optional=optional_by_id.get(addon_id, False),
                    status=CaptureStatus.UNSUPPORTED,
                    error="addon.xml is unavailable or malformed",
                )
            )
            fail(addon_id, raw.get("version", ""), "METADATA_INVALID", metadata_detail.get(addon_id, fc.D_META))
            if addon_id in platform_binary_ids and _plain_pair(addon_id, raw.get("version")):
                exclusion_only.append((addon_id, raw["version"]))      # D-045: may only be left out, never packaged
            continue
        version = raw.get("version")
        addon_type = raw.get("type", "")
        enabled = raw.get("enabled", False)
        if not isinstance(version, str) or not version or not isinstance(enabled, bool):
            nodes.append(
                AddonCaptureNode(
                    addon_id, str(version or ""), str(addon_type or ""), bool(enabled),
                    ProvenanceStatus.UNKNOWN, optional=optional_by_id.get(addon_id, False),
                    status=CaptureStatus.UNSUPPORTED, error="installed metadata is malformed",
                )
            )
            fail(addon_id, version or "", "METADATA_INVALID", fc.D_META)
            continue
        provenance, detail = backend.get_provenance(addon_id)
        acquisition = ArtifactAcquirer(store, backend, approvals).acquire(addon_id, version)
        acquisition_seen = True
        store_only = store_only and acquisition.source == "artifact_store"
        if acquisition.local_capture_eligible and _plain_pair(addon_id, version):
            local_candidates.append((addon_id, version))
        status = acquisition.status
        if status == CaptureStatus.COMPLETE:
            status = CaptureStatus.COMPLETE
        node = AddonCaptureNode(
            addon_id=addon_id,
            version=version,
            addon_type=str(addon_type),
            desired_enabled=enabled,
            provenance=provenance,
            provenance_detail=dict(detail),
            artifact=acquisition.metadata,
            dependency_edges=_combine_edges(edges_by_id.get(addon_id, ())),
            optional=optional_by_id.get(addon_id, False),
            status=status,
            error=acquisition.error,
        )
        nodes.append(node)
        if status != CaptureStatus.COMPLETE:
            errors.append(f"{addon_id}: {status.value}: {acquisition.error}")
            fail(addon_id, version, acquisition.reason, acquisition.detail)

    blocking = [
        node
        for node in nodes
        if not node.system
        and node.status not in (CaptureStatus.COMPLETE, CaptureStatus.PLATFORM_PROVIDED)
        and not node.is_absent_optional_dependency
    ]
    if blocking:
        overall = next(
            (node.status for node in blocking if node.status in set(CaptureStatus)),
            CaptureStatus.UNSUPPORTED,
        )
    elif errors:
        # Every capture error is blocking: metadata, identity, and closure
        # failures make the recorded graph unreproducible, so the manifest
        # itself must say so. Nothing downstream may launder it into COMPLETE.
        overall = CaptureStatus.UNSUPPORTED
    else:
        overall = CaptureStatus.COMPLETE
    source = dict(backend.get_source_metadata())
    if not kodi_version:
        kodi_version = source.pop("kodi_version", "")
    manifest = FrozenBuildManifest(
        # Schema 2 is emitted only for platform-provided meaning, so every
        # managed-only capture keeps its schema 1 bytes and fingerprint.
        schema_version=2 if any(node.platform_provided for node in nodes) else 1,
        build_id=build_id,
        name=name,
        created_at=created_at,
        kodi_version=kodi_version,
        platform=platform,
        capture_status=overall,
        addons=tuple(nodes),
        configuration_packages=tuple(sorted(set(configuration_packages))),
        source_metadata=source,
    )
    from resources.lib.frozen_resolution import summarize_frozen_recoverability

    recoverability = summarize_frozen_recoverability(manifest, store, install_policies)
    emit("create.evidence.acquisition_store_only"
         if acquisition_seen and store_only and overall is CaptureStatus.COMPLETE
         else "create.evidence.acquisition_unverified")
    return FrozenBuildCaptureResult(
        manifest,
        tuple(sorted(set(errors))),
        recoverability,
        tuple(sorted(diagnostic_categories)),
        tuple(sorted(set(local_candidates))),
        tuple(sorted(set(failures), key=lambda f: (f.addon_id, f.version, f.reason))),
        tuple(sorted(set(exclusion_only))),
    )
