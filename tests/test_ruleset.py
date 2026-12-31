from pathlib import Path

from doc_redactor.pattern_guess import TEST_HIT_WARN
from doc_redactor.pattern_guess import wrap_pattern
from doc_redactor.ruleset import (
    BUILTIN_LOCKED_PATTERN_NAMES,
    CAP_BUILTIN_LOCKED,
    CAP_CUSTOM_PATTERN,
    CAP_DETECTOR,
    CAP_WORDLIST,
    DETECTOR_REPLACEMENT_TEXT,
    DUP_SKIP,
    HINT_LETTER_DIGIT,
    ID15_NAME,
    ID18_NAME,
    KIND_DETECTOR,
    KIND_PATTERN,
    KIND_WORDLIST,
    LETTER_DIGIT_INNER,
    LETTER_DIGIT_NAME,
    MSG_IMPORT_FAIL,
    MSG_PLAN_EMPTY,
    NON_DELETABLE_RULE_NAMES,
    PHOTO_NAME,
    PROTOCOL_LIST_NAME,
    QR_NAME,
    READY_EMPTY,
    READY_OK,
    READY_SAMPLE,
    SAMPLE_WORDLIST_DEFAULTS,
    UNDO_TTL_SECONDS,
    Rule,
    RuleSet,
    add_words,
    apply_library_toggle,
    birth_date_rule,
    common_library,
    default_rules,
    factory_default_rule,
    find_word_hits,
    _compile_word_patterns,
    library_main_items,
    load_rules_file,
    load_ruleset,
    rule_capability,
    rule_readiness,
    scan_readiness_issues,
    word_dup_message,
)
from helpers import RULES


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


def test_add_rule_and_engine_hits():
    rules = RuleSet()
    rules.add(
        Rule(
            name="项目号",
            kind=KIND_PATTERN,
            examples=["ABC-2026-001"],
            pattern=r"(?<![A-Za-z0-9])(?:[A-Za-z]{3}-\d{4}-\d{3})(?![A-Za-z0-9])",
            case_sensitive=False,
        )
    )
    hits = rules.to_engine().find_hits("见 ABC-2026-001 与 abc-2026-001")
    assert len(hits) == 2
    assert {hit.category for hit in hits} == {"项目号"}


def test_import_skips_duplicate_names_by_default(tmp_path: Path):
    rules = RuleSet(
        [
            Rule(name="项目号", kind=KIND_PATTERN, pattern=r"ABC-\d+", examples=["ABC-1"]),
        ]
    )
    incoming = tmp_path / "in.yaml"
    incoming.write_text(
        "regex:\n"
        "  - name: 项目号\n"
        "    pattern: 'XYZ-\\d+'\n"
        "  - name: 邮箱\n"
        "    pattern: 'a@b.c'\n"
        "wordlists: []\n",
        encoding="utf-8",
    )
    preview = rules.preview_import(incoming)
    assert preview.new_count == 1
    assert preview.dup_count == 1
    assert preview.bad_count == 0
    dup = next(item for item in preview.items if item.status == "dup")
    assert dup.action == DUP_SKIP
    added = rules.apply_import(preview)
    assert added == 1
    assert [rule.name for rule in rules.rules] == ["项目号", "邮箱"]
    assert rules.rules[0].pattern == r"ABC-\d+"


def test_import_old_yaml_keeps_wordlist_case(tmp_path: Path):
    loaded = load_ruleset(RULES)
    names = {rule.name: rule for rule in loaded.rules}
    assert names["SPONSOR"].case_sensitive is False
    assert names["DRUG"].case_sensitive is True
    engine = loaded.to_engine()
    text = "Seen Acme Pharma and acme pharma and Fictizumab and fictizumab and ABC-2026-001."
    hits = engine.find_hits(text)
    categories = [hit.category for hit in hits]
    assert categories.count("PROJECT_ID") == 1
    assert categories.count("SPONSOR") == 2
    assert categories.count("DRUG") == 1
    assert "fictizumab" not in {hit.text for hit in hits}


