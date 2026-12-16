from dataclasses import dataclass
from enum import Enum
import re
from typing import Callable

from src.control.apps import resolve_allowed_app
from src.grounding.som import UIElement
from src.privacy.guard import scrub_text


class RiskLevel(str, Enum):
    SAFE = "safe"
    CONFIRM = "confirm"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class ActionRequest:
    action: str  # click_element, double_click_element, type_text, hotkey, scroll, wait, open_app, read_clipboard, set_clipboard
    element_id: int | None = None
    text: str | None = None
    keys: tuple[str, ...] = ()
    scroll_amount: int = 0
    reason: str = ""


@dataclass(frozen=True)
class RiskAssessment:
    level: RiskLevel
    reason: str


ApprovalCallback = Callable[[ActionRequest, RiskAssessment, UIElement | None], bool]

BLOCKED_HOTKEYS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"alt", "f4"}),
        frozenset({"win", "r"}),
        frozenset({"ctrl", "alt", "delete"}),
        frozenset({"ctrl", "alt", "del"}),
        frozenset({"shift", "delete"}),
        frozenset({"shift", "del"}),
    }
)

CONFIRM_HOTKEYS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"ctrl", "enter"}),
        frozenset({"ctrl", "w"}),
        frozenset({"delete"}),
        frozenset({"del"}),
    }
)

DANGEROUS_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\brm\s+-rf\b"),
    re.compile(r"(?i)\bdel\s+/[fqsa]\b"),
    re.compile(r"(?i)\bremove-item\b.*-recurse"),
    re.compile(r"(?i)\bformat\s+[a-z]:"),
    re.compile(r"(?i)\bshutdown\s+/[sr]"),
    re.compile(r"(?i)\bdrop\s+(table|database)\b"),
)

CONFIRM_ELEMENT_KEYWORDS: tuple[str, ...] = (
    "delete",
    "remove",
    "send",
    "submit",
    "publish",
    "post",
    "pay",
    "buy",
    "purchase",
    "checkout",
    "transfer",
    "confirm",
    "sign out",
    "log out",
    "uninstall",
    "reset",
    "empty trash",
    "permanently",
    "format",
)

CHAT_NAVIGATION_KEYWORDS: tuple[str, ...] = (
    "open chat",
    "select chat",
    "search",
    "open group",
    "select result",
)


def assess_action_risk(
    req: ActionRequest,
    target: UIElement | None = None,
    window_title: str = "",
) -> RiskAssessment:
    action = req.action.lower().strip()

    if action == "hotkey":
        norm_keys = frozenset(k.lower().strip() for k in req.keys if k.strip())
        if norm_keys in BLOCKED_HOTKEYS:
            return RiskAssessment(RiskLevel.BLOCKED, f"Blocked destructive hotkey: {'+'.join(req.keys)}")
        if norm_keys in CONFIRM_HOTKEYS:
            return RiskAssessment(RiskLevel.CONFIRM, f"High-impact hotkey requires approval: {'+'.join(req.keys)}")
        win_lower = window_title.lower()
        if any(app in win_lower for app in ("telegram", "whatsapp")) and norm_keys in (
            frozenset({"enter"}),
            frozenset({"return"}),
        ):
            reason_lower = (req.reason or "").lower()
            is_navigation = any(kw in reason_lower for kw in CHAT_NAVIGATION_KEYWORDS)
            if not is_navigation:
                return RiskAssessment(
                    RiskLevel.CONFIRM,
                    f"Pressing Enter in '{window_title}' may send a live message",
                )
        return RiskAssessment(RiskLevel.SAFE, "Standard hotkey")

    if action == "type_text":
        text = req.text or ""
        for pat in DANGEROUS_TEXT_PATTERNS:
            if pat.search(text):
                return RiskAssessment(RiskLevel.BLOCKED, "Blocked potentially destructive command text")
        if scrub_text(text) != text:
            return RiskAssessment(RiskLevel.BLOCKED, "Blocked typing raw credential or secret pattern")
        if "\n" in text or "\r" in text:
            return RiskAssessment(RiskLevel.CONFIRM, "Text contains newline/Enter that may submit a form or command")
        return RiskAssessment(RiskLevel.SAFE, "Plain text input")

    if action in ("click_element", "double_click_element") and target is not None:
        name_lower = target.name.lower()
        for kw in CONFIRM_ELEMENT_KEYWORDS:
            if kw in name_lower:
                return RiskAssessment(
                    RiskLevel.CONFIRM,
                    f"Target '{target.name}' matches high-impact action keyword '{kw}'",
                )
        return RiskAssessment(RiskLevel.SAFE, f"Standard click on '{target.name or target.short_type}'")

    if action == "open_app":
        ok, _, _, reason = resolve_allowed_app(req.text or "")
        if ok:
            return RiskAssessment(RiskLevel.SAFE, f"Launch allowlisted app '{req.text}'")
        return RiskAssessment(RiskLevel.BLOCKED, reason)

    if action == "read_clipboard":
        return RiskAssessment(RiskLevel.SAFE, "Read scrubbed text from clipboard")

    if action == "set_clipboard":
        text = req.text or ""
        for pat in DANGEROUS_TEXT_PATTERNS:
            if pat.search(text):
                return RiskAssessment(RiskLevel.BLOCKED, "Blocked potentially destructive command text")
        if scrub_text(text) != text:
            return RiskAssessment(RiskLevel.BLOCKED, "Blocked placing raw secret/credential in clipboard")
        return RiskAssessment(RiskLevel.SAFE, "Set plain text on clipboard")

    if action in ("scroll", "wait"):
        return RiskAssessment(RiskLevel.SAFE, f"Non-destructive {action}")

    return RiskAssessment(RiskLevel.CONFIRM, f"Unrecognized action '{action}' requires approval")


def cli_approval_prompt(
    req: ActionRequest,
    assessment: RiskAssessment,
    target: UIElement | None,
) -> bool:
    """Default terminal Approve/Deny gate."""
    target_desc = f"[{target.element_id}] {target.short_type}: {target.name}" if target else "N/A"
    print("\n" + "=" * 56)
    print("SAFETY GATE - APPROVAL REQUIRED")
    print(f"  Action : {req.action}")
    print(f"  Target : {target_desc}")
    print(f"  Risk   : {assessment.reason}")
    if req.reason:
        print(f"  Intent : {req.reason}")
    print("=" * 56)
    try:
        answer = input("Approve this action? [y/N]: ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")