import time

import pytest

from doc_redactor.idcard import checksum_char
from doc_redactor.pattern_guess import (
    MODE_ADVANCED,
    MODE_EXAMPLES,
    MODE_PLACEHOLDER,
    MODE_TEMPLATE,
    MSG_ADVANCED_EMPTY,
    MSG_EMPTY,
    MSG_GUESSED,
    MSG_NO_HIT,
    MSG_TIMEOUT,
    MSG_TOO_MANY,
    MSG_UNSURE,
    REGEX_PREVIEW_TIMEOUT,
    REGEX_SCAN_TIMEOUT,
    TEMPLATES,
    TEST_HIT_WARN,
    TestHit,
    evaluate_rule_form,
    _compile_rule_regex,
    find_rule_test_hits,
    find_test_hits,
    guess_from_examples,
    guess_from_placeholder,
    infer_input_mode,
    preview_replacement,
    strip_pattern_wrapper,
    too_many_test_hits,
    wrap_pattern,
)
from doc_redactor.ruleset import (
    ID15_NAME,
    ID18_NAME,
    KIND_DETECTOR,
    KIND_PATTERN,
    KIND_WORDLIST,
    QR_NAME,
    Rule,
    birth_date_rule,
    factory_default_rule,
)


def test_guess_project_id_shape():
    guessed = guess_from_examples(["ABC-2026-001", "PRJ-2026-017"])
    assert guessed.ok
    assert guessed.description == "字母 3 位 + 横线 + 4 位数字 + 横线 + 3 位数字"


def test_guess_unsure_when_examples_differ():
    guessed = guess_from_examples(["ABC-2026-001", "华曜医药"])
    assert guessed.unsure


def test_placeholder_proj_hashes():
    guessed = guess_from_placeholder("PROJ-####")
    assert guessed.ok
    assert guessed.description == "固定文字「PROJ」 + 横线 + 4 位数字"
    text = "PROJ-2026 与 PROJ-0042 已归档，PRJ-2026-017 不算。"
    hits = find_test_hits(guessed.inner_pattern, text, case_sensitive=False)
    assert [hit.text for hit in hits] == ["PROJ-2026", "PROJ-0042"]


def test_too_many_threshold_20_and_21():
    assert too_many_test_hits(20) is False
    assert too_many_test_hits(21) is True
    assert TEST_HIT_WARN == 20
    numbers = " ".join(f"N{i:03d}" for i in range(21))
    eval20 = evaluate_rule_form(
        name="编号",
        examples_text="N000",
        placeholder="N###",
        test_text=" ".join(f"N{i:03d}" for i in range(20)),
        existing_names=[],
    )
    assert eval20.status != "toomany"
    assert len(eval20.hits) == 20
    eval21 = evaluate_rule_form(
        name="编号",
        examples_text="N000",
        placeholder="N###",
        test_text=numbers,
        existing_names=[],
    )
    assert eval21.status == "toomany"
    assert len(eval21.hits) == 21
    assert eval21.can_save
    assert str(TEST_HIT_WARN) not in eval21.message
    assert eval21.message == MSG_TOO_MANY.format(n=21)


def test_prompt_strings_match_spec():
    empty = evaluate_rule_form(
        name="",
        examples_text="",
        placeholder="",
        test_text="",
        existing_names=[],
    )
    assert empty.message == MSG_EMPTY
    guessing = evaluate_rule_form(
        name="",
        examples_text="ABC-2026-001",
        placeholder="",
        test_text="",
        existing_names=[],
        guessing=True,
    )
    assert guessing.message == "正在根据例子找规律…"
    guessed = evaluate_rule_form(
        name="访视项目号",
        examples_text="ABC-2026-001",
        placeholder="",
        test_text="",
        existing_names=[],
    )
    assert guessed.message == MSG_GUESSED.format(desc="字母 3 位 + 横线 + 4 位数字 + 横线 + 3 位数字")
    guessed_hits = evaluate_rule_form(
        name="访视项目号",
        examples_text="AAA-0000-000",
        placeholder="",
        test_text="本次访视按 AAA-0000-000 方案执行。",
        existing_names=[],
    )
    assert guessed_hits.status == "guessed"
    assert guessed_hits.message.endswith("命中 1 处。")
    assert "找到了：" in guessed_hits.message
    unsure = evaluate_rule_form(
        name="x",
        examples_text="ABC-2026-001\n华曜医药",
        placeholder="",
        test_text="hello",
        existing_names=[],
    )
    assert unsure.message == MSG_UNSURE
    nohit = evaluate_rule_form(
        name="访视项目号",
        examples_text="ABC-2026-001",
        placeholder="",
        test_text="今天的访视按计划进行，没有新的安全性事件。",
        existing_names=[],
    )
    assert nohit.message == MSG_NO_HIT
    assert nohit.can_save
    invalid = evaluate_rule_form(
        name="访视项目号",
        examples_text="ABC-2026-001",
        placeholder="",
        test_text="ABC-2026-001",
        existing_names=[],
        advanced="PRJ-(\\d{4}",
    )
    assert invalid.status == "invalid"
    assert "括号没有配对" in invalid.message
    dup = evaluate_rule_form(
        name="项目号",
        examples_text="ABC-2026-001",
        placeholder="",
        test_text="ABC-2026-001",
        existing_names=["项目号"],
    )
    assert dup.status == "dup"
    assert dup.message == "已经有一条叫「项目号」的规则了。请换个名字，或选择「覆盖旧的」。"
    assert not dup.can_save