def test_undo_expires_after_ten_minutes():
    clock = FakeClock()
    rules = RuleSet(
        [Rule(name="NCT号", kind=KIND_PATTERN, pattern=r"NCT\d{8}")],
        clock=clock,
    )
    rules.delete(0)
    assert rules.undo_label() == "已删除「NCT号」。10 分钟内可撤销。"
    assert not rules.rules
    assert rules.undo()
    assert rules.rules[0].name == "NCT号"

    rules.delete(0)
    clock.value = UNDO_TTL_SECONDS + 1
    assert rules.undo_label() is None
    assert not rules.undo()
    assert not rules.rules


def test_common_library_seven_items_five_checked():
    items = common_library()
    mains = library_main_items(items)
    assert len(mains) == 10
    assert [item.name for item in mains] == [
        "项目号",
        PROTOCOL_LIST_NAME,
        "申办方",
        "药名",
        "NCT 试验登记号",
        "邮箱",
        "手机号（中国大陆）",
        "身份证号",
        "二维码",
        "证件照",
    ]
    checked = [item.name for item in mains if item.default_checked]
    assert checked == [
        "项目号",
        PROTOCOL_LIST_NAME,
        "申办方",
        "药名",
        "NCT 试验登记号",
        "身份证号",
        "二维码",
        "证件照",
    ]
    sub = [item for item in items if item.is_subitem]
    assert len(sub) == 2
    assert sub[0].name == LETTER_DIGIT_NAME
    assert sub[0].default_checked is False
    assert sub[0].parent_name == PROTOCOL_LIST_NAME
    assert sub[0].hint == HINT_LETTER_DIGIT
    assert sub[1].name == "15 位旧身份证号"
    assert sub[1].default_checked is False
    assert sub[1].parent_name == "身份证号"
    kinds = {item.name: item.kind for item in items}
    assert kinds[PROTOCOL_LIST_NAME] == KIND_WORDLIST
    assert kinds["申办方"] == KIND_WORDLIST
    assert kinds["药名"] == KIND_WORDLIST
    rules = RuleSet()
    flags = [item.default_checked for item in items]
    added = rules.add_from_library(items, flags)
    assert added == 8
    names = [rule.name for rule in rules.rules]
    assert PROTOCOL_LIST_NAME in names
    assert LETTER_DIGIT_NAME not in names
    plan = next(rule for rule in rules.rules if rule.name == PROTOCOL_LIST_NAME)
    assert plan.terms == []
    assert plan.enabled is True
    assert plan.display_example() == MSG_PLAN_EMPTY
    labels = {rule.name: rule.replacement_text() for rule in rules.rules}
    assert labels["项目号"] == "[PROTOCOL]"
    assert labels[PROTOCOL_LIST_NAME] == "[PROTOCOL NO]"
    assert labels["申办方"] == "[SPONSOR]"
    assert labels["药名"] == "[STUDY DRUG]"
    assert labels["NCT 试验登记号"] == "[NCT ID]"
    sub_item = next(item for item in items if item.is_subitem)
    assert sub_item.replacement == "[PROTOCOL NO]"
    added_again = rules.add_from_library(items, flags)
    assert added_again == 0


def test_letter_digit_gated_by_protocol_list():
    items = common_library()
    checked = [item.default_checked for item in items]
    sub_i = next(i for i, item in enumerate(items) if item.is_subitem)
    parent_i = next(i for i, item in enumerate(items) if item.name == PROTOCOL_LIST_NAME)
    checked[parent_i] = False
    blocked = apply_library_toggle(items, checked, sub_i)
    assert blocked[sub_i] is False
    checked[parent_i] = True
    on = apply_library_toggle(items, checked, sub_i)
    assert on[sub_i] is True
    off_parent = apply_library_toggle(items, on, parent_i)
    assert off_parent[parent_i] is False
    assert off_parent[sub_i] is False
    rules = RuleSet()
    flags = [False] * len(items)
    flags[sub_i] = True
    assert rules.add_from_library(items, flags) == 0


