"""Plain-language presentation of a replacement recovery (D-054). No actions, no authority, secret-blind.

Consumes the typed ``ReplacementRecoveryOffer`` and produces localized string identifiers with validated add-on
names and versions. It says what *will* be restored and what other changes *may remain*, so the person choosing
Recover knows what they are agreeing to. Display only; the coordinator decides and does.
"""
from dataclasses import dataclass
from enum import Enum

from resources.lib.status_model import is_plain_name


class RecoveryOutcome(str, Enum):
    """What the user is told after a recovery, as a closed set (never raw text from an operation)."""

    RESTORED = "restored"                         # versions back, updater policy restored, transaction cleared
    POLICY_NOT_RESTORED = "policy_not_restored"   # the add-on versions are back, the update setting could not be
    INCOMPLETE = "incomplete"                     # something could not be put back; the evidence was kept
    DEFERRED = "deferred"                         # put back, except an add-on a hold still keeps disabled
    NOT_AVAILABLE = "not_available"               # the transaction changed since the offer; nothing was done
    HELD_RESTORED = "held_restored"              # versions back; hold and updater quarantine remain
    RESTART_REQUIRED = "restart_required"
    FAILED = "failed"                             # anything else; nothing is discarded that could still be needed

S_RECOVER = 33051                 # action on Build Status
S_TITLE = 33052                   # "Restore Previous Versions"
S_INTRO = 33053
S_WILL_RESTORE = 33054            # "%s: back to version %s (the build wanted %s)."
S_ALREADY_BACK = 33055            # "%s is already back at version %s."
S_NOTHING_TO_PUT_BACK = 33056
S_POLICY_LINE = 33057
S_NOT_UNDONE = 33058
S_CONFIRM_BODY = 33059
S_RESTORE = 33067                 # the final confirmation's affirmative action
S_STATUS_HINT = 33066             # one line on the Build Status page
S_RESTART_SKIN = 33068            # Kodi's own skin is among the add-ons: restart Kodi after restoring it
S_HELD_POLICY = 33069
S_HELD_CONFIRM = 33070
S_CONTINUE = 33072
S_CONTINUE_REVIEW = 33073
S_CONTINUE_CONFIRM = 33074
S_CONTINUE_HINT = 33076
S_MORE_ITEMS = 32494              # "…and %d more"
S_BACK = 32113

RESULT_TEXT = {
    RecoveryOutcome.RESTORED: 33060,
    RecoveryOutcome.POLICY_NOT_RESTORED: 33061,
    RecoveryOutcome.INCOMPLETE: 33062,
    RecoveryOutcome.DEFERRED: 33063,
    RecoveryOutcome.NOT_AVAILABLE: 33064,
    RecoveryOutcome.FAILED: 33065,
    RecoveryOutcome.HELD_RESTORED: 33071,
    RecoveryOutcome.RESTART_REQUIRED: 33075,
}
RECOVERY_TEXT_IDS = frozenset(
    [S_RECOVER, S_TITLE, S_INTRO, S_WILL_RESTORE, S_ALREADY_BACK, S_NOTHING_TO_PUT_BACK, S_POLICY_LINE,
     S_CONTINUE_REVIEW, S_NOT_UNDONE, S_CONFIRM_BODY, S_HELD_POLICY, S_HELD_CONFIRM, S_RESTORE, S_STATUS_HINT, S_RESTART_SKIN, S_MORE_ITEMS, S_BACK] + list(RESULT_TEXT.values()))
MAX_LISTED = 12


@dataclass(frozen=True)
class Line:
    string_id: int
    args: tuple = ()

    def __post_init__(self):
        if (type(self.string_id) is not int or self.string_id not in RECOVERY_TEXT_IDS
                or not isinstance(self.args, tuple) or len(self.args) > 3
                or any(not ((isinstance(a, str) and 0 < len(a) <= 64 and is_plain_name(a))
                            or (type(a) is int and 0 <= a <= 100000)) for a in self.args)):
            raise ValueError('unsupported recovery text')


def _listable(item):
    """Only an add-on whose id and versions are plain, bounded text is named; anything else is counted, never shown."""
    try:
        Line(S_WILL_RESTORE, (item.addon_id, item.from_version, item.to_version))
    except ValueError:
        return False
    return True


def review_lines(offer):
    """What the review page lists, in order: the intent, each add-on, the update setting, and what is not undone."""
    if getattr(offer, "continue_install", False):
        return (Line(S_CONTINUE_REVIEW), Line(S_HELD_POLICY))
    lines = [Line(S_INTRO)]
    items = tuple(offer.items)
    if not items:
        lines.append(Line(S_NOTHING_TO_PUT_BACK))
    named = [i for i in items if _listable(i)]
    pending = [i for i in named if not i.restored]
    done = [i for i in named if i.restored]
    for item in (pending + done)[:MAX_LISTED]:
        if item.restored:
            lines.append(Line(S_ALREADY_BACK, (item.addon_id, item.from_version)))
        else:
            lines.append(Line(S_WILL_RESTORE, (item.addon_id, item.from_version, item.to_version)))
    unnamed = len(items) - min(len(named), MAX_LISTED)
    if unnamed > 0:
        lines.append(Line(S_MORE_ITEMS, (min(unnamed, 100000),)))
    lines.append(Line(S_HELD_POLICY if getattr(offer, "held", False) else S_POLICY_LINE))
    if any(i.active_skin for i in items):
        lines.append(Line(S_RESTART_SKIN))
    lines.append(Line(S_NOT_UNDONE))
    return tuple(lines)
