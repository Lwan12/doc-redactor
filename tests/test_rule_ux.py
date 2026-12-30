"""Behavior of rule tiers, readiness, and row actions."""

from __future__ import annotations

from doc_redactor.rule_ux import (
    ACTION_EDIT,
    ACTION_EDIT_REPL,
    ACTION_EDIT_WORDS,
    ACTION_TOGGLE_ONLY,
    EMPTY_TERMS,
    EXAMPLE_TERMS,
    READY,
    TIER_BUSINESS,
    TIER_CUSTOM,
    TIER_NEUTRAL,
    TIER_SYSTEM_IMAGE,
    TIER_SYSTEM_TEXT,
    apply_replacement_preview,
    case_sensitive_locked,
    classify_tier,
    needs_fill_before_scan,
    readiness,
    row_actions,
    tier_label,
)
from doc_redactor.pattern_guess import TestHit
from doc_redactor.ruleset import (
    KIND_DETECTOR,
    KIND_PATTERN,
    KIND_WORDLIST,
    LETTER_DIGIT_NAME,
    PHOTO_NAME,
    PROTOCOL_LIST_NAME,
    QR_NAME,
    Rule,
    library_item_to_rule,
    common_library,
)


def _lib(name: str) -> Rule:
    for item in common_library():
        if item.name == name:
            return library_item_to_rule(item, enabled=True)
    raise AssertionError(name)


def test_tiers_match_lee_named_groups():
    assert classify_tier(_lib("申办方")) == TIER_BUSINESS
    assert classify_tier(_lib("药名")) == TIER_BUSINESS
    assert classify_tier(_lib(PROTOCOL_LIST_NAME)) == TIER_BUSINESS
    assert classify_tier(_lib("身份证号")) == TIER_SYSTEM_TEXT
    assert classify_tier(_lib("邮箱")) == TIER_SYSTEM_TEXT
    assert classify_tier(_lib("手机号（中国大陆）")) == TIER_SYSTEM_TEXT
    assert classify_tier(_lib(QR_NAME)) == TIER_SYSTEM_IMAGE
    assert classify_tier(_lib(PHOTO_NAME)) == TIER_SYSTEM_IMAGE
    custom = Rule(name="访视编号", kind=KIND_PATTERN, pattern=r"V\d+")
    assert classify_tier(custom) == TIER_CUSTOM


def test_undecided_format_names_stay_neutral():
    """项目号 / NCT / 字母加数字 must not be forced into a decided tier."""
    assert classify_tier(_lib("项目号")) == TIER_NEUTRAL
    assert classify_tier(_lib("NCT 试验登记号")) == TIER_NEUTRAL
    assert classify_tier(_lib(LETTER_DIGIT_NAME)) == TIER_NEUTRAL
    assert tier_label(_lib("项目号")) == "格式"


def test_readiness_for_wordlists():
    sponsor = _lib("申办方")
    assert readiness(sponsor) == EXAMPLE_TERMS
    empty = Rule(name="申办方", kind=KIND_WORDLIST, terms=[], enabled=True)
    assert readiness(empty) == EMPTY_TERMS
    filled = Rule(name="申办方", kind=KIND_WORDLIST, terms=["北辰制药"], enabled=True)
    assert readiness(filled) == READY
    assert readiness(_lib(QR_NAME)) == "n/a"


def test_needs_fill_only_when_enabled_and_weak():
    empty = Rule(name="药名", kind=KIND_WORDLIST, terms=[], enabled=True)
    assert needs_fill_before_scan(empty)
    empty.enabled = False
    assert not needs_fill_before_scan(empty)
    assert needs_fill_before_scan(_lib("申办方"))
    assert not needs_fill_before_scan(_lib("项目号"))


def test_row_actions_by_tier():
    assert row_actions(_lib("申办方")).primary == ACTION_EDIT_WORDS
    assert row_actions(_lib("申办方")).allow_delete
    assert row_actions(_lib("身份证号")).primary == ACTION_EDIT_REPL
    assert not row_actions(_lib("身份证号")).allow_delete
    assert row_actions(_lib(QR_NAME)).primary == ACTION_TOGGLE_ONLY
    assert not row_actions(_lib(QR_NAME)).allow_delete
    assert "仅开关" == row_actions(_lib(QR_NAME)).cell_text()
    custom = Rule(name="访视编号", kind=KIND_PATTERN, pattern=r"V\d+")
    assert row_actions(custom).primary == ACTION_EDIT
    assert row_actions(custom).allow_delete


def test_protocol_case_lock_reason():
    assert case_sensitive_locked(PROTOCOL_LIST_NAME)
    assert case_sensitive_locked("申办方") is None


def test_replacement_preview_substitutes_hits():
    text = "见 Acme Pharma 与 Acme Pharma 公司"
    hits = [
        TestHit(start=2, end=13, text="Acme Pharma"),
        TestHit(start=16, end=27, text="Acme Pharma"),
    ]
    out = apply_replacement_preview(text, hits, "【申办方】")
    assert out == "见 【申办方】 与 【申办方】 公司"
    assert "Acme Pharma" not in out