def test_letter_digit_matches_fictional_protocol_ids():
    pattern = wrap_pattern(LETTER_DIGIT_INNER)
    rules = RuleSet(
        [
            Rule(
                name=LETTER_DIGIT_NAME,
                kind=KIND_PATTERN,
                pattern=pattern,
                case_sensitive=False,
            )
        ]
    )
    engine = rules.to_engine()
    text = "方案 AAA0000 与 aa-k0000 已归档，ABC-1 太短不算，BBB1111 在列。"
    hits = engine.find_hits(text)
    found = {hit.text.lower() for hit in hits}
    assert "aaa0000" in found
    assert "aa-k0000" in found
    assert "bbb1111" in found
    assert not any(hit.text.upper().startswith("ABC-1") for hit in hits)


def test_protocol_list_import_enables_and_is_case_insensitive():
    rules = RuleSet(
        [
            Rule(
                name=PROTOCOL_LIST_NAME,
                kind=KIND_WORDLIST,
                enabled=False,
                terms=[],
                case_sensitive=False,
            )
        ]
    )
    merged, added, skipped = rules.import_terms(0, ["AAA0000", "AA-K0000", "aaa0000"])
    assert rules.rules[0].enabled is True
    assert merged == ["AAA0000", "AA-K0000"]
    assert added == ["AAA0000", "AA-K0000"]
    assert skipped == ["aaa0000"]
    engine = rules.to_engine()
    hits = engine.find_hits("见 aaa0000 与 AA-K0000")
    assert len(hits) == 2


def test_wordlist_hits_case_insensitive():
    hits = find_word_hits(["AAA0000", "AA-K0000"], "编号 aaa0000、AA-K0000。", case_sensitive=False)
    assert [item[2].lower() for item in hits] == ["aaa0000", "aa-k0000"]


def _naive_find_word_hits(terms: list[str], text: str, *, case_sensitive: bool) -> list[tuple[int, int, str]]:
    import regex as re

    flags = 0 if case_sensitive else re.IGNORECASE
    found: list[tuple[int, int, str]] = []
    for term in sorted({item for item in terms if item}, key=len, reverse=True):
        for match in re.finditer(re.escape(term), text, flags):
            found.append((match.start(), match.end(), match.group(0)))
    found.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    out: list[tuple[int, int, str]] = []
    last_end = -1
    for start, end, token in found:
        if start >= last_end:
            out.append((start, end, token))
            last_end = end
    return out


def test_find_word_hits_500_words_exactness_cache_and_speed():
    import time

    _compile_word_patterns.cache_clear()
    base_terms = [f"TERM{i:04d}" for i in range(492)]
    overlap_terms = [
        "TERM0001-EXT",
        "TERM0001-EXTENDED",
        "term0002",
        "TERM0002A",
        "ABC",
        "AB",
        "BC",
        "XYZ",
        "",
        "TERM0001-EXT",
    ]
    terms = base_terms + overlap_terms
    assert len({t for t in terms if t}) == 500
    text = (
        "先看 TERM0001-EXTENDED 与 TERM0001-EXT 与 TERM0001，"
        "再看 term0002a、Term0002、TERM0002、ABC、XYZ。"
        + " 普通正文内容。" * 200
        + " TERM0489 和 TERM0123。"
    )

    for cs in (False, True):
        assert find_word_hits(terms, text, case_sensitive=cs) == _naive_find_word_hits(
            terms, text, case_sensitive=cs
        )

    # Order-independent cache hit (same unique set, shuffled order).
    before = _compile_word_patterns.cache_info()
    assert before.maxsize == 64
    reversed_terms = list(reversed(terms))
    assert find_word_hits(reversed_terms, text, case_sensitive=False) == _naive_find_word_hits(
        terms, text, case_sensitive=False
    )
    after = _compile_word_patterns.cache_info()
    assert after.hits == before.hits + 1
    assert after.misses == before.misses

    start = time.monotonic()
    for _ in range(20):
        find_word_hits(terms, text, case_sensitive=False)
    assert time.monotonic() - start < 0.5

    # >500 terms exercises chunking and exact cross-chunk overlap resolution ("ABCEFG").
    big_terms = [f"W{i:04d}" for i in range(510)] + ["ABC", "CE", "EF"]
    big_text = "ABCEFG W0001 W0509 ABC"
    for cs in (False, True):
        assert find_word_hits(big_terms, big_text, case_sensitive=cs) == _naive_find_word_hits(
            big_terms, big_text, case_sensitive=cs
        )
    assert find_word_hits(["", ""], "anything", case_sensitive=False) == []


