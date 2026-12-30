"""B1-B5 behavior for rule save, overwrite checkbox, restore, and preview."""

from __future__ import annotations

import os
import sys

import pytest

from doc_redactor.ruleset import (
    KIND_DETECTOR,
    KIND_PATTERN,
    LETTER_DIGIT_NAME,
    PHOTO_NAME,
    QR_NAME,
    Rule,
    common_library,
    library_item_to_rule,
)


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


def _ensure_library_rule(app, name: str) -> int:
    idx = app.ruleset.find_index(name)
    if idx is not None:
        return idx
    for item in common_library():
        if item.name == name:
            app.ruleset.rules.append(library_item_to_rule(item, enabled=True))
            return len(app.ruleset.rules) - 1
    raise AssertionError(name)


def test_b1_new_rule_overwrite_cannot_replace_image_detector(gui):
    app = gui
    for name in (QR_NAME, PHOTO_NAME):
        idx = _ensure_library_rule(app, name)
        before = app.ruleset.rules[idx]
        assert before.kind == KIND_DETECTOR
        app.new_rule()
        app.rule_form.update(
            {
                "name": name,
                "examples": "AAA-0000",
                "overwrite": True,
                "match_mode": "examples",
            }
        )
        app.save_rule()
        after = app.ruleset.rules[app.ruleset.find_index(name)]
        assert after.kind == KIND_DETECTOR
        assert after.pattern == before.pattern


def test_b2_unchanged_letter_digit_save_keeps_pattern(gui):
    app = gui
    idx = _ensure_library_rule(app, LETTER_DIGIT_NAME)
    before = app.ruleset.rules[idx].pattern
    app.edit_rule(idx)
    app.save_rule()
    after = app.ruleset.rules[idx]
    assert after.pattern == before
    import regex

    assert regex.search(after.pattern, "AAA0000")


def test_b3_name_then_examples_shows_overwrite_checkbox(gui):
    app = gui
    app.show_rules()
    app.new_rule()
    app.rules_view.refresh()
    app.rules_view._set("name", "项目号")
    app.root.update_idletasks()
    app.rules_view._set("examples", "AAA0000")
    app.root.update_idletasks()
    app.root.update()
    btn = app.rules_view._ov_btn
    assert btn is not None
    assert btn.winfo_manager() == "pack"
    assert "覆盖旧的" in str(btn.cget("text"))
    app.rule_form["overwrite"] = True
    app.rules_view._live_refresh_edit()
    assert app.rules_view._eval().duplicate
    assert app.rules_view._eval().can_save


def test_b4_restore_default_then_confirm_keeps_factory_replacement(gui):
    app = gui
    idx = next(i for i, r in enumerate(app.ruleset.rules) if r.name == "身份证号")
    app.edit_rule(idx)
    app.rule_form["replacement"] = "OLD_REPL"
    app.save_rule()
    assert app.ruleset.rules[idx].replacement == "OLD_REPL"
    app.edit_rule(idx)
    app.restore_rule_default(idx)
    assert app.rule_form.get("replacement") != "OLD_REPL"
    app.save_rule()
    assert app.ruleset.rules[idx].replacement != "OLD_REPL"
    assert "OLD_REPL" not in app.ruleset.rules[idx].replacement_text()


def test_b5_birth_date_preview_replaces_sample(gui):
    app = gui
    idx = _ensure_library_rule(app, "出生日期")
    app.show_rules()
    app.edit_rule(idx)
    app.rules_view.refresh()
    assert app.rule_form.get("locked_system")
    test = app.rules_view._live_test
    sample = "出生年月：1997.09.19"
    test.delete("1.0", "end")
    test.insert("1.0", sample)
    app.rule_form["test"] = sample
    app.rules_view._paint_after_preview()
    after = app.rules_view._live_after.get("1.0", "end-1c")
    assert "1997.09.19" not in after
    assert after != sample
