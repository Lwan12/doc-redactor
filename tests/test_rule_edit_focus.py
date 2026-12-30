"""Rule editor: no full refresh on typing; detectors stay detectors."""

from __future__ import annotations

import os
import sys

import pytest

from doc_redactor.rule_ux import classify_tier, TIER_SYSTEM_IMAGE
from doc_redactor.ruleset import KIND_DETECTOR, KIND_PATTERN, QR_NAME, Rule, RuleSet, common_library, library_item_to_rule


@pytest.fixture
def gui(tmp_path, monkeypatch):
    if sys.platform == "win32" and not os.environ.get("DOC_REDACTOR_GUI_TESTS"):
        pytest.skip("gui")
    monkeypatch.setenv("DOC_REDACTOR_HOME", str(tmp_path / "home"))
    os.environ.setdefault("DISPLAY", ":24")
    from doc_redactor.gui.app import App, create_root

    root, dnd = create_root()
    app = App(root, dnd, shoot=False)
    yield app
    try:
        root.destroy()
    except Exception:
        pass


def test_saving_detector_via_edit_is_blocked(gui):
    """Opening 二维码 must not rewrite it into a pattern rule."""
    app = gui
    rules = app.ruleset.rules
    idx = next(i for i, r in enumerate(rules) if r.name == QR_NAME)
    before = rules[idx]
    assert before.kind == KIND_DETECTOR
    app.edit_rule(idx)
    # edit_rule should refuse and stay on list (or not open pattern form)
    assert app.rules_page == "list" or not app.rule_form.get("locked_system")
    # kind unchanged
    assert app.ruleset.rules[idx].kind == KIND_DETECTOR
    assert classify_tier(app.ruleset.rules[idx]) == TIER_SYSTEM_IMAGE


def test_system_text_save_keeps_pattern(gui):
    app = gui
    idx = next(i for i, r in enumerate(app.ruleset.rules) if r.name == "身份证号")
    old_pattern = app.ruleset.rules[idx].pattern
    old_kind = app.ruleset.rules[idx].kind
    app.edit_rule(idx)
    assert app.rule_form.get("locked_system") is True
    app.rule_form["replacement"] = "【身份证】"
    app.rule_form["test"] = "x"
    # Even if examples/placeholder junk were present, save must keep pattern.
    app.rule_form["examples"] = "junk-should-not-matter"
    app.rule_form["placeholder"] = "####"
    app.save_rule()
    rule = app.ruleset.rules[idx]
    assert rule.kind == old_kind
    assert rule.pattern == old_pattern
    assert rule.replacement == "【身份证】"
    assert rule.enabled  # enabled not forced from form in a corrupting way


def test_typing_test_text_does_not_destroy_widgets(gui):
    app = gui
    # Open 申办方 word editor
    idx = next(i for i, r in enumerate(app.ruleset.rules) if r.name == "申办方")
    app.edit_rule(idx)
    assert app.rules_page == "words"
    app.rules_view.refresh()
    add = app.rules_view._live_add
    test = app.rules_view._live_word_test
    assert add is not None and test is not None
    add.insert("1.0", "Acme")
    app.rules_view._sync_word_incoming(add)
    assert app.word_form.get("incoming") == "Acme"
    # Typing in test must keep the same widget identities (no full rebuild)
    test.insert("end", "Z")
    app.rules_view._set_word_test(test.get("1.0", "end-1c"))
    assert app.rules_view._live_add is add
    assert app.rules_view._live_word_test is test
    assert app.word_form.get("incoming") == "Acme"
    assert add.get("1.0", "end-1c").startswith("Acme")


def test_pattern_examples_typing_keeps_focus_widgets(gui):
    app = gui
    app.new_rule()
    assert app.rules_page == "edit"
    app.rule_form["name"] = "访视编号"
    app.rule_form["match_mode"] = "examples"
    app.rules_view.refresh()
    test = app.rules_view._live_test
    assert test is not None
    test.insert("1.0", "Q")
    app.rules_view._commit_test("Q")
    assert app.rules_view._live_test is test
    assert app.rule_form.get("test") == "Q"