def test_ruleset_save_atomic_and_keeps_original_on_error(tmp_path: Path, monkeypatch):
    import os

    target = tmp_path / "rules.yaml"
    rs = RuleSet([Rule(name="项目号", kind=KIND_PATTERN, pattern=r"ABC-\d+", examples=["ABC-1"])])
    rs.save(target)
    original = target.read_text(encoding="utf-8")
    assert "项目号" in original
    assert list(tmp_path.glob(".settings.*.tmp")) == []

    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    rs2 = RuleSet([Rule(name="新规则", kind=KIND_PATTERN, pattern=r"XYZ-\d+", examples=["XYZ-1"])])
    try:
        rs2.save(target)
    except OSError:
        pass
    else:
        raise AssertionError("expected OSError from os.replace")
    assert target.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob(".settings.*.tmp")) == []


def test_scan_path_and_scan_paths_detail_callbacks(tmp_path: Path, monkeypatch):
    import io
    import pymupdf
    from docx import Document
    from PIL import Image
    import doc_redactor.scan as scan_mod

    engine = RuleSet(
        [Rule(name="项目号", kind=KIND_PATTERN, pattern=r"ABC-\d{4}-\d{3}", examples=["ABC-2026-001"])]
    ).to_engine()

    # Multi-page PDF emits page progress details.
    pdf_path = tmp_path / "three.pdf"
    pdf = pymupdf.open()
    for i in range(3):
        page = pdf.new_page()
        page.insert_text((72, 72), f"ABC-2026-00{i}")
    pdf.save(pdf_path)
    pdf.close()

    pdf_details: list[str] = []
    pdf_scan = scan_mod.scan_path(pdf_path, engine, detail=pdf_details.append)
    assert pdf_scan.status == "ok"
    assert pdf_details == ["第 1 / 3 页", "第 2 / 3 页", "第 3 / 3 页"]
    for text in pdf_details:
        _assert_no_jargon(text)

    # Multi-image DOCX emits image OCR progress details (stub OCR for speed/hermeticity).
    docx_path = tmp_path / "imgs.docx"
    doc = Document()
    doc.add_paragraph("ABC-2026-001")
    for idx in range(2):
        buf = io.BytesIO()
        color = (255, 255, 255) if idx == 0 else (240, 240, 240)
        Image.new("RGB", (24, 24), color=color).save(buf, format="PNG")
        buf.seek(0)
        doc.add_picture(buf)
    doc.save(docx_path)

    monkeypatch.setattr(scan_mod, "docx_media_block_reason", lambda _p: None)
    monkeypatch.setattr(scan_mod, "analyze_image_entities", lambda _img, _eng: [])
    docx_details: list[str] = []
    docx_scan = scan_mod.scan_path(docx_path, engine, detail=docx_details.append)
    assert docx_scan.status == "ok"
    assert docx_details == ["识别第 1 / 2 张图片", "识别第 2 / 2 张图片"]
    for text in docx_details:
        _assert_no_jargon(text)

    # scan_paths forwards (index, path, detail_text) for every file.
    batch_details: list[tuple[int, str, str]] = []
    scans = scan_mod.scan_paths(
        [pdf_path, docx_path],
        engine,
        detail=lambda idx, path, msg: batch_details.append((idx, path.name, msg)),
    )
    assert len(scans) == 2
    assert batch_details == [
        (0, "three.pdf", "第 1 / 3 页"),
        (0, "three.pdf", "第 2 / 3 页"),
        (0, "three.pdf", "第 3 / 3 页"),
        (1, "imgs.docx", "识别第 1 / 2 张图片"),
        (1, "imgs.docx", "识别第 2 / 2 张图片"),
    ]


