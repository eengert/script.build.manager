"""Fixed vocabulary for Create failure diagnostics.

Nothing here (or anywhere downstream) quotes exception text, URLs, paths or settings. Reasons and detail sentences are
authored in this module and compared by exact membership; identifiers and versions are validated and normalized before
they may be shown or logged."""
import re

FAILURE_REASONS = frozenset({
    "ORIGINAL_UNAVAILABLE", "NOT_IN_OFFICIAL_INDEX", "CONTENT_MISMATCH", "INVALID_ARCHIVE", "NETWORK",
    "SOURCE_REFUSED", "LOCAL_CAPTURE_REFUSED", "LOCAL_COPY_NOT_APPROVED", "PLATFORM_RESTRICTED",
    "NOT_INSTALLED", "METADATA_INVALID", "DEPENDENCY_CYCLE", "EXCLUDED_REQUIRED", "APPLICATION_ROOT_REFUSED",
    "BUILTIN_UNAVAILABLE", "BUILTIN_INCOMPATIBLE", "UNKNOWN",
})

D_STORE_UNREADABLE = "stored package could not be read"
D_CACHE_STORE = "cached package could not be stored"
D_DOWNLOAD_INVALID = "downloaded archive failed exact validation"
D_DOWNLOAD_STORE = "downloaded archive could not be stored"
D_LOCAL_INVALID = "local copy failed exact validation"
D_NO_LOCAL = "no local copy could be made"
D_NO_SOURCE = "no source supplied the exact original"
D_NOT_LISTED = "exact version is not in the official index; a local copy needs your approval"
D_NOT_APPROVED = "a local copy was not approved"
D_MISMATCH = "installed add-on content differs from the downloaded archive"
D_CHECKSUM = "a checksum or size did not match"
D_TLS = "a secure connection could not be verified"
D_DNS = "a source host could not be reached"
D_TRANSFER = "a download failed or was incomplete"
D_REDIRECT = "a source redirected unexpectedly"
D_REDIRECT_UNRELATED = "a source redirected to an unrelated location and was not used"
D_REPO_CONFIG = "a repository's own description is not usable"
D_URL_REFUSED = "a source address was not acceptable (credentials, port, non-HTTPS or unsafe path)"
D_INDEX_INVALID = "a repository index was not valid"
D_INSTALLED_UNSAFE = "the installed copy could not be inspected safely"
D_IDENTITY_INVALID = "the add-on's identity is not valid"
D_PLATFORM_NEVER = "a platform-provided add-on is never acquired or packaged"
D_ARCHIVE_BAD = "the archive is malformed or unsafe"
D_AMBIGUOUS = "the repository index lists this version ambiguously"
D_UNAVAILABLE = "a source could not be reached"
D_REFUSED = "a source was refused for safety"
D_CONTENT_CHANGED = "installed add-on content changed during capture"
D_LOCAL_PRIVATE = "installed add-on contains private or local-state content"
D_LOCAL_BYTECODE = "installed add-on contains bytecode without shipped source"
D_LOCAL_BINARY = "installed add-on contains platform-specific binary content"
D_LOCAL_SIZE = "installed add-on exceeds the local capture size limit"
D_LOCAL_LINK = "installed add-on contains a link or unsupported file type"
D_LOCAL_UNSAFE = "installed add-on could not be packaged safely"
D_COLLISION = "the archive has entries that differ only by letter case, so it cannot be unpacked exactly on this device"
D_DIFF_PACKAGE = "installed files differ from a stored or cached copy of the original package"
D_DIFF_CHANGED = "some installed files differ from the archive's files"
D_DIFF_EXTRA = "the installed copy has files that are not in the archive"
D_DIFF_MISSING = "files from the archive are missing from the installed copy"
D_DIFF_CHANGED_EXTRA = "some installed files differ from the archive, and the installed copy has extra files"
D_DIFF_CHANGED_MISSING = "some installed files differ from the archive, and some archive files are missing"
D_DIFF_EXTRA_MISSING = "the installed copy has extra files and is missing some archive files"
D_DIFF_ALL = "installed files differ from the archive, with extra and missing files"
D_CYCLE = "add-on requires itself, directly or through other add-ons"
D_EXCLUDED_NEEDED = "this package is left out of the build but another add-on requires it"
D_EXCLUDED_REQ = "it needs a package that is left out of this build"
D_META = "installed add-on information is missing or malformed"
D_PLATFORM_BINARY = "it is a platform-specific binary add-on, which cannot be packaged; it can only be left out"
D_BUILTIN_MINVERSION = "it imports a built-in add-on with a minversion, which is not supported"
D_NOT_INSTALLED = "a required add-on is not installed"
D_PLATFORM = "add-on does not meet a platform requirement"
D_APP_ROOT = "a platform add-on cannot be an ordinary build root"
D_BUILTIN_UNAVAILABLE = "built-in dependency information could not be verified"
D_BUILTIN_INCOMPATIBLE = "a built-in dependency version is incompatible"

DETAILS = frozenset(v for k, v in dict(globals()).items() if k.startswith("D_"))

UNREADABLE_ID = "unreadable-id"
UNREADABLE_VERSION = "unreadable-version"

_ID = re.compile(r"[A-Za-z0-9_.\-]{1,64}")
_VERSION = re.compile(r"[0-9][0-9A-Za-z.+~\-]{0,31}")


def safe_addon_id(value):
    """The add-on ID if it is a plain Kodi identifier, else a fixed placeholder. Never raises."""
    return value if isinstance(value, str) and _ID.fullmatch(value) else UNREADABLE_ID


def safe_version(value):
    """The version if it is a plain version token; '' stays '' (not recorded); anything else a fixed placeholder."""
    if value == "":
        return ""
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else UNREADABLE_VERSION


def safe_detail(value):
    """A detail only if it is exactly one of the fixed sentences above."""
    return value if isinstance(value, str) and value in DETAILS else ""


def safe_reason(value):
    return value if isinstance(value, str) and value in FAILURE_REASONS else "UNKNOWN"


def normalize_failure(addon_id, version, reason, detail=""):
    return safe_addon_id(addon_id), safe_version(version), safe_reason(reason), safe_detail(detail)


MISMATCH_DETAILS = {
    frozenset({"changed"}): D_DIFF_CHANGED, frozenset({"extra"}): D_DIFF_EXTRA, frozenset({"missing"}): D_DIFF_MISSING,
    frozenset({"changed", "extra"}): D_DIFF_CHANGED_EXTRA, frozenset({"changed", "missing"}): D_DIFF_CHANGED_MISSING,
    frozenset({"extra", "missing"}): D_DIFF_EXTRA_MISSING, frozenset({"changed", "extra", "missing"}): D_DIFF_ALL,
}