def test_wrap_adds_boundaries():
    assert wrap_pattern(r"ABC") == r"(?<![A-Za-z0-9])(?:ABC)(?![A-Za-z0-9])"


def test_input_mode_isolation():
    # MODE_EXAMPLES ignores placeholder, template, and advanced.
    ev_ex_empty = evaluate_rule_form(
        name="规则A",
        examples_text="",
        placeholder="PROJ-####",
        template=TEMPLATES[1],
        advanced=r"ZX-\d+",
        test_text="PROJ-1234 ZX-9",
        existing_names=[],
        input_mode=MODE_EXAMPLES,
    )
    assert ev_ex_empty.status == "empty"
    assert ev_ex_empty.can_save is False
    assert ev_ex_empty.pattern == ""

    ev_ex = evaluate_rule_form(
        name="规则A",
        examples_text="AB-12",
        placeholder="PROJ-####",
        template=TEMPLATES[1],
        advanced=r"ZX-\d+",
        test_text="AB-12 PROJ-1234 ZX-9",
        existing_names=[],
        input_mode=MODE_EXAMPLES,
    )
    assert ev_ex.status == "guessed"
    assert [h.text for h in ev_ex.hits] == ["AB-12"]
    assert ev_ex.can_save is True

    # MODE_PLACEHOLDER ignores examples, template, and advanced.
    ev_ph = evaluate_rule_form(
        name="规则B",
        examples_text="AB-12",
        placeholder="PROJ-####",
        template=TEMPLATES[1],
        advanced=r"ZX-\d+",
        test_text="AB-12 PROJ-1234 ZX-9",
        existing_names=[],
        input_mode=MODE_PLACEHOLDER,
    )
    assert ev_ph.status == "guessed"
    assert [h.text for h in ev_ph.hits] == ["PROJ-1234"]
    assert ev_ph.can_save is True

    # MODE_TEMPLATE ignores examples, placeholder, and advanced; defaults to TEMPLATES[0].
    ev_tpl = evaluate_rule_form(
        name="规则C",
        examples_text="AB-12",
        placeholder="PROJ-####",
        template=None,
        template_letters=2,
        template_sep="-",
        template_digits=3,
        template_digits2=0,
        advanced=r"ZX-\d+",
        test_text="AB-123 PROJ-1234 ZX-9",
        existing_names=[],
        input_mode=MODE_TEMPLATE,
    )
    assert ev_tpl.status == "guessed"
    assert [h.text for h in ev_tpl.hits] == ["AB-123"]
    assert ev_tpl.can_save is True

    # MODE_ADVANCED ignores examples/placeholder/template (even unsure examples).
    ev_adv_empty = evaluate_rule_form(
        name="规则D",
        examples_text="AB-12",
        placeholder="PROJ-####",
        template=TEMPLATES[0],
        advanced="   ",
        test_text="AB-12",
        existing_names=[],
        input_mode=MODE_ADVANCED,
    )
    assert ev_adv_empty.status == "empty"
    assert ev_adv_empty.message == MSG_ADVANCED_EMPTY
    assert ev_adv_empty.can_save is False

    ev_adv_ok = evaluate_rule_form(
        name="规则D",
        examples_text="ABC-2026-001\n华曜医药",
        placeholder="PROJ-####",
        template=TEMPLATES[1],
        advanced=wrap_pattern(r"ZX-\d{3}"),
        test_text="编号 ZX-007 与 PROJ-1234",
        existing_names=[],
        input_mode=MODE_ADVANCED,
    )
    assert ev_adv_ok.status == "guessed"
    assert ev_adv_ok.guess.description == "按高级匹配写法识别"
    assert ev_adv_ok.pattern == wrap_pattern(r"ZX-\d{3}")
    assert [h.text for h in ev_adv_ok.hits] == ["ZX-007"]
    assert ev_adv_ok.can_save is True
    assert "正则" not in ev_adv_ok.message
    assert "regex" not in ev_adv_ok.message.lower()
    assert "pattern" not in ev_adv_ok.message.lower()

    ev_adv_bad = evaluate_rule_form(
        name="规则D",
        examples_text="ABC-2026-001",
        placeholder="PROJ-####",
        template=TEMPLATES[0],
        advanced=r"ZX-(\d{3}",
        test_text="ZX-007",
        existing_names=[],
        input_mode=MODE_ADVANCED,
    )
    assert ev_adv_bad.status == "invalid"
    assert ev_adv_bad.invalid is True
    assert ev_adv_bad.can_save is False
    assert "括号没有配对" in ev_adv_bad.message

    with pytest.raises(ValueError):
        evaluate_rule_form(
            name="x",
            examples_text="",
            placeholder="",
            test_text="",
            existing_names=[],
            input_mode="bogus",
        )