def test_missing_case_sensitive_defaults_insensitive(tmp_path: Path):
    path = tmp_path / "old.yaml"
    path.write_text(
        "regex: []\n"
        "wordlists:\n"
        "  - category: 药名\n"
        "    terms: [Fictizumab]\n",
        encoding="utf-8",
    )
    loaded = load_ruleset(path)
    assert loaded.rules[0].case_sensitive is False
    hits = loaded.to_engine().find_hits("fictizumab and Fictizumab")
    assert len(hits) == 2


def test_wordlist_duplicate_words_not_added():
    existing = ["华曜医药", "北辰制药"]
    merged, added, skipped = add_words(existing, ["华曜医药", "北辰制药", "新词药业"], case_sensitive=False)
    assert added == ["新词药业"]
    assert skipped == ["华曜医药", "北辰制药"]
    assert merged == ["华曜医药", "北辰制药", "新词药业"]
    message = word_dup_message(skipped, added)
    assert "「华曜医药」「北辰制药」已经在词表里了，没有重复添加。" in message
    assert "另外添加了 1 个新词。" in message
    _, _, skipped_case = add_words(["Acme"], ["acme"], case_sensitive=False)
    assert skipped_case == ["acme"]
    _, added_cs, skipped_cs = add_words(["Acme"], ["acme"], case_sensitive=True)
    assert added_cs == ["acme"]
    assert skipped_cs == []


def test_import_failure_message(tmp_path: Path):
    bad = tmp_path / "not-rules.txt"
    bad.write_text("this is not yaml mapping: [", encoding="utf-8")
    preview = RuleSet().preview_import(bad)
    assert preview.failed
    assert preview.message == MSG_IMPORT_FAIL


def test_import_bad_flag_uses_match_wording(tmp_path: Path):
    rules = tmp_path / "flags.yaml"
    rules.write_text(
        "regex:\n  - name: BAD\n    pattern: 'ABC'\n    flags: NOT_A_FLAG\nwordlists: []\n",
        encoding="utf-8",
    )
    loaded = load_rules_file(rules)
    message = loaded[0][1]
    assert message
    assert "正则" not in message
    assert "匹配写法" in message


def test_threshold_constant_not_in_library_copy():
    assert TEST_HIT_WARN == 20


def _assert_no_jargon(text: str) -> None:
    lowered = text.lower()
    assert "正则" not in text
    assert "regex" not in lowered
    assert "pattern" not in lowered


