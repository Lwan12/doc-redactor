"""Rule UX helpers: tier, readiness, row actions. No tkinter.

Business copy from Lee 2026-12-30: three clear tiers, scan readiness,
and per-row actions that never silently break recognition.
项目号 / NCT 试验登记号 / 字母加数字 stay format_neutral until clarified.
"""

from __future__ import annotations

from dataclasses import dataclass

from doc_redactor.ruleset import (
    ID15_NAME,
    ID18_NAME,
    KIND_DETECTOR,
    KIND_PATTERN,
    KIND_WORDLIST,
    LETTER_DIGIT_NAME,
    PHOTO_NAME,
    PROTOCOL_LIST_NAME,
    QR_NAME,
    Rule,
    common_library,
)

# --- tiers -----------------------------------------------------------------

TIER_BUSINESS = "business_wordlist"
TIER_SYSTEM_TEXT = "system_text"
TIER_SYSTEM_IMAGE = "system_image"
TIER_CUSTOM = "custom_format"
TIER_NEUTRAL = "format_neutral"  # awaiting product clarification

TIER_LABEL = {
    TIER_BUSINESS: "业务词表",
    TIER_SYSTEM_TEXT: "系统识别",
    TIER_SYSTEM_IMAGE: "系统识别",
    TIER_CUSTOM: "自定义格式",
    TIER_NEUTRAL: "格式",  # neutral; not claiming custom or system
}

# Lee named these as system built-in recognition.
_SYSTEM_TEXT_NAMES = frozenset(
    {
        ID18_NAME,
        ID15_NAME,
        "出生日期",
        "邮箱",
        "手机号（中国大陆）",
    }
)
_SYSTEM_IMAGE_NAMES = frozenset({QR_NAME, PHOTO_NAME})

# Explicitly pending clarification — do not treat as decided custom or system.
_NEUTRAL_FORMAT_NAMES = frozenset(
    {
        "项目号",
        "NCT 试验登记号",
        LETTER_DIGIT_NAME,
    }
)

# Default example terms shipped with the library (示例词).
_EXAMPLE_TERMS: dict[str, frozenset[str]] = {}
for _item in common_library():
    if _item.kind == KIND_WORDLIST and _item.terms:
        _EXAMPLE_TERMS[_item.name] = frozenset(_item.terms)


def classify_tier(rule: Rule) -> str:
    """Map a rule to a UX tier. Neutral for undecided names."""
    if rule.kind == KIND_DETECTOR or rule.name in _SYSTEM_IMAGE_NAMES:
        return TIER_SYSTEM_IMAGE
    if rule.name in _SYSTEM_TEXT_NAMES:
        return TIER_SYSTEM_TEXT
    if rule.name in _NEUTRAL_FORMAT_NAMES:
        return TIER_NEUTRAL
    if rule.kind == KIND_WORDLIST:
        return TIER_BUSINESS
    if rule.kind == KIND_PATTERN:
        return TIER_CUSTOM
    return TIER_NEUTRAL


def tier_label(rule: Rule) -> str:
    return TIER_LABEL[classify_tier(rule)]


def is_system_locked_pattern(rule: Rule) -> bool:
    """Pattern / detector recognition must not be rewritten by the editor."""
    tier = classify_tier(rule)
    return tier in {TIER_SYSTEM_TEXT, TIER_SYSTEM_IMAGE}


def can_delete_rule(rule: Rule) -> bool:
    tier = classify_tier(rule)
    if tier in {TIER_SYSTEM_TEXT, TIER_SYSTEM_IMAGE}:
        return False
    return True


def can_edit_replacement(rule: Rule) -> bool:
    tier = classify_tier(rule)
    if tier == TIER_SYSTEM_IMAGE:
        return False
    return True


def can_edit_match(rule: Rule) -> bool:
    """Whether examples / placeholder / pattern may be edited."""
    return not is_system_locked_pattern(rule)


def case_sensitive_locked(rule_name: str) -> str | None:
    """If locked, return the reason shown next to the control; else None."""
    if rule_name == PROTOCOL_LIST_NAME:
        return "方案号清单由系统固定为不区分大小写，避免漏遮。"
    return None


# --- readiness -------------------------------------------------------------

READY = "ready"
EXAMPLE_TERMS = "example_terms"
EMPTY_TERMS = "empty_terms"
NOT_APPLICABLE = "n/a"

READY_LABEL = {
    READY: "已就绪",
    EXAMPLE_TERMS: "示例词（需换成你的）",
    EMPTY_TERMS: "待填词（当前不会命中）",
    NOT_APPLICABLE: "",
}


def readiness(rule: Rule) -> str:
    if rule.kind != KIND_WORDLIST:
        return NOT_APPLICABLE
    terms = [t for t in rule.terms if t and str(t).strip()]
    if not terms:
        return EMPTY_TERMS
    examples = _EXAMPLE_TERMS.get(rule.name)
    if examples is not None and frozenset(terms) == examples:
        return EXAMPLE_TERMS
    return READY


def readiness_label(rule: Rule) -> str:
    return READY_LABEL[readiness(rule)]


def needs_fill_before_scan(rule: Rule) -> bool:
    """Enabled wordlists that are empty or still on factory example terms."""
    if not rule.enabled:
        return False
    state = readiness(rule)
    return state in {EMPTY_TERMS, EXAMPLE_TERMS}


# --- row actions -----------------------------------------------------------

ACTION_EDIT_WORDS = "编辑词表"
ACTION_EDIT_REPL = "改替换文字"
ACTION_EDIT = "修改"
ACTION_TOGGLE_ONLY = "仅开关"
ACTION_DELETE = "删除"


@dataclass(frozen=True)
class RowActions:
    primary: str
    allow_delete: bool
    """Short cell text for the rules table 操作 column."""

    def cell_text(self) -> str:
        if self.primary == ACTION_TOGGLE_ONLY:
            return ACTION_TOGGLE_ONLY
        if self.allow_delete:
            return f"{self.primary}   {ACTION_DELETE}"
        return self.primary


def row_actions(rule: Rule) -> RowActions:
    tier = classify_tier(rule)
    if tier == TIER_BUSINESS:
        return RowActions(ACTION_EDIT_WORDS, True)
    if tier == TIER_SYSTEM_IMAGE:
        return RowActions(ACTION_TOGGLE_ONLY, False)
    if tier == TIER_SYSTEM_TEXT:
        return RowActions(ACTION_EDIT_REPL, False)
    if tier == TIER_CUSTOM:
        return RowActions(ACTION_EDIT, True)
    # Neutral format (项目号 / NCT / 字母加数字): keep editable+deletable like today,
    # but do not claim a decided tier in the label.
    return RowActions(ACTION_EDIT, True)


def library_default_rule(name: str) -> Rule | None:
    """Factory rule for a named library item, or birth_date for 出生日期."""
    from doc_redactor.ruleset import birth_date_rule, library_item_to_rule

    if name == "出生日期":
        return birth_date_rule()
    for item in common_library():
        if item.name == name:
            return library_item_to_rule(item, enabled=True)
    return None


def apply_replacement_preview(text: str, hits: list, replacement: str) -> str:
    """Build a before→after string by substituting hits right-to-left."""
    if not hits:
        return text
    out = text
    for hit in sorted(hits, key=lambda h: h.start, reverse=True):
        out = out[: hit.start] + replacement + out[hit.end :]
    return out