def test_strip_pattern_wrapper_no_double_wrap_and_balanced_guard():
    inner = r"[A-Za-z]{3}-\d{4}-\d{3}"
    wrapped = wrap_pattern(inner)
    assert strip_pattern_wrapper(wrapped) == inner
    assert strip_pattern_wrapper(wrap_pattern(wrapped)) == inner
    assert wrap_pattern(strip_pattern_wrapper(wrapped)) == wrapped
    assert strip_pattern_wrapper(inner) == inner
    assert strip_pattern_wrapper("") == ""

    # Must NOT strip when the inner ')' closes the outer '(?:' early.
    tricky = r"(?<![A-Za-z0-9])(?:foo)|(?:bar)(?![A-Za-z0-9])"
    assert strip_pattern_wrapper(tricky) == tricky

    # Character class containing literal ')' must not confuse balance tracking.
    with_class = wrap_pattern(r"A[)]B")
    assert strip_pattern_wrapper(with_class) == r"A[)]B"


def test_infer_input_mode():
    # Placeholder wins.
    assert infer_input_mode(Rule(name="项目号", kind=KIND_PATTERN, placeholder="AAA-####-###", examples=["AAA-0000-000"])) == MODE_PLACEHOLDER

    # Matching examples -> examples mode.
    guessed = guess_from_examples(["ABC-2026-001"])
    assert infer_input_mode(Rule(name="例", kind=KIND_PATTERN, examples=["ABC-2026-001"], pattern=wrap_pattern(guessed.inner_pattern))) == MODE_EXAMPLES
    assert infer_input_mode(Rule(name="例空", kind=KIND_PATTERN, examples=["ABC-2026-001"], pattern="")) == MODE_EXAMPLES

    # Custom pattern that doesn't match examples -> advanced mode.
    assert infer_input_mode(Rule(name="高", kind=KIND_PATTERN, examples=["ABC-12"], pattern=wrap_pattern(r"ABC-\d{2,5}"))) == MODE_ADVANCED
    assert infer_input_mode(Rule(name="高2", kind=KIND_PATTERN, pattern=wrap_pattern(r"ZX-\d+"))) == MODE_ADVANCED

    # Blank rule falls back to examples mode.
    assert infer_input_mode(Rule(name="空", kind=KIND_PATTERN)) == MODE_EXAMPLES


def test_preview_replacement():
    text = "编号 AAA-1 与 BBB-2 已归档。"
    hits = [TestHit(3, 8, "AAA-1"), TestHit(11, 16, "BBB-2")]
    assert preview_replacement(text, hits, "[ID]") == "编号 [ID] 与 [ID] 已归档。"
    # Unsorted / overlapping spans stay safe.
    messy = [TestHit(11, 16, "BBB-2"), TestHit(3, 6, "AAA"), TestHit(3, 8, "AAA-1"), TestHit(0, 0, "")]
    assert preview_replacement(text, messy, "[X]") == "编号 [X] 与 [X] 已归档。"
    assert preview_replacement(text, [], "[X]") == text
    assert preview_replacement("", hits, "[X]") == ""