def test_rule_capability_all_tiers_and_lock_reasons():
    desktop = RuleSet.desktop(default_rules())
    by_name = {rule.name: rule for rule in desktop.rules}

    for name in (QR_NAME, PHOTO_NAME):
        rule = by_name[name]
        cap = rule_capability(rule)
        assert cap.tier == CAP_DETECTOR
        assert cap.is_builtin is True
        assert cap.can_edit_matching is False
        assert cap.can_edit_terms is False
        assert cap.can_edit_replacement is False
        assert cap.can_edit_case_sensitive is False
        assert cap.can_delete is True
        assert cap.kind_badge == "图片检测"
        assert cap.action_primary == "查看"
        assert rule.display_replacement() == DETECTOR_REPLACEMENT_TEXT
        _assert_no_jargon(cap.summary_desc)
        _assert_no_jargon(cap.edit_scope_hint)

    assert BUILTIN_LOCKED_PATTERN_NAMES == frozenset({
        ID18_NAME,
        ID15_NAME,
        "出生日期",
        "邮箱",
        "手机号（中国大陆）",
        LETTER_DIGIT_NAME,
    })
    assert NON_DELETABLE_RULE_NAMES == frozenset({"出生日期"})
    for name in BUILTIN_LOCKED_PATTERN_NAMES:
        rule = factory_default_rule(name, desktop=True)
        assert rule is not None
        cap = rule_capability(rule)
        assert cap.tier == CAP_BUILTIN_LOCKED
        assert cap.is_builtin is True
        assert cap.can_edit_matching is False
        assert cap.can_edit_terms is False
        assert cap.can_edit_replacement is True
        assert cap.can_edit_case_sensitive is False
        assert cap.kind_badge == "系统内置"
        assert cap.action_primary == "改替换词"
        if name == "出生日期":
            assert cap.can_delete is False
            assert cap.delete_lock_reason == "系统必选规则，如需暂不使用请在列表取消勾选停用"
        else:
            assert cap.can_delete is True
            assert cap.delete_lock_reason == ""
        _assert_no_jargon(cap.summary_desc)
        _assert_no_jargon(cap.edit_scope_hint)

    protocol = by_name[PROTOCOL_LIST_NAME]
    cap_proto = rule_capability(protocol)
    assert cap_proto.tier == CAP_WORDLIST
    assert cap_proto.is_builtin is True
    assert cap_proto.can_edit_matching is False
    assert cap_proto.can_edit_terms is True
    assert cap_proto.can_edit_replacement is True
    assert cap_proto.can_edit_case_sensitive is False
    assert cap_proto.can_delete is True
    assert cap_proto.kind_badge == "业务词表"
    assert cap_proto.action_primary == "去填词"
    assert cap_proto.case_lock_reason == "方案号清单固定不区分大小写，防止漏遮大小写变体"
    _assert_no_jargon(cap_proto.summary_desc)
    _assert_no_jargon(cap_proto.edit_scope_hint)

    sponsor = by_name["申办方"]
    cap_sponsor = rule_capability(sponsor)
    assert cap_sponsor.tier == CAP_WORDLIST
    assert cap_sponsor.is_builtin is True
    assert cap_sponsor.can_edit_case_sensitive is True
    assert cap_sponsor.action_primary == "改词表"
    assert cap_sponsor.case_lock_reason == ""

    custom_wl = Rule(name="自定义词表", kind=KIND_WORDLIST, terms=["星辰药业"])
    cap_custom_wl = rule_capability(custom_wl)
    assert cap_custom_wl.tier == CAP_WORDLIST
    assert cap_custom_wl.is_builtin is False
    assert cap_custom_wl.can_edit_case_sensitive is True
    assert cap_custom_wl.action_primary == "改词表"

    project = by_name["项目号"]
    cap_proj = rule_capability(project)
    assert cap_proj.tier == CAP_CUSTOM_PATTERN
    assert cap_proj.is_builtin is True
    assert cap_proj.can_edit_matching is True
    assert cap_proj.can_edit_terms is False
    assert cap_proj.can_edit_replacement is True
    assert cap_proj.can_edit_case_sensitive is True
    assert cap_proj.can_delete is True
    assert cap_proj.kind_badge == "格式规则"
    assert cap_proj.action_primary == "修改"
    assert project.display_replacement() == "[PROTOCOL]"
    _assert_no_jargon(cap_proj.summary_desc)
    _assert_no_jargon(cap_proj.edit_scope_hint)

    nct = by_name["NCT 试验登记号"]
    assert rule_capability(nct).tier == CAP_CUSTOM_PATTERN
    assert rule_capability(nct).is_builtin is True

    custom_pat = Rule(name="内部编号", kind=KIND_PATTERN, pattern=r"ZX-\d+", examples=["ZX-001"])
    cap_custom = rule_capability(custom_pat)
    assert cap_custom.tier == CAP_CUSTOM_PATTERN
    assert cap_custom.is_builtin is False
    assert cap_custom.can_edit_matching is True
    assert cap_custom.can_edit_case_sensitive is True
    assert cap_custom.can_delete is True


