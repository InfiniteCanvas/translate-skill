# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.31", "pyyaml>=6.0", "ebooklib>=0.18", "pillow>=10.0", "openai>=1.60", "anthropic>=1.0"]
# ///
from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "novel-translator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib.pipeline import chunking, patching, util

PASSED = 0
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
        print(f"PASS  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))


SRC = [f"这是第{i}句话。" for i in range(1, 41)]
SRC_GAP = [("" if i == 20 else f"这是第{i}句话。") for i in range(1, 41)]
CUR = [f"Draft line {i}." for i in range(1, 41)]
BLOCK = {"base_url": "http://test.invalid/v1"}


def cfg(**extra) -> dict:
    base = {"providers": {"translator": dict(BLOCK)}}
    base.update(extra)
    return base


def issue(line, severity="major", category="distortion", reason=None) -> dict:
    return {"line": line, "severity": severity, "category": category,
            "reason": reason or f"line {line} is distorted"}


def fail(*lines, severity="major", reasons=None, extra_issues=()) -> dict:
    issues = [issue(n, severity) for n in lines] + list(extra_issues)
    if reasons is None:
        reasons = [f"Line {n}: the meaning is distorted" for n in lines]
    return {"verdict": "FAILURE", "reasons": reasons, "issues": issues}


def select(verdict, src=None, config=None, investigation=None, attempts=0):
    return patching._select_patch_targets(
        verdict, SRC if src is None else src, cfg() if config is None else config,
        investigation, attempts)


def case_1_eligible() -> None:
    check("1a select: one major issue with an anchored reason targets that line",
          select(fail(5)) == [5], f"{select(fail(5))}")
    got = select(fail(22, 5))
    check("1b select: several lines come back sorted", got == [5, 22], f"{got}")
    got = select(fail(5, severity="critical"))
    check("1c select: a critical issue is actionable", got == [5], f"{got}")
    v = fail(5, extra_issues=[issue(5, "minor", "register", "also stiff")])
    got = select(v)
    check("1d select: two issues on one line give one target", got == [5], f"{got}")
    v = fail(5, 22, reasons=["Lines 5 and 22: the same name is mistranslated"])
    got = select(v)
    check("1e select: one reason citing several lines anchors them all",
          got == [5, 22], f"{got}")
    v = fail(5, 6, reasons=["Lines 5-6: the exchange is inverted"])
    got = select(v)
    check("1f select: a cited range is anchored by issues on every line in it",
          got == [5, 6], f"{got}")
    v = fail(5, extra_issues=[issue(9, "minor")],
             reasons=["Line 5: distorted", "Line 9: a small stylistic nit"])
    got = select(v)
    check("1g select: a reason may cite a minor issue's line, which is not a target",
          got == [5], f"{got}")
    v = fail(5, reasons=["line 5: lower-case anchor"])
    check("1h select: the anchor is case-insensitive", select(v) == [5],
          f"{select(v)}")
    v = fail(5, reasons=["Line 5: distorted", "   "])
    check("1i select: a blank reason is ignored", select(v) == [5], f"{select(v)}")
    v = fail(5)
    v["issues"].insert(0, "not an issue object")
    check("1j select: a non-object issue item is ignored", select(v) == [5],
          f"{select(v)}")
    check("1k select: the budget is per attempt, so one patch spent leaves one",
          select(fail(5), attempts=1) == [5], f"{select(fail(5), attempts=1)}")
    six = list(range(1, 7))
    got = select(fail(*six))
    check("1l select: a share exactly at patch_max_fraction is allowed (6/40)",
          got == six, f"{got}")
    eight = list(range(1, 9))
    got = select(fail(*eight), config=cfg(patch_max_fraction=1.0))
    check("1m select: exactly patch_max_lines targets are allowed",
          got == eight, f"{got}")
    got = select(fail(21), src=SRC_GAP)
    check("1n select: an empty source line elsewhere does not block a target",
          got == [21], f"{got}")


def case_2_ineligible() -> None:
    cases = [
        ("2a line 0", fail(0, reasons=["Line 0: the register is wrong throughout"])),
        ("2b line 0 beside a real target",
         fail(5, extra_issues=[issue(0)],
              reasons=["Line 5: distorted", "Line 0: register throughout"])),
        ("2c a string line", {"verdict": "FAILURE", "reasons": ["Line 5: x"],
                              "issues": [issue("5")]}),
        ("2d a bool line", {"verdict": "FAILURE", "reasons": ["Line 1: x"],
                            "issues": [issue(True)]}),
        ("2e a float line", {"verdict": "FAILURE", "reasons": ["Line 5: x"],
                             "issues": [issue(5.0)]}),
        ("2f a None line", {"verdict": "FAILURE", "reasons": ["Line 5: x"],
                            "issues": [issue(None)]}),
        ("2g a line past the end", fail(41)),
        ("2h a negative line", {"verdict": "FAILURE", "reasons": ["Line 3: x"],
                                "issues": [issue(-1), issue(3)]}),
        ("2j minor issues only", fail(5, severity="minor")),
        ("2k an unknown severity only", fail(5, severity="blocker")),
        ("2l no issues key", {"verdict": "FAILURE", "reasons": ["Line 5: x"]}),
        ("2m issues not a list", {"verdict": "FAILURE", "reasons": ["Line 5: x"],
                                  "issues": {"line": 5}}),
        ("2n an empty issues list", {"verdict": "FAILURE", "reasons": ["Line 5: x"],
                                     "issues": []}),
        ("2o an unanchored reason",
         fail(5, reasons=["Line 5: distorted", "the tone drifts everywhere"])),
        ("2p a reason citing a line absent from the issues",
         fail(5, reasons=["Line 5: distorted", "Line 7: dropped clause"])),
        ("2q a reason citing line 0", fail(5, reasons=["Line 0: and Line 5: x"])),
        ("2r a range wider than the chapter", fail(5, reasons=["Lines 1-400: drift"])),
        ("2s a backwards range", fail(5, 6, reasons=["Lines 6-5: inverted"])),
        ("2t share above patch_max_fraction (7/40)", fail(*range(1, 8))),
        ("2u a verdict that is not an object", ["FAILURE"]),
    ]
    for name, verdict in cases:
        got = select(verdict)
        check(f"{name} -> None", got is None, f"got {got}")
    got = select(fail(20), src=SRC_GAP)
    check("2i an issue on an empty source line -> None", got is None, f"got {got}")
    got = select(fail(*range(1, 10)), config=cfg(patch_max_fraction=1.0))
    check("2v more than patch_max_lines targets -> None", got is None, f"got {got}")
    got = select(fail(*range(1, 4)), config=cfg(patch_max_lines=2,
                                                 patch_max_fraction=1.0))
    check("2w patch_max_lines lowered below the target count -> None",
          got is None, f"got {got}")


def case_3_switches_and_budget() -> None:
    for key in ("patch_max_fraction", "patch_max_lines", "patch_max_attempts"):
        got = select(fail(5), config=cfg(**{key: 0}))
        check(f"3 switch: {key}=0 disables patching", got is None, f"got {got}")
        got = select(fail(5), config=cfg(**{key: -1}))
        check(f"3 switch: {key}<0 disables patching", got is None, f"got {got}")
    got = select(fail(5), attempts=2)
    check("3a budget: patch_attempts == patch_max_attempts -> None",
          got is None, f"got {got}")
    got = select(fail(5), attempts=3)
    check("3b budget: patch_attempts past the budget -> None",
          got is None, f"got {got}")
    got = select(fail(5), config=cfg(patch_max_attempts=3), attempts=2)
    check("3c budget: a larger budget leaves room at the same count",
          got == [5], f"got {got}")
    got = select(fail(5), config=cfg(patch_context_window=0))
    check("3d window 0 does not disable patching", got == [5], f"got {got}")


def case_4_contamination() -> None:
    term = {"source": "灵石", "pinned": "spirit stone", "chapter": "CHAPTER_0001.md",
            "mistranslates": True, "reason": "over-bound"}
    shapes = [
        ("4a action keep", {**term, "action": "keep"}, cfg()),
        ("4b action retire", {**term, "action": "retire"}, cfg()),
        ("4c retire with autofix off", {**term, "action": "retire"},
         cfg(glossary_overbind_autofix=False)),
        ("4d already fixed earlier", {**term, "action": "retire"}, cfg()),
    ]
    for name, record, config in shapes:
        investigation = {"considered": True, "contaminated_terms": [record],
                         "errors": []}
        got = select(fail(5), config=config, investigation=investigation)
        check(f"{name}: a confirmed over-bound term blocks patching",
              got is None, f"got {got}")
    clean = {"considered": True, "contaminated_terms": [], "errors": []}
    got = select(fail(5), investigation=clean)
    check("4e an investigation that confirmed nothing does not block",
          got == [5], f"got {got}")


def case_5_pack_cap() -> None:
    big = list(SRC)
    big[4] = "字" * 4500
    big[21] = "字" * 4500
    small_cap = cfg(translate_max_output_tokens=8192)
    got = select(fail(5, 22), src=big, config=small_cap)
    check("5a pack cap: targets whose estimated output exceeds the cap -> None",
          got is None, f"got {got}")
    got = select(fail(5), src=big, config=small_cap)
    check("5b pack cap: one of them alone fits", got == [5], f"got {got}")
    got = select(fail(5, 22), src=big)
    check("5c pack cap: the same targets fit the default cap", got == [5, 22],
          f"got {got}")
    tight_block = cfg(translate_max_output_tokens=65536)
    tight_block["providers"]["translator"] = [dict(BLOCK),
                                              {**BLOCK, "max_tokens": 8192}]
    got = select(fail(5, 22), src=big, config=tight_block)
    check("5d pack cap: the tightest translator block sets the cap",
          got is None, f"got {got}")


def case_6_windows() -> None:
    win = patching._build_patch_windows
    check("6a windows: one target spans w either side",
          win(SRC, CUR, [10], 3) == [(7, 13)], f"{win(SRC, CUR, [10], 3)}")
    check("6b windows: clamped at the first line",
          win(SRC, CUR, [1], 3) == [(1, 4)], f"{win(SRC, CUR, [1], 3)}")
    check("6c windows: clamped at the last line",
          win(SRC, CUR, [40], 3) == [(37, 40)], f"{win(SRC, CUR, [40], 3)}")
    check("6d windows: both ends clamp independently",
          win(SRC, CUR, [2, 39], 3) == [(1, 5), (36, 40)],
          f"{win(SRC, CUR, [2, 39], 3)}")
    check("6e windows: overlapping spans merge",
          win(SRC, CUR, [10, 14], 3) == [(7, 17)], f"{win(SRC, CUR, [10, 14], 3)}")
    check("6f windows: touching spans merge (next start == prev end + 1)",
          win(SRC, CUR, [10, 17], 3) == [(7, 20)], f"{win(SRC, CUR, [10, 17], 3)}")
    check("6g windows: a one-line gap keeps spans apart",
          win(SRC, CUR, [10, 18], 3) == [(7, 13), (15, 21)],
          f"{win(SRC, CUR, [10, 18], 3)}")
    check("6h windows: window 0 is the targets alone",
          win(SRC, CUR, [5, 7], 0) == [(5, 5), (7, 7)],
          f"{win(SRC, CUR, [5, 7], 0)}")
    check("6i windows: window 0 still merges adjacent targets",
          win(SRC, CUR, [5, 6], 0) == [(5, 6)], f"{win(SRC, CUR, [5, 6], 0)}")
    check("6j windows: unsorted and duplicated targets give sorted spans",
          win(SRC, CUR, [22, 5, 5], 1) == [(4, 6), (21, 23)],
          f"{win(SRC, CUR, [22, 5, 5], 1)}")
    check("6k windows: three spans chain into one",
          win(SRC, CUR, [10, 13, 16], 1) == [(9, 17)],
          f"{win(SRC, CUR, [10, 13, 16], 1)}")
    for targets in ([5, 22], [1, 2, 3], [10, 30, 40], [7]):
        spans = win(SRC, CUR, targets, 3)
        size = sum(b - a + 1 for a, b in spans)
        check(f"6l windows: {targets} covers at most |targets|*(2w+1) lines",
              size <= len(set(targets)) * 7
              and all(any(a <= t <= b for a, b in spans) for t in targets),
              f"{spans}")


def case_7_renderer() -> None:
    targets = [5, 22]
    spans = patching._build_patch_windows(SRC, CUR, targets, 2)
    text = patching._render_patch_windows(SRC, CUR, targets, spans)
    shown = [i for a, b in spans for i in range(a, b + 1)]
    check("7a render: one [FIX] per target", text.count("[FIX]") == 2,
          f"{text.count('[FIX]')}")
    check("7b render: one [CTX] per context line",
          text.count("[CTX]") == len(shown) - 2, f"{text.count('[CTX]')}")
    check("7c render: one REJECTED label per target",
          text.count("REJECTED") == 2, f"{text.count('REJECTED')}")
    blocks = {}
    for chunk in text.split("\n["):
        head = chunk.lstrip("[")
        if head.startswith(("FIX] i=", "CTX] i=")):
            number = int(head.split("i=", 1)[1].split("\n", 1)[0])
            blocks[number] = head
    check("7d render: every window line appears exactly once",
          sorted(blocks) == shown, f"{sorted(blocks)} vs {shown}")
    for t in targets:
        block = blocks.get(t, "")
        check(f"7e render: line {t} is [FIX] with its source and REJECTED text",
              block.startswith("FIX]") and SRC[t - 1] in block
              and f"REJECTED: {CUR[t - 1]}" in block
              and "translation:" not in block, block)
    ctx = [i for i in shown if i not in targets]
    check("7f render: every other window line is read-only [CTX] context",
          all(blocks[i].startswith("CTX]") and "REJECTED" not in blocks[i]
              and SRC[i - 1] in blocks[i] and CUR[i - 1] in blocks[i]
              for i in ctx), "")
    outside = [i for i in range(1, 41) if i not in shown]
    check("7g render: lines outside every window are not shown",
          all(f"i={i}\n" not in text for i in outside), "")
    issues = [issue(22, "critical", "omission", "drops the clause"),
              issue(5, "major", "terminology", "wrong name"),
              issue(9, "minor", "register", "not a target")]
    rendered = patching._render_patch_issues(issues, targets)
    check("7h render: issues list per target in line order, minor-only lines "
          "that are not targets left out",
          rendered.split("\n") == [
              "- Line 5 (major/terminology): wrong name",
              "- Line 22 (critical/omission): drops the clause"], rendered)


def case_8_response_check() -> None:
    chk = patching._check_patch_response
    targets = [5, 22]

    def resp(rows) -> str:
        return json.dumps({"lines": [{"i": i, "t": t} for i, t in rows]},
                          ensure_ascii=False)

    patched, reason, _ = chk(resp([(5, "New five."), (22, "New twenty-two.")]),
                             SRC, CUR, targets)
    check("8a check: a valid reply splices only the targets",
          reason is None and patched is not None
          and patched[4] == "New five." and patched[21] == "New twenty-two."
          and all(patched[i] == CUR[i] for i in range(40) if i not in (4, 21)),
          f"{reason}")
    patched, reason, _ = chk(resp([(5, "New five."), (22, CUR[21])]),
                             SRC, CUR, targets)
    check("8b check: one changed target is enough", reason is None
          and patched[21] == CUR[21] and patched[4] == "New five.", f"{reason}")
    shapes = [
        ("8c not JSON", "Sorry, I cannot do that.", "malformed"),
        ("8d no lines array", json.dumps({"title": "x"}), "malformed"),
        ("8e a bool i", json.dumps({"lines": [{"i": True, "t": "x"},
                                              {"i": 22, "t": "y"}]}), "malformed"),
        ("8f a non-string t", json.dumps({"lines": [{"i": 5, "t": 1},
                                                    {"i": 22, "t": "y"}]}), "malformed"),
        ("8g a missing target", resp([(5, "New five.")]), "index_mismatch"),
        ("8h an extra context line", resp([(5, "a"), (22, "b"), (6, "c")]),
         "index_mismatch"),
        ("8i a duplicated target", resp([(5, "a"), (5, "b"), (22, "c")]),
         "index_mismatch"),
        ("8j an empty t", resp([(5, "  "), (22, "New.")]), "empty_line"),
        ("8k nothing changed", resp([(5, CUR[4]), (22, CUR[21])]), "unchanged"),
    ]
    for name, raw, want in shapes:
        patched, reason, _ = chk(raw, SRC, CUR, targets)
        check(f"{name} -> {want}", patched is None and reason == want,
              f"got {reason}")
    for name, raw in [("8m a line break in t", resp([(5, "New\nfive."), (22, "b")])),
                      ("8n a carriage return in t", resp([(5, "a"), (22, "New\rtwo.")]))]:
        patched, reason, detail = chk(raw, SRC, CUR, targets)
        check(f"{name} -> malformed", patched is None and reason == "malformed"
              and "line break" in detail, f"got {reason} {detail}")
    check("8l the reasons are the fixed escalation set",
          set(patching.PATCH_ESCALATION_REASONS) == {
              "malformed", "index_mismatch", "empty_line", "unchanged",
              "error", "faith_error", "untargetable", "whipsaw", "disabled",
              "exhausted", "validate"},
          f"{patching.PATCH_ESCALATION_REASONS}")


def case_9_sizing_and_jobs() -> None:
    default = chunking._patch_max_tokens(cfg())
    check("9a sizing: PATCH sends TRANSLATE's wire cap, translate_max_output_tokens",
          default == util._cfg_value(cfg(), "translate_max_output_tokens"),
          f"{default}")
    tuned = chunking._patch_max_tokens(cfg(translate_max_output_tokens=20000))
    check("9b sizing: the wire cap follows the configured value", tuned == 20000,
          f"{tuned}")
    tight = cfg()
    tight["providers"]["translator"] = [{**BLOCK, "max_tokens": 8192}]
    check("9c sizing: a tight block does not shrink the wire cap PATCH sends",
          chunking._patch_max_tokens(tight) == default, "")
    valid = {"targets": [5], "issues": [], "feedback_mark": 0}
    check("9d job: a complete job is valid", patching._valid_patch_job(valid))
    for name, job in [("None", None), ("no targets", {**valid, "targets": []}),
                      ("bool target", {**valid, "targets": [True]}),
                      ("line 0", {**valid, "targets": [0]}),
                      ("issues missing", {"targets": [5], "feedback_mark": 0}),
                      ("negative mark", {**valid, "feedback_mark": -1}),
                      ("bool mark", {**valid, "feedback_mark": False})]:
        check(f"9e job: {name} is not a runnable job",
              not patching._valid_patch_job(job), f"{job}")
    check("9f cite: single, list, range and 'and'",
          chunking._cited_lines("Line 3: x; Lines 5, 7 and 9; lines 11-13", 40)
          == [3, 5, 7, 9, 11, 12, 13],
          f"{chunking._cited_lines('Line 3: x; Lines 5, 7 and 9; lines 11-13', 40)}")
    check("9g cite: no citation is an empty list",
          chunking._cited_lines("the tone drifts", 40) == [], "")


def case_10_hardening() -> None:
    v = fail(5, 22)
    v["issues"][1]["category"] = "alignment"
    check("10a alignment: an actionable alignment issue -> None", select(v) is None,
          f"{select(v)}")
    v = fail(5, extra_issues=[issue(6, "minor", "alignment", "slightly off")],
             reasons=["Line 5: distorted", "Line 6: a small shift"])
    check("10b alignment: a minor alignment issue beside a target does not block",
          select(v) == [5], f"{select(v)}")
    v = fail(5)
    v["issues"][0].update(severity=" Major ", category="DISTORTION ")
    check("10c labels: severity and category compare stripped and lower-cased",
          select(v) == [5], f"{select(v)}")
    v = fail(5)
    v["issues"][0]["category"] = " Alignment"
    check("10d labels: a normalised alignment category is still alignment",
          select(v) is None, f"{select(v)}")
    for name, extra in [("an unknown severity", issue(9, "blocker")),
                        ("an unknown category", issue(9, "minor", "style")),
                        ("a missing severity", {"line": 9, "category": "register",
                                                "reason": "x"}),
                        ("a missing category", {"line": 9, "severity": "minor",
                                                "reason": "x"})]:
        v = fail(5, extra_issues=[extra],
                 reasons=["Line 5: distorted", "Line 9: something"])
        check(f"10e labels: {name} on any issue -> None", select(v) is None,
              f"{select(v)}")
    for name, reasons in [("a string", "Line 5: distorted"), ("None", None),
                          ("an object", {"Line 5": "distorted"})]:
        v = fail(5)
        v["reasons"] = reasons
        check(f"10f reasons: {name} instead of a list -> None", select(v) is None,
              f"{select(v)}")
    v = fail(5)
    del v["reasons"]
    check("10g reasons: an absent reasons key leaves the issues to decide",
          select(v) == [5], f"{select(v)}")
    errored = {"considered": True, "contaminated_terms": [], "errors": ["batch 1 failed"]}
    check("10h investigation: errors on a considered chapter -> None",
          select(fail(5), investigation=errored) is None, "")
    declined = {"considered": False, "contaminated_terms": [], "errors": ["x"]}
    check("10i investigation: errors with nothing considered do not block",
          select(fail(5), investigation=declined) == [5], "")
    cite = chunking._cited_lines
    for text in ("Lines 10 to 12: split", "Lines 10 through 12: split",
                 "Lines 10 thru 12: split", "LINES 10 TO 12: split"):
        check(f"10j cite: {text!r} is the range 10-12", cite(text, 40) == [10, 11, 12],
              f"{cite(text, 40)}")
    check("10k cite: a range spanning exactly n lines is allowed",
          cite("Lines 1-40: drift", 40) == list(range(1, 41)), "")
    check("10l cite: a range one wider than n lines (hi - lo == n) -> None",
          cite("Lines 1-41: drift", 40) is None, f"{cite('Lines 1-41: drift', 40)}")
    check("10m cite: a digit run longer than six digits reads as its first six",
          cite("Line 1234567: x", 40) == [123456], f"{cite('Line 1234567: x', 40)}")
    huge = "Line 5: distorted; see also line " + "9" * 5000
    check("10n cite: a 5000-digit number neither raises nor anchors",
          cite(huge, 40) == [5, 999999], "")
    v = fail(5, reasons=[huge])
    check("10o select: a reason citing a 5000-digit line -> None", select(v) is None,
          f"{select(v)}")
    v = fail(19, 21, reasons=["Lines 19 to 21: the speaker is swapped"])
    check("10p select: a cited range crossing an empty source line still targets",
          select(v, src=SRC_GAP) == [19, 21], f"{select(v, src=SRC_GAP)}")
    v = fail(5, reasons=["Line 5: distorted", "Line 20: a stray remark"])
    check("10q select: a reason citing only an empty source line -> None",
          select(v, src=SRC_GAP) is None, f"{select(v, src=SRC_GAP)}")
    v = fail(19, reasons=["Lines 19 to 21: the speaker is swapped"])
    check("10r select: a range whose non-empty lines lack an issue -> None",
          select(v, src=SRC_GAP) is None, f"{select(v, src=SRC_GAP)}")
    v = fail(5, reasons=["Line 20: register is wrong throughout the chapter; see Line 5"])
    check("10s select: a reason led by an empty line outside any cited range -> None",
          select(v, src=SRC_GAP) is None, f"{select(v, src=SRC_GAP)}")
    v = fail(5, extra_issues=[issue(99, "minor", "register", "stiff")],
             reasons=["Line 5: distorted", "Line 99: a stray remark"])
    check("10t select: a reason citing a line past the chapter -> None, even with a "
          "minor issue claiming it",
          select(v) is None, f"{select(v)}")
    v = fail(5, extra_issues=[issue(20, "minor", "register", "stiff")],
             reasons=["Line 5: distorted", "Line 20: a stray remark"])
    check("10u select: an empty line cited alone, even with a minor issue on it -> None",
          select(v, src=SRC_GAP) is None, f"{select(v, src=SRC_GAP)}")


def case_11_blank_aware_windows() -> None:
    win = patching._build_patch_windows
    check("11a windows: an empty line inside the window does not count toward w",
          win(SRC_GAP, CUR, [21], 3) == [(17, 24)], f"{win(SRC_GAP, CUR, [21], 3)}")
    check("11b windows: the same on the right of a target",
          win(SRC_GAP, CUR, [19], 3) == [(16, 23)], f"{win(SRC_GAP, CUR, [19], 3)}")
    sparse = [("" if i % 2 else f"第{i}句。") for i in range(1, 41)]
    spans = win(sparse, CUR, [20], 2)
    check("11c windows: alternating blanks give two non-empty lines each side",
          spans == [(16, 24)], f"{spans}")
    check("11d windows: the span still clamps at the chapter edges",
          win(sparse, CUR, [2], 3) == [(1, 8)] and win(sparse, CUR, [40], 3)
          == [(34, 40)], f"{win(sparse, CUR, [2], 3)} {win(sparse, CUR, [40], 3)}")
    check("11e windows: window 0 is still the target alone, blanks or not",
          win(SRC_GAP, CUR, [21], 0) == [(21, 21)], "")
    for src, targets in ((SRC_GAP, [19, 21]), (sparse, [4, 20, 36]),
                         (sparse, [2, 40]), (SRC_GAP, [5, 22])):
        spans = win(src, CUR, targets, 3)
        non_empty = sum(1 for a, b in spans for i in range(a, b + 1)
                        if src[i - 1].strip())
        check(f"11f windows: {targets} carries at most |targets|*(2w+1) "
              "non-empty lines",
              non_empty <= len(set(targets)) * 7
              and all(any(a <= t <= b for a, b in spans) for t in targets),
              f"{spans} {non_empty}")
    spans = win(SRC_GAP, CUR, [21], 3)
    text = patching._render_patch_windows(SRC_GAP, CUR, [21], spans)
    check("11g render: an empty line inside a span keeps its own i",
          "i=20\n" in text, text[:200])
    flood = ["第1句。"] + [""] * 5000 + ["末句。"]
    spans = win(flood, [""] * len(flood), [1], 3)
    check("11h windows: a run of empty lines stops at 3*w lines per side",
          spans == [(1, 10)], f"{spans}")
    spans = win(flood, [""] * len(flood), [5002], 3)
    check("11i windows: the same on the left side",
          spans == [(4993, 5002)], f"{spans}")
    for src, targets in ((SRC_GAP, [19, 21]), (sparse, [4, 20, 36]),
                         (flood, [1, 5002]), (SRC_GAP, [5, 22])):
        spans = win(src, CUR + [""] * len(src), targets, 3)
        total = sum(b - a + 1 for a, b in spans)
        check(f"11j windows: {targets} spans at most |targets|*(6w+1) lines in all",
              total <= len(set(targets)) * 19, f"{spans} {total}")


def main() -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for case in (case_1_eligible, case_2_ineligible, case_3_switches_and_budget,
                 case_4_contamination, case_5_pack_cap, case_6_windows,
                 case_7_renderer, case_8_response_check, case_9_sizing_and_jobs,
                 case_10_hardening, case_11_blank_aware_windows):
        case()
    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        print("failed checks:")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