def test_find_rule_test_hits_matches_production():
    body = "11010119900101123"
    valid_check = checksum_char(body)
    valid_id = body + valid_check
    bad_check = "0" if valid_check != "0" else "1"
    invalid_id = body + bad_check

    id18 = factory_default_rule(ID18_NAME)
    assert id18 is not None
    text = f"有效 {valid_id}，无效 {invalid_id}。"
    hits18 = find_rule_test_hits(id18, text)
    assert [h.text for h in hits18] == [valid_id]

    # Disabled rule still previews hits without mutating the rule object.
    id18.enabled = False
    assert [h.text for h in find_rule_test_hits(id18, text)] == [valid_id]
    assert id18.enabled is False

    # 15-digit ID ignores 15-digit substring inside a valid 18-digit ID.
    id15 = factory_default_rule(ID15_NAME)
    assert id15 is not None
    hits15 = find_rule_test_hits(id15, f"旧号 110101900101123 与新号 {valid_id}")
    assert [h.text for h in hits15] == ["110101900101123"]

    # 出生日期 uses lookbehind so the field label stays unredacted.
    birth = birth_date_rule()
    birth_text = "出生年月：1997.09.19，DOB: 2000-01-02"
    birth_hits = find_rule_test_hits(birth, birth_text)
    assert [h.text for h in birth_hits] == ["1997.09.19", "2000-01-02"]
    assert preview_replacement(birth_text, birth_hits, "[DOB]") == "出生年月：[DOB]，DOB: [DOB]"

    # Wordlist matches case-insensitively and handles CJK boundaries.
    wl = Rule(name="申办方", kind=KIND_WORDLIST, terms=["星辰药业", "Acme Pharma"], case_sensitive=False)
    wl_hits = find_rule_test_hits(wl, "由星辰药业有限公司及 acme pharma 申办。")
    assert [h.text for h in wl_hits] == ["星辰药业", "acme pharma"]

    # Detector has no text hits.
    assert find_rule_test_hits(Rule(name=QR_NAME, kind=KIND_DETECTOR), "anything") == []


def test_redos_timeout_in_preview_and_rule_test_hits():
    assert REGEX_PREVIEW_TIMEOUT == 0.05
    assert REGEX_SCAN_TIMEOUT == 0.5
    assert "正则" not in MSG_TIMEOUT
    assert "regex" not in MSG_TIMEOUT.lower()
    assert "pattern" not in MSG_TIMEOUT.lower()

    evil = r"(a|aa)+$"
    text = "a" * 35 + "!"

    start = time.monotonic()
    with pytest.raises(TimeoutError):
        find_test_hits(evil, text, case_sensitive=False, timeout=REGEX_PREVIEW_TIMEOUT)
    assert time.monotonic() - start < 0.2

    start = time.monotonic()
    ev = evaluate_rule_form(
        name="慢规则",
        examples_text="",
        placeholder="",
        test_text=text,
        existing_names=[],
        advanced=evil,
        input_mode=MODE_ADVANCED,
    )
    elapsed = time.monotonic() - start
    assert elapsed < 0.2
    assert ev.status == "invalid"
    assert ev.invalid is True
    assert ev.can_save is False
    assert ev.message == MSG_TIMEOUT

    slow_rule = Rule(name="慢规则", kind=KIND_PATTERN, pattern=evil)
    start = time.monotonic()
    assert find_rule_test_hits(slow_rule, text, timeout=REGEX_PREVIEW_TIMEOUT) == []
    assert time.monotonic() - start < 0.2


def test_find_rule_test_hits_caches_compiled_regex_and_timeout_safe():
    _compile_rule_regex.cache_clear()
    info0 = _compile_rule_regex.cache_info()
    assert info0.maxsize == 64

    rule = Rule(name="编号", kind=KIND_PATTERN, pattern=wrap_pattern(r"ZX-\d{3}"), case_sensitive=False)
    assert [h.text for h in find_rule_test_hits(rule, "ZX-001")] == ["ZX-001"]
    info1 = _compile_rule_regex.cache_info()
    assert info1.misses == 1
    assert info1.hits == 0

    assert [h.text for h in find_rule_test_hits(rule, "zx-002")] == ["zx-002"]
    info2 = _compile_rule_regex.cache_info()
    assert info2.misses == 1
    assert info2.hits == 1

    wl = Rule(name="词表", kind=KIND_WORDLIST, terms=["星辰药业", "Acme Pharma"], case_sensitive=False)
    assert [h.text for h in find_rule_test_hits(wl, "星辰药业")] == ["星辰药业"]
    assert [h.text for h in find_rule_test_hits(wl, "acme pharma")] == ["acme pharma"]
    info3 = _compile_rule_regex.cache_info()
    assert info3.misses == 2
    assert info3.hits == 2

    # Invalid regex returns [] and is not cached.
    bad = Rule(name="坏", kind=KIND_PATTERN, pattern=r"([unclosed")
    assert find_rule_test_hits(bad, "abc") == []
    info4 = _compile_rule_regex.cache_info()
    assert info4.currsize == info3.currsize

    # Slow pattern times out safely on repeated calls even when compiled regex is cached.
    slow = Rule(name="慢", kind=KIND_PATTERN, pattern=r"(a|aa)+$")
    payload = "a" * 35 + "!"
    for _ in range(2):
        start = time.monotonic()
        assert find_rule_test_hits(slow, payload, timeout=REGEX_PREVIEW_TIMEOUT) == []
        assert time.monotonic() - start < 0.2