def test_rule_readiness_and_scan_readiness_issues():
    assert SAMPLE_WORDLIST_DEFAULTS == {
        "申办方": ("Acme Pharma",),
        "药名": ("Fictizumab",),
    }
    empty_wl = Rule(name=PROTOCOL_LIST_NAME, kind=KIND_WORDLIST, enabled=True, terms=[])
    r_empty = rule_readiness(empty_wl)
    assert r_empty.state == READY_EMPTY
    assert r_empty.badge == "待填词"
    assert r_empty.detail == "还没有词，当前不会命中"
    assert r_empty.needs_attention is True

    sample_wl = Rule(name="申办方", kind=KIND_WORDLIST, enabled=True, terms=["  acme pharma  "])
    r_sample = rule_readiness(sample_wl)
    assert r_sample.state == READY_SAMPLE
    assert r_sample.badge == "仅示例词"
    assert r_sample.detail == "仅含示例词（acme pharma），请换成真实名称"
    assert r_sample.needs_attention is True

    real_wl = Rule(name="申办方", kind=KIND_WORDLIST, enabled=True, terms=["Acme Pharma", "华曜医药"])
    r_ok = rule_readiness(real_wl)
    assert r_ok.state == READY_OK
    assert r_ok.badge == "已就绪"
    assert r_ok.needs_attention is False

    disabled_empty = Rule(name="备用词表", kind=KIND_WORDLIST, enabled=False, terms=[])
    rules = [
        empty_wl,
        sample_wl,
        real_wl,
        disabled_empty,
        Rule(name=QR_NAME, kind=KIND_DETECTOR, enabled=True),
        Rule(name="项目号", kind=KIND_PATTERN, enabled=True, examples=["AAA-0000-000"]),
    ]
    issues = scan_readiness_issues(rules)
    assert [(i.rule_name, i.state, i.action_label) for i in issues] == [
        (PROTOCOL_LIST_NAME, READY_EMPTY, "去填词"),
        ("申办方", READY_SAMPLE, "改词表"),
    ]
    for issue in issues:
        _assert_no_jargon(issue.message)
        _assert_no_jargon(issue.action_label)

    # Whitespace-only wordlist counts as empty.
    blank_wl = Rule(name="空白词表", kind=KIND_WORDLIST, enabled=True, terms=["   "])
    assert rule_readiness(blank_wl).state == READY_EMPTY


def test_factory_default_rule_and_single_rule_reset_with_undo():
    clock = FakeClock()
    rules = RuleSet(RuleSet.desktop(default_rules()).rules, clock=clock)
    assert factory_default_rule("不存在") is None
    assert factory_default_rule("出生日期", desktop=True) is not None
    assert factory_default_rule("出生日期", desktop=False) is None
    email_factory = factory_default_rule("邮箱", desktop=True)
    assert email_factory is not None
    assert email_factory.enabled is True
    assert email_factory.pattern

    assert rules.is_rule_modified(-1) is False
    assert rules.is_rule_modified(99) is False
    assert rules.is_rule_modified(0) is False
    assert rules.reset_rule(0) is False
    assert rules.undo_label() is None

    # Modify two rules and add a custom rule.
    proj_idx = rules.find_index("项目号")
    sponsor_idx = rules.find_index("申办方")
    birth_idx = rules.find_index("出生日期")
    assert proj_idx is not None and sponsor_idx is not None and birth_idx is not None

    rules.rules[proj_idx].replacement = "[PRJ-CUSTOM]"
    rules.rules[sponsor_idx].terms = ["华曜医药"]
    rules.rules[birth_idx].replacement = "[DOB-CUSTOM]"
    rules.add(Rule(name="自定义规则", kind=KIND_PATTERN, pattern=r"ZX-\d+", examples=["ZX-1"]))
    custom_idx = rules.find_index("自定义规则")
    assert custom_idx is not None

    assert rules.is_rule_modified(proj_idx) is True
    assert rules.is_rule_modified(sponsor_idx) is True
    assert rules.is_rule_modified(birth_idx, desktop=True) is True
    assert rules.is_rule_modified(birth_idx, desktop=False) is False
    assert rules.is_rule_modified(custom_idx) is False
    assert rules.reset_rule(custom_idx) is False
    assert rules.reset_rule(birth_idx, desktop=False) is False

    # Reset ONLY 项目号; 申办方 and 出生日期 remain modified.
    assert rules.reset_rule(proj_idx) is True
    assert rules.rules[proj_idx].replacement == "[PROTOCOL]"
    assert rules.is_rule_modified(proj_idx) is False
    assert rules.rules[sponsor_idx].terms == ["华曜医药"]
    assert rules.rules[birth_idx].replacement == "[DOB-CUSTOM]"
    assert rules.undo_label() is not None
    _assert_no_jargon(rules.undo_label() or "")

    assert rules.undo() is True
    assert rules.rules[proj_idx].replacement == "[PRJ-CUSTOM]"
    assert rules.rules[sponsor_idx].terms == ["华曜医药"]

    assert rules.reset_rule(birth_idx, desktop=True) is True
    assert rules.rules[birth_idx].pattern == birth_date_rule().pattern
    assert rules.rules[birth_idx].replacement == ""
    clock.value = UNDO_TTL_SECONDS + 1
    assert rules.undo_label() is None
    assert rules.undo() is False


def test_update_replacement_preserves_matching_fields_and_supports_undo():
    import regex as re

    clock = FakeClock()
    original = Rule(
        name="出生日期",
        kind=KIND_PATTERN,
        enabled=True,
        examples=["出生年月：1997.09.19"],
        placeholder="",
        pattern=birth_date_rule().pattern,
        case_sensitive=True,
        extra_flags=int(re.MULTILINE),
        replacement="",
        terms=[],
    )
    rules = RuleSet([original], clock=clock)
    rules.update_replacement(0, "  [BIRTHDAY]  ")
    updated = rules.rules[0]
    assert updated.replacement == "[BIRTHDAY]"
    assert updated.replacement_text() == "[BIRTHDAY]"
    assert updated.pattern == original.pattern
    assert updated.kind == KIND_PATTERN
    assert updated.extra_flags == int(re.MULTILINE)
    assert updated.examples == ["出生年月：1997.09.19"]
    assert updated.terms == []
    assert updated.case_sensitive is True
    assert rules.undo_label() is not None
    _assert_no_jargon(rules.undo_label() or "")

    # Blank string clears to "" so redaction_label fallback applies cleanly.
    rules.update_replacement(0, "   ")
    assert rules.rules[0].replacement == ""
    assert rules.rules[0].replacement_text() == "[REDACTED:出生日期]"
    assert rules.undo() is True
    assert rules.rules[0].replacement == "[BIRTHDAY]"


def test_default_rules_preserved():
    defaults = default_rules()
    assert len(defaults) == 8
    assert [r.name for r in defaults] == [
        "项目号",
        PROTOCOL_LIST_NAME,
        "申办方",
        "药名",
        "NCT 试验登记号",
        ID18_NAME,
        QR_NAME,
        PHOTO_NAME,
    ]
    terms = [t for r in defaults for t in r.terms]
    assert "Acme Pharma" in terms
    assert "Fictizumab" in terms


def test_restore_defaults_undo_with_meta_and_wipe_on_mutation():
    clock = FakeClock()
    rules = RuleSet(default_rules(), clock=clock)
    orig_meta = {"lib_checked": [True, False], "remove_hf": False}
    rules.restore_defaults(label="已恢复默认。", desktop=True, meta=orig_meta)
    # Mutating caller dict must not corrupt saved undo metadata.
    orig_meta["lib_checked"].append(True)
    ok, meta = rules.undo_with_meta()
    assert ok is True
    assert meta == {"lib_checked": [True, False], "remove_hf": False}
    assert rules.undo_with_meta() == (False, None)

    # Subsequent mutation overwrites UndoRecord with meta=None.
    rules.restore_defaults(label="已恢复默认。", desktop=True, meta={"lib_checked": [True], "remove_hf": True})
    rules.delete(0)
    assert rules.undo_with_meta() == (True, None)

    # Expired undo record also clears metadata cleanly.
    rules.restore_defaults(label="已恢复默认。", desktop=True, meta={"lib_checked": [True], "remove_hf": False})
    clock.value = UNDO_TTL_SECONDS + 1
    assert rules.undo_with_meta() == (False, None)
