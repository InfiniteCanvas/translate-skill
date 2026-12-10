"""Targeted line-range patching, end to end through run_chapter.

    uv run tests/test_patch_flow.py

Drives chapter.run_chapter with an injected fake for chat._chat (and, for
the fan-out case, for lib.llm.core.chat underneath the real llm.consensus.chat) and
enforces the pinned goal of the PATCH stage: a FAITH rejection confined to a
few anchored lines re-translates only those lines and re-verifies the whole
patched chapter through VALIDATE -> BALANCE -> FAITH; a rejection the selector
cannot target, or a selector that raises, routes exactly as it does with
patching disabled; every escalation (malformed, index_mismatch, empty_line,
unchanged, error, faith_error, untargetable, disabled, exhausted, validate)
falls back to the full-chapter retry, and the defensive whipsaw escalation
stops the chapter for review, each with exactly one
patch_escalated event, the last rejected draft, and the reviewer's reasons --
the original ones when the patched draft never got a verdict, the latest
verdict's otherwise; the PATCH and FAITH call counts per chapter are bounded;
a crash during the PATCH call or after the splice save resumes where it
stopped, with the draft files already patched; a resumed state is sanitised
(patch budget, pending job, feedback mark); a fanned-out translator
arbitrates the patch with consensus_patch.md; a patch cannot manufacture the
term-whipsaw stop; the speech gate re-checks a patched draft; FAITH sees
1-based numbered lines, and a project's own faithfulness.md without the
'"issues": [' output example gets the pre-patching schema and plain arrays
and is never patched; and the
dashboard counts applied, resolved and escalated patches.

Every fixture lives in a TemporaryDirectory. Self-contained PASS/FAIL script.
"""

# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.31", "pyyaml>=6.0", "ebooklib>=0.18", "pillow>=10.0", "openai>=1.60", "anthropic>=1.0"]
# ///
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "novel-translator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import config, errors
from lib.pipeline import chapter, chat, patching, schemas, state, util
from lib.review import findings
from lib.llm import consensus as llm_consensus, core as llm_core
from lib.logs import dashboard, logger

PASSED = 0
FAILED: list[str] = []

CHAPTER = "CHAPTER_0001.md"
N = 40
SPEECH = {1: "“你听我说。", 2: "这件事不能急。", 3: "你明白吗？”"}
TERM_LINES = {10: "他捡起一块灵石。", 11: "灵石发光了。"}
EMPTY = 20
TEMPLATES = SCRIPTS.parent / "assets" / "templates"
PASS = {"verdict": "SUCCESS", "reasons": [], "issues": []}
GLOSSARY = [{"source": "灵石", "variants": [], "translation": "spirit stone",
             "alt_translations": [], "category": "item",
             "definition": "A spirit stone."}]


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
        print(f"PASS  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))


def source_lines(overrides: dict[int, str] | None = None) -> list[str]:
    out = []
    for i in range(1, N + 1):
        if i in SPEECH:
            out.append(SPEECH[i])
        elif i in TERM_LINES:
            out.append(TERM_LINES[i])
        elif i == EMPTY:
            out.append("")
        else:
            out.append(f"这是第{i}句话。")
    for i, text in (overrides or {}).items():
        out[i - 1] = text
    return out


def quoted(i: int, text: str) -> str:
    if i == 1:
        return '"' + text
    if i == 3:
        return text + '"'
    return text


def draft_line(n: int, i: int, src: str) -> str:
    if not src.strip():
        return ""
    return quoted(i, f"Draft{n} line {i}.")


def draft(n: int, src: list[str] | None = None) -> list[str]:
    src = src or source_lines()
    return [draft_line(n, i, s) for i, s in enumerate(src, start=1)]


def issue(line, severity="major", category="distortion", reason=None) -> dict:
    return {"line": line, "severity": severity, "category": category,
            "reason": reason or f"line {line} distorts the source"}


def fail(*lines, n=1, severity="major", reasons=None, issues=None) -> dict:
    if issues is None:
        issues = [issue(x, severity) for x in lines]
    if reasons is None:
        reasons = [f"Line {x}: review {n} found a distortion" for x in lines]
    return {"verdict": "FAILURE", "reasons": reasons, "issues": issues}


def default_patch(n: int, targets: list[int], rejected: dict[int, str]):
    return {"lines": [{"i": t, "t": quoted(t, f"Patched{n} line {t}.")}
                      for t in targets]}


def sniff(job: str, prompt: str) -> str:
    if job == "characters":
        return "characters"
    if "[FIX] i=" in prompt and "### Reviewer Issues" in prompt:
        return "patch"
    if job == "reviewer" and '"verdict"' in prompt:
        return "faith"
    if '"recap"' in prompt:
        return "recap"
    if "Flagged Terms" in prompt:
        return "cleanup"
    if '"terms"' in prompt:
        return "terms"
    if '"notes"' in prompt or '"note"' in prompt:
        return "notes"
    if "### Source Data" in prompt:
        return "translate"
    return "unroutable"


def fix_targets(prompt: str) -> list[int]:
    return [int(x) for x in re.findall(r"\[FIX\] i=(\d+)", prompt)]


def fix_rejected(prompt: str) -> dict[int, str]:
    return {int(i): t for i, t in re.findall(
        r"\[FIX\] i=(\d+)\n  source: [^\n]*\n  REJECTED: ([^\n]*)", prompt)}


def canned(kind: str, prompt: str) -> str:
    if kind == "characters":
        return json.dumps({"updates": []})
    if kind == "recap":
        return json.dumps({"recap": "Mock recap of the story so far."})
    if kind == "cleanup":
        found = [s.split()[0] for s in
                 prompt.rsplit("[Flagged Terms]", 1)[1]
                 .rsplit("[Sample Source Lines]", 1)[0].split("\n")
                 if s.strip().startswith("- ")]
        return json.dumps({"decisions": [{"source": t, "keep": True,
                                          "reason": "named entity"}
                                         for t in found]}, ensure_ascii=False)
    if kind == "terms":
        return json.dumps({"terms": []})
    if kind == "notes":
        return json.dumps({"notes": []})
    return "{}"


class Fake:
    def __init__(self, faith=None, patch=None, crash=(), line_text=None):
        self.calls: list[dict] = []
        self.faith = faith or (lambda n, prompt: PASS)
        self.patch = patch or default_patch
        self.crash = set(crash)
        self.line_text = line_text or draft_line

    def count(self, kind: str) -> int:
        return sum(1 for c in self.calls if c["kind"] == kind)

    def of(self, kind: str) -> list[dict]:
        return [c for c in self.calls if c["kind"] == kind]

    def __call__(self, project_dir, cfg, job, prompt, json_schema=None,
                 max_tokens=None, chapter=None, arbitration=None):
        kind = sniff(job, prompt)
        self.calls.append({"job": job, "kind": kind, "prompt": prompt,
                           "json_schema": json_schema, "max_tokens": max_tokens,
                           "arbitration": arbitration})
        n = self.count(kind)
        if (kind, n) in self.crash:
            raise errors.PipelineError(f"simulated crash in {kind} call {n}")
        if kind == "patch":
            out = self.patch(n, fix_targets(prompt), fix_rejected(prompt))
            return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        if kind == "faith":
            out = self.faith(n, prompt)
            return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        if kind == "translate":
            arr = json.loads(prompt.rsplit("### Source Data", 1)[1].strip())
            return json.dumps(
                {"title": "Mock Title",
                 "lines": [{"i": x["i"], "t": self.line_text(n, x["i"], x["t"])}
                           for x in arr]}, ensure_ascii=False)
        return canned(kind, prompt)


def make_project(root: Path, extra: dict | None = None,
                 src: list[str] | None = None, terms=None,
                 providers: dict | None = None) -> Path:
    proj = root / "proj"
    proj.mkdir()
    for name in ("source", "translated", "draft", "notes"):
        (proj / name).mkdir()
    (proj / "source" / CHAPTER).write_text(
        "\n".join(src or source_lines()), encoding="utf-8", newline="\n")
    (proj / "chapters.json").write_text(
        json.dumps([{"file": CHAPTER, "number": 1, "suffix": "", "order": 0,
                     "status": "pending"}], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    block = {"base_url": "http://test.invalid/v1", "model": "m",
             "api_key_env": "K", "timeout_s": 5, "max_retries": 1}
    cfg = {"providers": providers or {
               job: [dict(block)] for job in ("translator", "reviewer", "glossary",
                                              "annotator", "recap", "consensus")},
           "source_lang": "zh", "target_lang": "en", "auto_build_epub": False}
    cfg.update(extra or {})
    (proj / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (proj / "glossary.json").write_text(
        json.dumps({"terms": list(terms or [])}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return proj


class Result:
    def __init__(self, outcome, out, exc, saves):
        self.outcome, self.out, self.exc, self.saves = outcome, out, exc, saves


def run(proj: Path, fake, verify=None, crash_after=None,
        stub_consensus: bool = True) -> Result:
    logger._run_path = None
    saves: list[dict] = []
    fired = {"done": False}
    verify_calls = {"n": 0}
    real_chat, real_save, real_consensus = (chat._chat, state.save_state,
                                            llm_consensus.chat)

    def tracing(draft_dir, file, state):
        real_save(draft_dir, file, state)
        snap = json.loads(json.dumps(state, ensure_ascii=False))
        snap.pop("updated_at", None)
        saves.append(snap)
        if crash_after is not None and not fired["done"] and crash_after(snap):
            fired["done"] = True
            raise errors.PipelineError("simulated crash after a state save")

    def verify_stub(project_dir, cfg, job, prompt, json_schema=None,
                    max_tokens=None, chapter=None, arbitration=None):
        if job != "verify":
            raise AssertionError(f"unexpected consensus job {job}")
        verify_calls["n"] += 1
        rows = verify(verify_calls["n"]) if callable(verify) else verify
        return json.dumps({"verdicts": list(rows or [])}, ensure_ascii=False)

    if fake is not None:
        chat._chat = fake
    state.save_state = tracing
    if stub_consensus:
        llm_consensus.chat = verify_stub
    buf = io.StringIO()
    outcome = exc = None
    try:
        with contextlib.redirect_stdout(buf):
            outcome = chapter.run_chapter(proj, CHAPTER, config.load_config(proj))
    except Exception as caught:
        exc = caught
    finally:
        chat._chat = real_chat
        state.save_state = real_save
        llm_consensus.chat = real_consensus
    return Result(outcome, buf.getvalue(), exc, saves)


def timeline(proj: Path) -> list[dict]:
    out: list[dict] = []
    for path in sorted((proj / "logs").glob("run-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def named(events: list[dict], *names: str) -> list[dict]:
    return [e for e in events if e.get("event") in names]


def begins(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("event") == "stage" and e.get("phase") == "begin"]


def gate_trace(events: list[dict]) -> list[dict]:
    return [{k: v for k, v in e.items() if k not in ("ts", "run_id", "elapsed_s")}
            for e in named(events, "stage", "gate", "attempt_failed")]


def save_trace(saves: list[dict]) -> list[tuple]:
    return [(s.get("stage"), s.get("attempt"), s.get("feedback"), s.get("rejected"),
             s.get("lines"), s.get("patch_attempts"), s.get("patch"))
            for s in saves]


def faith_arrays(prompt: str) -> tuple[list, list]:
    dec = json.JSONDecoder()
    at = prompt.index("[{", prompt.index("[Source Text]"))
    src, end = dec.raw_decode(prompt, at)
    at = prompt.index("[{", prompt.index("[Translation]", end))
    tr, _ = dec.raw_decode(prompt, at)
    return src, tr


def tail_save(saves: list[dict], attempt: int) -> dict:
    return next((s for s in saves if s.get("attempt") == attempt
                 and s.get("stage") == "TRANSLATE"), {})


def state_file(proj: Path) -> dict:
    path = proj / "draft" / "CHAPTER_0001.state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def translated_body(proj: Path) -> str:
    path = proj / "translated" / CHAPTER
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def frag(i: int, text: str) -> str:
    return json.dumps({"i": i, "t": text}, ensure_ascii=False)


def case_1_patch_success() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        fake = Fake(faith=lambda n, p: fail(5, 22, n=n) if n == 1 else PASS)
        res = run(proj, fake)
        events = timeline(proj)
        check("1a success: the chapter reaches translated",
              res.exc is None and res.outcome == "translated", f"{res.outcome} {res.exc!r}")
        kinds = [c["kind"] for c in fake.calls]
        check("1b success: no second TRANSLATE call, one PATCH between two FAITH",
              kinds == ["translate", "faith", "patch", "faith", "terms", "characters",
                        "notes", "recap"], f"{kinds}")
        stages = [e["stage"] for e in begins(events)]
        check("1c success: the stage-begin sequence runs PATCH then re-verifies",
              stages == ["TRANSLATE", "VALIDATE", "BALANCE", "FAITH", "PATCH",
                         "VALIDATE", "BALANCE", "FAITH", "GLOSSARY_EXPAND",
                         "CHARACTER_UPDATE", "TN_GENERATE", "TN_DEDUP", "ASSEMBLE"], f"{stages}")
        idx = next((k for k, e in enumerate(events)
                    if e.get("event") == "patch_applied"), None)
        after = [e["stage"] for e in begins(events[idx:])] if idx is not None else []
        check("1d success: the stage-begin events after patch_applied are exactly "
              "VALIDATE, BALANCE, FAITH before the accepted chapter moves on",
              after[:3] == ["VALIDATE", "BALANCE", "FAITH"]
              and "TRANSLATE" not in after and "PATCH" not in after, f"{after}")
        rounds = [(e["stage"], e.get("attempt"), e.get("round")) for e in begins(events)]
        check("1e success: every pass is attempt 1; the re-verification is round 1",
              rounds[:5] == [(s, 1, 0) for s in ("TRANSLATE", "VALIDATE", "BALANCE",
                                                 "FAITH", "PATCH")]
              and rounds[5:8] == [(s, 1, 1) for s in ("VALIDATE", "BALANCE", "FAITH")],
              f"{rounds}")
        applied = named(events, "patch_applied")
        check("1f success: one patch_applied with its fields",
              len(applied) == 1 and applied[0].get("chapter") == CHAPTER
              and applied[0].get("attempt") == 1 and applied[0].get("patch") == 1
              and applied[0].get("target_lines") == [5, 22]
              and applied[0].get("fraction") == round(2 / 39, 4), f"{applied}")
        check("1g success: no patch_escalated event",
              not named(events, "patch_escalated"), "")
        faiths = fake.of("faith")
        src1, tr1 = faith_arrays(faiths[0]["prompt"])
        src2, tr2 = faith_arrays(faiths[1]["prompt"])
        expect = draft(1)
        expect[4] = "Patched1 line 5."
        expect[21] = "Patched1 line 22."
        check("1h success: the second FAITH prompt carries all 40 lines",
              len(tr2) == N and [x["i"] for x in tr2] == list(range(1, N + 1)), f"{len(tr2)}")
        check("1i success: the 2 patched lines changed, the other 38 byte-identical",
              [x["t"] for x in tr2] == expect
              and [x["t"] for x in tr1] == draft(1)
              and sum(1 for a, b in zip(tr1, tr2) if a != b) == 2, f"{tr2[:6]}")
        check("1j success: both FAITH prompts number the source from 1",
              src1 == src2 == [{"i": i, "t": t}
                               for i, t in enumerate(source_lines(), start=1)], "")
        check("1k success: the FAITH prompt holds line 37 as \"i\": 37",
              frag(37, "这是第37句话。") in faiths[0]["prompt"]
              and frag(37, "Draft1 line 37.") in faiths[0]["prompt"], "")
        patch = fake.of("patch")[0]
        check("1l success: PATCH is a translator call with PATCH_SCHEMA and the "
              "patch arbitration",
              patch["job"] == "translator"
              and patch["json_schema"] is schemas.PATCH_SCHEMA
              and patch["arbitration"] == "patch", f"{patch['job']} {patch['arbitration']}")
        wire = util._cfg_value(config.load_config(proj), "translate_max_output_tokens")
        check("1m success: PATCH max_tokens is the cap TRANSLATE sent for this "
              "single-part chapter",
              patch["max_tokens"] == fake.of("translate")[0]["max_tokens"] == wire,
              f"{patch['max_tokens']} vs {fake.of('translate')[0]['max_tokens']} {wire}")
        check("1n success: the patch prompt marks exactly the targets [FIX]",
              fix_targets(patch["prompt"]) == [5, 22]
              and fix_rejected(patch["prompt"]) == {5: "Draft1 line 5.",
                                                    22: "Draft1 line 22."}, "")
        shown = [int(i) for i in re.findall(r"\[(?:FIX|CTX)\] i=(\d+)", patch["prompt"])]
        pairs = sum(1 for i in shown if source_lines()[i - 1].strip())
        translate_prompt = fake.of("translate")[0]["prompt"]
        check("1o success: at most |targets|*(2w+1) non-empty line pairs and "
              "|targets|*(6w+1) lines in all, shorter than TRANSLATE",
              pairs <= 2 * 7 and len(shown) <= 2 * 19
              and len(patch["prompt"]) < len(translate_prompt),
              f"pairs={pairs} shown={len(shown)} {len(patch['prompt'])} vs "
              f"{len(translate_prompt)}")
        check("1o2 success: the window reaches past the empty line 20 to 3 non-empty "
              "lines and still shows it",
              shown == [2, 3, 4, 5, 6, 7, 8, 18, 19, 20, 21, 22, 23, 24, 25], f"{shown}")
        check("1p success: the issues block names each target's issue",
              "- Line 5 (major/distortion): line 5 distorts the source" in patch["prompt"]
              and "- Line 22 (major/distortion): line 22 distorts the source"
              in patch["prompt"], "")
        check("1q success: the console names the patch and its lines",
              "[CHAPTER_0001] [init] PATCH (attempt 1): patch 1/2, lines 5, 22" in res.out
              and "[CHAPTER_0001] [ok] patch 1/2 applied to 2 line(s) - re-verifying"
              in res.out, res.out[-600:])
        splice = next((s for s in res.saves if s.get("stage") == "VALIDATE"
                       and s.get("patch_attempts") == 1), {})
        reviewed = ["Line 5: review 1 found a distortion",
                    "Line 22: review 1 found a distortion"]
        check("1r success: the splice save holds the patched draft and no pending "
              "job; the reasons stay, marked, until the re-review gives a verdict",
              splice.get("lines") == expect and splice.get("feedback") == reviewed
              and splice.get("patch_feedback_mark") == 0
              and "patch" not in splice and splice.get("attempt") == 0, f"{splice}")
        accepted = next((s for s in res.saves if s.get("stage") == "GLOSSARY_EXPAND"), {})
        check("1r2 success: the passing re-review drops the addressed reasons and "
              "the mark",
              accepted.get("feedback") == [] and "patch_feedback_mark" not in accepted,
              f"{accepted.get('feedback')}")
        body = translated_body(proj)
        check("1s success: the delivered chapter carries the patched lines",
              "Patched1 line 5." in body and "Patched1 line 22." in body
              and "Draft1 line 5." not in body, body[:200])
        ends = named(events, "chapter_end")
        check("1t success: chapter_end counts one full attempt and lists PATCH",
              ends and ends[0].get("attempts") == 1
              and "PATCH" in (ends[0].get("stages_run") or []), f"{ends}")
        resolved = [{k: e.get(k) for k in ("chapter", "attempt", "patches")}
                    for e in named(events, "patch_resolved")]
        check("1u success: one patch_resolved for the attempt the patch rescued",
              resolved == [{"chapter": CHAPTER, "attempt": 1, "patches": 1}],
              f"{resolved}")
        data = dashboard.collect.collect(proj)
        check("1v success: the dashboard counts the patch applied and resolved",
              data["patches"] == {"applied": 1, "resolved": 1, "escalated": 0}
              and "Targeted patches: 1 applied, 1 resolved, 0 escalated (hit-rate 100%)"
              in dashboard.render.render(data), f"{data['patches']}")


INELIGIBLE = [
    ("line 0", lambda: fail(issues=[issue(0)],
                            reasons=["Line 0: the register is wrong throughout"]), {}, {}),
    ("a string line", lambda: fail(issues=[issue("5")], reasons=["Line 5: x"]), {}, {}),
    ("a bool line", lambda: fail(issues=[issue(True)], reasons=["Line 1: x"]), {}, {}),
    ("a line past the end", lambda: fail(41), {}, {}),
    ("an empty source line", lambda: fail(EMPTY), {}, {}),
    ("minor issues only", lambda: fail(5, severity="minor"), {}, {}),
    ("no issues key", lambda: {"verdict": "FAILURE", "reasons": ["Line 5: x"]}, {}, {}),
    ("an unanchored reason",
     lambda: fail(5, reasons=["Line 5: x", "the tone drifts throughout"]), {}, {}),
    ("a reason citing a line absent from issues",
     lambda: fail(5, reasons=["Line 5: x", "Line 7: a clause was dropped"]), {}, {}),
    ("share above patch_max_fraction", lambda: fail(4, 5, 6, 7, 8, 9, 12), {}, {}),
    ("more than patch_max_lines",
     lambda: fail(4, 5, 6, 7, 8, 9, 12, 13, 14), {"patch_max_fraction": 0.5}, {}),
    ("patch_max_fraction 0", lambda: fail(5), {"patch_max_fraction": 0}, {}),
    ("patch_max_lines 0", lambda: fail(5), {"patch_max_lines": 0}, {}),
    ("a FAITH failure by exception", lambda: "the reviewer wrote prose, not JSON", {}, {}),
    ("contaminated term, action keep", lambda: fail(10), {},
     {"terms": GLOSSARY, "verify": [{"source": "灵石", "chapter": CHAPTER,
                                     "mistranslates": True, "action": "keep",
                                     "reason": "narrower than the entry"}]}),
    ("contaminated term, retire with autofix off", lambda: fail(10),
     {"glossary_overbind_autofix": False},
     {"terms": GLOSSARY, "verify": [{"source": "灵石", "chapter": CHAPTER,
                                     "mistranslates": True, "action": "retire",
                                     "reason": "over-bound"}]}),
    ("targets over the translator pack cap", lambda: fail(5, 22),
     {"translate_max_output_tokens": 8192},
     {"src": {5: "字" * 4500, 22: "字" * 4500}}),
]


def scripted_pair(name, verdict, extra, fixture):
    outcome = []
    for disabled in (False, True):
        with tempfile.TemporaryDirectory() as td:
            cfg = dict(extra)
            if disabled:
                cfg["patch_max_attempts"] = 0
            src = source_lines(fixture.get("src"))
            proj = make_project(Path(td), cfg, src=src, terms=fixture.get("terms"))
            fake = Fake(faith=lambda n, p: verdict() if n == 1 else PASS)
            res = run(proj, fake, verify=fixture.get("verify"))
            outcome.append((res, fake, timeline(proj)))
    return outcome


def case_2_no_target_routes_as_before() -> None:
    for name, verdict, extra, fixture in INELIGIBLE:
        (on, on_fake, on_ev), (off, off_fake, off_ev) = scripted_pair(
            name, verdict, extra, fixture)
        check(f"2 {name}: both runs end the same way",
              on.exc is None and off.exc is None and on.outcome == off.outcome
              == "translated", f"{on.outcome} {off.outcome} {on.exc!r} {off.exc!r}")
        check(f"2 {name}: identical stage/gate/attempt_failed sequence",
              gate_trace(on_ev) == gate_trace(off_ev),
              f"{[(e.get('event'), e.get('stage')) for e in named(on_ev, 'stage', 'gate', 'attempt_failed')]}")
        check(f"2 {name}: identical attempt/feedback/rejected at every save",
              save_trace(on.saves) == save_trace(off.saves), "")
        check(f"2 {name}: identical model calls per job",
              Counter(c["job"] for c in on_fake.calls)
              == Counter(c["job"] for c in off_fake.calls)
              and [c["kind"] for c in on_fake.calls] == [c["kind"] for c in off_fake.calls],
              f"{[c['kind'] for c in on_fake.calls]}")
        check(f"2 {name}: a full retry happened, no PATCH stage, no patch_* event",
              on_fake.count("translate") >= 2 and on_fake.count("patch") == 0
              and "PATCH" not in [e["stage"] for e in begins(on_ev)]
              and not named(on_ev, "patch_applied", "patch_escalated"),
              f"{[c['kind'] for c in on_fake.calls]}")


def case_2_controls() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), terms=GLOSSARY)
        fake = Fake(faith=lambda n, p: fail(10) if n == 1 else PASS)
        run(proj, fake, verify=[])
        check("2 control: the same term fixture patches when nothing is contaminated",
              fake.count("patch") == 1 and fake.count("translate") == 1,
              f"{[c['kind'] for c in fake.calls]}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), src=source_lines({5: "字" * 4500, 22: "字" * 4500}))
        fake = Fake(faith=lambda n, p: fail(5, 22) if n == 1 else PASS)
        run(proj, fake)
        check("2 control: the same long lines patch under the default pack cap",
              fake.count("patch") == 1 and fake.count("translate") == 1,
              f"{[c['kind'] for c in fake.calls]}")


def raise_value_error(n, targets, rejected):
    raise ValueError("the provider returned garbage")


ESCALATIONS = [
    ("malformed", lambda n, t, r: "I could not produce JSON for these lines."),
    ("index_mismatch", lambda n, t, r: {"lines": [{"i": t[0], "t": "Only one."}]}),
    ("index_mismatch", lambda n, t, r: {"lines": [{"i": x, "t": f"New {x}."}
                                                  for x in t + [6]]}),
    ("empty_line", lambda n, t, r: {"lines": [{"i": x, "t": "" if x == t[0] else
                                               f"New {x}."} for x in t]}),
    ("unchanged", lambda n, t, r: {"lines": [{"i": x, "t": r[x]} for x in t]}),
    ("error", raise_value_error),
]


def assert_escalation(label, reason, res, fake, events, rejected, latest,
                      failed_stage="FAITH") -> None:
    esc = named(events, "patch_escalated")
    check(f"3 {label}: exactly one patch_escalated, reason {reason}",
          len(esc) == 1 and esc[0].get("reason") == reason
          and esc[0].get("attempt") == 1 and esc[0].get("chapter") == CHAPTER
          and reason in patching.PATCH_ESCALATION_REASONS, f"{esc}")
    tail = tail_save(res.saves, 1)
    check(f"3 {label}: attempt +1 and the stage is TRANSLATE",
          tail.get("attempt") == 1 and tail.get("stage") == "TRANSLATE", f"{tail}")
    check(f"3 {label}: rejected is the last rejected draft",
          tail.get("rejected") == rejected,
          f"{(tail.get('rejected') or [])[:6]}")
    check(f"3 {label}: the patch budget, job and feedback mark are cleared",
          tail.get("patch_attempts") == 0 and "patch" not in tail
          and "patch_feedback_mark" not in tail, f"{tail}")
    failed = named(events, "attempt_failed")
    check(f"3 {label}: one attempt_failed, at {failed_stage}",
          len(failed) == 1 and failed[0].get("stage") == failed_stage
          and failed[0].get("attempt") == 1, f"{failed}")
    translates = fake.of("translate")
    second = translates[1]["prompt"] if len(translates) > 1 else ""
    check(f"3 {label}: the next TRANSLATE prompt carries the latest verdict's reasons",
          all(f"- {r}" in second for r in latest) and latest, f"{latest}")
    check(f"3 {label}: and the rejected draft it is fixing",
          "[Rejected Previous Attempt]" in second
          and all(frag(i, t) in second for i, t in enumerate(rejected, start=1)
                  if i in (5, 22)), "")
    check(f"3 {label}: the console says the patch escalated",
          f"[warn] patch escalated ({reason}) - full retranslation" in res.out, "")
    check(f"3 {label}: the retry then lands the chapter",
          res.exc is None and res.outcome == "translated"
          and len(translates) == 2, f"{res.outcome} {res.exc!r}")


def case_3_escalation_at_patch() -> None:
    for k, (reason, patch) in enumerate(ESCALATIONS):
        with tempfile.TemporaryDirectory() as td:
            proj = make_project(Path(td))
            fake = Fake(faith=lambda n, p: fail(5, 22, n=n) if n == 1 else PASS,
                        patch=patch)
            res = run(proj, fake)
            events = timeline(proj)
            label = f"{reason}#{k}"
            assert_escalation(label, reason, res, fake, events, draft(1),
                              ["Line 5: review 1 found a distortion",
                               "Line 22: review 1 found a distortion"])
            check(f"3 {label}: one PATCH call, no re-verification of the failed patch",
                  fake.count("patch") == 1 and fake.count("faith") == 2,
                  f"{[c['kind'] for c in fake.calls]}")
            if reason == "error":
                esc = named(events, "patch_escalated")
                check("3 error: the detail names the exception",
                      esc and "ValueError" in str(esc[0].get("detail")), f"{esc}")


def case_3_escalation_exhausted() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        fake = Fake(faith=lambda n, p: fail(5, 22, n=n) if n <= 3 else PASS)
        res = run(proj, fake)
        events = timeline(proj)
        rejected = draft(1)
        rejected[4] = "Patched2 line 5."
        rejected[21] = "Patched2 line 22."
        assert_escalation("exhausted (budget)", "exhausted", res, fake, events,
                          rejected, ["Line 5: review 3 found a distortion",
                                     "Line 22: review 3 found a distortion"])
        tail = tail_save(res.saves, 1)
        check("3 exhausted (budget): the reasons the applied patches addressed are "
              "not carried twice",
              tail.get("feedback") == ["Line 5: review 3 found a distortion",
                                       "Line 22: review 3 found a distortion"],
              f"{tail.get('feedback')}")
        check("3 exhausted (budget): two patches applied before the escalation",
              [e.get("patch") for e in named(events, "patch_applied")] == [1, 2], "")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))

        def faith(n, p):
            if n == 1:
                return fail(5, n=n)
            if n == 2:
                return fail(issues=[issue(0)],
                            reasons=["Line 0: the register drifts throughout"])
            return PASS
        fake = Fake(faith=faith)
        res = run(proj, fake)
        events = timeline(proj)
        rejected = draft(1)
        rejected[4] = "Patched1 line 5."
        assert_escalation("untargetable (line-0 re-review)", "untargetable", res,
                          fake, events, rejected,
                          ["Line 0: the register drifts throughout"])
        check("3 untargetable: the re-review came with budget left (1 of 2 spent)",
              [e.get("patch") for e in named(events, "patch_applied")] == [1], "")


def case_3_escalation_validate() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        fake = Fake(faith=lambda n, p: fail(1, n=n) if n == 1 else PASS,
                    patch=lambda n, t, r: {"lines": [{"i": 1, "t": "Listen to me."}]})
        res = run(proj, fake)
        events = timeline(proj)
        rejected = draft(1)
        rejected[0] = "Listen to me."
        state_fb = tail_save(res.saves, 1).get("feedback") or []
        check("3 validate: the patched draft failed the speech gate",
              any(fb.startswith("Line 1: the source opens a speech here")
                  for fb in state_fb), f"{state_fb}")
        assert_escalation("validate", "validate", res, fake, events, rejected,
                          state_fb, failed_stage="VALIDATE")


def case_4_bound() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), {"max_attempts": 3, "patch_max_attempts": 2})
        fake = Fake(faith=lambda n, p: fail(5, 22, n=n))
        res = run(proj, fake)
        events = timeline(proj)
        check("4a bound: an always-failing chapter ends needs-review",
              res.exc is None and res.outcome == "needs-review",
              f"{res.outcome} {res.exc!r}")
        check("4b bound: exactly 3 TRANSLATE, 6 PATCH and 9 FAITH calls",
              (fake.count("translate"), fake.count("patch"), fake.count("faith"))
              == (3, 6, 9), f"{[c['kind'] for c in fake.calls]}")
        per_attempt: list[Counter] = []
        for c in fake.calls:
            if c["kind"] == "translate":
                per_attempt.append(Counter())
            if per_attempt:
                per_attempt[-1][c["kind"]] += 1
        check("4c bound: per full attempt at most patch_max_attempts PATCH and "
              "1 + patch_max_attempts FAITH",
              all(a["patch"] == 2 and a["faith"] == 3 for a in per_attempt)
              and len(per_attempt) == 3, f"{per_attempt}")
        check("4d bound: FAITH reviews <= (max_attempts + 1) * (1 + patch_max_attempts)",
              fake.count("faith") <= (3 + 1) * (1 + 2), f"{fake.count('faith')}")
        check("4e bound: the patch counter restarts with each full attempt",
              [e.get("patch") for e in named(events, "patch_applied")]
              == [1, 2, 1, 2, 1, 2]
              and [e.get("attempt") for e in named(events, "patch_applied")]
              == [1, 1, 2, 2, 3, 3], "")
        check("4f bound: one exhausted escalation per full attempt",
              [(e.get("attempt"), e.get("reason"))
               for e in named(events, "patch_escalated")]
              == [(1, "exhausted"), (2, "exhausted"), (3, "exhausted")], "")
        ends = named(events, "chapter_end")
        check("4g bound: chapter_end counts full attempts only",
              ends and ends[0].get("attempts") == 3, f"{ends}")
        data = dashboard.collect.collect(proj)
        check("4k bound: the dashboard reads the always-failing chapter as a 0% "
              "hit-rate",
              data["patches"] == {"applied": 6, "resolved": 0, "escalated": 3}
              and "Targeted patches: 6 applied, 0 resolved, 3 escalated (hit-rate 0%)"
              in dashboard.render.render(data), f"{data['patches']}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), {"max_attempts": 2, "patch_max_attempts": 1})
        fake = Fake(faith=lambda n, p: fail(5, n=n))
        res = run(proj, fake)
        check("4h bound: the counts follow the configured budget (2 attempts x 1 patch)",
              res.outcome == "needs-review"
              and (fake.count("translate"), fake.count("patch"), fake.count("faith"))
              == (2, 2, 4), f"{[c['kind'] for c in fake.calls]}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), {"max_attempts": 1, "patch_max_attempts": 1},
                            terms=GLOSSARY)
        retire = [{"source": "灵石", "chapter": CHAPTER, "mistranslates": True,
                   "action": "retire", "reason": "over-bound"}]
        fake = Fake(faith=lambda n, p: fail(5, n=n))
        res = run(proj, fake, verify=lambda n: retire if n == 2 else [])
        events = timeline(proj)
        check("4i bound: the fix-retry grant adds exactly one full attempt",
              res.outcome == "needs-review"
              and "retrying once with the corrected glossary" in res.out
              and named(events, "glossary_overbind_fix"),
              f"{res.outcome} {res.exc!r}")
        check("4j bound: with the grant, FAITH reviews reach and do not pass "
              "(max_attempts + 1) * (1 + patch_max_attempts)",
              (fake.count("translate"), fake.count("patch"), fake.count("faith"))
              == (2, 2, 4) and fake.count("faith") <= (1 + 1) * (1 + 1),
              f"{[c['kind'] for c in fake.calls]}")


def case_5_crash_during_patch() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        first = Fake(faith=lambda n, p: fail(5, 22, n=n) if n == 1 else PASS,
                     crash={("patch", 1)})
        res = run(proj, first)
        state = state_file(proj)
        check("5a crash@PATCH: the crash propagates out of run_chapter",
              isinstance(res.exc, errors.PipelineError), f"{res.exc!r}")
        check("5b crash@PATCH: the saved state is PATCH with its job and the "
              "unpatched draft",
              state.get("stage") == "PATCH" and state.get("attempt") == 0
              and (state.get("patch") or {}).get("targets") == [5, 22]
              and state.get("lines") == draft(1)
              and state.get("patch_attempts") == 0, f"{state}")
        ends = named(timeline(proj), "chapter_end")
        check("5c crash@PATCH: chapter_end records the crash",
              ends and ends[-1].get("outcome") == "crashed", f"{ends}")
        before = len(timeline(proj))
        second = Fake(faith=lambda n, p: PASS)
        res2 = run(proj, second)
        events = timeline(proj)[before:]
        kinds = [c["kind"] for c in second.calls]
        check("5d crash@PATCH: the resume starts at PATCH (no TRANSLATE, no FAITH first)",
              kinds[:2] == ["patch", "faith"] and "translate" not in kinds
              and "resuming at stage PATCH (attempt 0)" in res2.out, f"{kinds}")
        check("5e crash@PATCH: the resumed patch is against the unpatched draft",
              fix_rejected(second.of("patch")[0]["prompt"])
              == {5: "Draft1 line 5.", 22: "Draft1 line 22."}, "")
        check("5f crash@PATCH: the resumed chapter re-verifies and lands",
              res2.exc is None and res2.outcome == "translated"
              and [e["stage"] for e in begins(events)][:4]
              == ["PATCH", "VALIDATE", "BALANCE", "FAITH"]
              and "Patched1 line 5." in translated_body(proj), f"{res2.outcome}")
        applied = named(events, "patch_applied")
        check("5g crash@PATCH: the resumed patch is still attempt 1, patch 1",
              len(applied) == 1 and applied[0].get("attempt") == 1
              and applied[0].get("patch") == 1, f"{applied}")


def case_5_crash_after_splice() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        first = Fake(faith=lambda n, p: fail(5, 22, n=n) if n == 1 else PASS)
        res = run(proj, first, crash_after=lambda s: s.get("stage") == "VALIDATE"
                  and s.get("patch_attempts") == 1)
        state = state_file(proj)
        patched = draft(1)
        patched[4] = "Patched1 line 5."
        patched[21] = "Patched1 line 22."
        check("5h crash@splice: the crash propagates out of run_chapter",
              isinstance(res.exc, errors.PipelineError)
              and [c["kind"] for c in first.calls] == ["translate", "faith", "patch"],
              f"{res.exc!r}")
        check("5i crash@splice: the saved state is VALIDATE over the patched draft",
              state.get("stage") == "VALIDATE" and state.get("lines") == patched
              and state.get("attempt") == 0 and state.get("patch_attempts") == 1
              and "patch" not in state, f"{state}")
        md = (proj / "draft" / "CHAPTER_0001.md").read_text(encoding="utf-8")
        lj = json.loads((proj / "draft" / "CHAPTER_0001.lines.json")
                        .read_text(encoding="utf-8"))
        check("5i2 crash@splice: the draft files were patched before the splice save",
              "Patched1 line 5." in md and "Patched1 line 22." in md
              and "Draft1 line 5." not in md and lj.get("lines") == patched, md[:200])
        second = Fake(faith=lambda n, p: PASS)
        res2 = run(proj, second)
        kinds = [c["kind"] for c in second.calls]
        check("5j crash@splice: the resume starts at VALIDATE, no TRANSLATE or PATCH",
              kinds[0] == "faith" and "translate" not in kinds and "patch" not in kinds
              and "resuming at stage VALIDATE (attempt 0)" in res2.out, f"{kinds}")
        _, tr = faith_arrays(second.of("faith")[0]["prompt"])
        check("5k crash@splice: FAITH re-verifies the patched draft",
              [x["t"] for x in tr] == patched, "")
        check("5l crash@splice: the attempt is unchanged and the chapter lands",
              res2.outcome == "translated"
              and all(s.get("attempt") == 0 for s in res2.saves), f"{res2.outcome}")


def case_5_patch_state_without_job() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        run(proj, Fake(faith=lambda n, p: fail(5, n=n), crash={("patch", 1)}))
        path = proj / "draft" / "CHAPTER_0001.state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state.pop("patch", None)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        fake = Fake(faith=lambda n, p: PASS)
        res = run(proj, fake)
        kinds = [c["kind"] for c in fake.calls]
        check("5m resume: a PATCH state with no job re-runs FAITH on the saved draft",
              kinds[0] == "faith" and "patch" not in kinds and "translate" not in kinds
              and res.outcome == "translated", f"{kinds} {res.outcome}")


def case_6_consensus_patch() -> None:
    def block(model):
        return {"base_url": "http://test.invalid/v1", "model": model,
                "api_key_env": "K", "timeout_s": 5, "max_retries": 1}

    providers = {"translator": [block("cand-a"), block("cand-b")],
                 "reviewer": [block("solo")], "glossary": [block("solo")],
                 "annotator": [block("solo")], "recap": [block("solo")],
                 "consensus": [block("arbiter")]}
    calls: list[dict] = []
    first_line = (TEMPLATES / "consensus_patch.md").read_text(
        encoding="utf-8").split("\n", 1)[0]
    translator_first = (TEMPLATES / "consensus_translator.md").read_text(
        encoding="utf-8").split("\n", 1)[0]

    def fake_client(provider_cfg, prompt, json_schema=None, max_tokens=None,
                    meta_hook=None, enforce_ceiling=True, retry=None):
        reply = answer(provider_cfg, prompt, json_schema, max_tokens)
        if meta_hook is not None:
            meta_hook({"event": "llm_response", "model": provider_cfg.get("model"),
                       "usage": None, "finish_reason": "stop", "elapsed_s": 0.0,
                       "error": None})
        return reply

    def answer(provider_cfg, prompt, json_schema, max_tokens):
        model = provider_cfg.get("model")
        if "<Candidate responses>" in prompt:
            calls.append({"kind": "arbitrate", "model": model, "prompt": prompt,
                          "json_schema": json_schema})
            m = re.search(r"### Candidate 1 \(model: [^)]*\)\n\n(.*?)"
                          r"(?=\n\n### Candidate 2 |\n\n</Candidate responses>)",
                          prompt, re.S)
            return m.group(1)
        kind = sniff("reviewer" if model == "solo" and '"verdict"' in prompt
                     else "x", prompt)
        calls.append({"kind": kind, "model": model, "prompt": prompt,
                      "json_schema": json_schema, "max_tokens": max_tokens})
        if kind == "patch":
            return json.dumps({"lines": [{"i": t, "t": f"Patched by {model} line {t}."}
                                         for t in fix_targets(prompt)]})
        if kind == "faith":
            n = sum(1 for c in calls if c["kind"] == "faith")
            return json.dumps(fail(5, n=n) if n == 1 else PASS)
        if kind == "translate":
            arr = json.loads(prompt.rsplit("### Source Data", 1)[1].strip())
            return json.dumps({"title": "T", "lines": [
                {"i": x["i"], "t": draft_line(1, x["i"], x["t"])} for x in arr]},
                ensure_ascii=False)
        return canned(kind, prompt)

    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), providers=providers)
        real = llm_core.chat
        llm_core.chat = fake_client
        try:
            res = run(proj, None, stub_consensus=False)
        finally:
            llm_core.chat = real
        patches = [c for c in calls if c["kind"] == "patch"]
        arbs = [c for c in calls if c["kind"] == "arbitrate"]
        patch_arbs = [c for c in arbs if "### Reviewer Issues" in c["prompt"]]
        translate_arbs = [c for c in arbs if "### Source Data" in c["prompt"]]
        check("6a consensus: the chapter lands through the fanned-out patch",
              res.exc is None and res.outcome == "translated",
              f"{res.outcome} {res.exc!r}")
        check("6b consensus: both translator blocks got the same PATCH prompt and cap",
              sorted(c["model"] for c in patches) == ["cand-a", "cand-b"]
              and patches[0]["prompt"] == patches[1]["prompt"]
              and patches[0]["max_tokens"] == patches[1]["max_tokens"]
              and all(c["json_schema"] is schemas.PATCH_SCHEMA for c in patches),
              f"{[c['model'] for c in patches]}")
        p = patch_arbs[0]["prompt"] if patch_arbs else ""
        check("6c consensus: one patch arbitration, on the consensus block",
              len(patch_arbs) == 1 and patch_arbs[0]["model"] == "arbiter"
              and patch_arbs[0]["json_schema"] is schemas.PATCH_SCHEMA,
              f"{[(c['model']) for c in patch_arbs]}")
        check("6d consensus: the patch arbitration prompt is consensus_patch.md",
              p.startswith(first_line) and patches
              and patches[0]["prompt"] in p, p[:200])
        check("6e consensus: it makes no title demand",
              '"title"' not in p and 'JSON object with "title" and "lines"' not in p,
              "")
        check("6f consensus: the TRANSLATE arbitration still uses "
              "consensus_translator.md and its title demand",
              translate_arbs and translate_arbs[0]["prompt"].startswith(translator_first)
              and 'JSON object with "title" and "lines"' in translate_arbs[0]["prompt"],
              "")
        check("6g consensus: the merged patch is what was spliced",
              "Patched by cand-a line 5." in translated_body(proj), "")
        ledger = [e for e in named(timeline(proj), "llm_call")
                  if e.get("job") in ("translator", "consensus")]
        tagged = [(e.get("job"), e.get("consensus_for"), e.get("candidate"))
                  for e in ledger if e.get("arbitration") == "patch"]
        check("6h consensus: the patch's ledger lines carry arbitration=patch, "
              "the TRANSLATE ones do not",
              sorted(tagged, key=str) == sorted([("translator", None, 1),
                                                 ("translator", None, 2),
                                                 ("consensus", "translator", None)],
                                                key=str)
              and len(ledger) == 6, f"{tagged} {len(ledger)}")


def case_7_whipsaw() -> None:
    def patch(n, targets, rejected):
        text = "He picked up a spirit stone." if n == 1 else "He picked up a rock."
        return {"lines": [{"i": 10, "t": text}]}

    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), terms=GLOSSARY)
        fake = Fake(faith=lambda n, p: fail(10, n=n) if n <= 3 else PASS, patch=patch)
        res = run(proj, fake, verify=[])
        events = timeline(proj)
        declines = [e.get("declined") for e in named(events, "term_declines")]
        line10 = [faith_arrays(c["prompt"])[1][9]["t"] for c in fake.of("faith")[:3]]
        check("7a whipsaw: the patches flipped the pin decline -> comply -> decline",
              line10 == ["Draft1 line 10.", "He picked up a spirit stone.",
                         "He picked up a rock."], f"{line10}")
        check("7a2 whipsaw: the patch rounds recorded no term_declines, only the "
              "attempt's first rejection did",
              declines == [["灵石"]], f"{declines}")
        check("7b whipsaw: no term_whipsaw stop",
              not named(events, "term_whipsaw")
              and "stopped retranslation" not in res.out, "")
        check("7c whipsaw: the chapter still reaches the full retry and lands",
              fake.count("translate") == 2 and res.outcome == "translated"
              and [e.get("reason") for e in named(events, "patch_escalated")]
              == ["exhausted"], f"{[c['kind'] for c in fake.calls]} {res.outcome}")
        check("7d whipsaw: the history keeps one entry per full attempt",
              tail_save(res.saves, 1).get("term_declines") == [["灵石"]],
              f"{tail_save(res.saves, 1).get('term_declines')}")


def case_8_speech() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        fake = Fake(faith=lambda n, p: fail(2, n=n) if n == 1 else PASS)
        res = run(proj, fake)
        prompt = fake.of("patch")[0]["prompt"] if fake.count("patch") else ""
        check("8a speech: the patch prompt describes the speech the target is inside",
              "- lines 1-3: one speech - it opens at 1, closes at 3" in prompt, prompt[:300])
        body = translated_body(proj)
        line2 = next((ln for ln in body.splitlines() if "Patched1 line 2." in ln), "")
        check("8b speech: the patched mid-speech line gains no quote mark",
              res.outcome == "translated" and line2
              and not any(q in line2 for q in ('"', "“", "”")), line2)
        recs = [r for r in findings.read_findings(proj) if r.get("paragraph") == 2]
        check("8c speech: the speech check over the patched draft found nothing on it",
              not recs, f"{recs}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        fake = Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS)
        run(proj, fake)
        prompt = fake.of("patch")[0]["prompt"] if fake.count("patch") else ""
        check("8d speech: a target outside every speech gets no speech section",
              "one speech" not in prompt and "[FIX] i=5" in prompt, "")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        fake = Fake(faith=lambda n, p: fail(2, n=n) if n == 1 else PASS,
                    patch=lambda n, t, r: {"lines": [{"i": 2, "t": '"Do not rush this.'}]})
        res = run(proj, fake)
        recs = [r for r in findings.read_findings(proj)
                if r.get("paragraph") == 2 and r.get("check") == "C2"]
        check("8e speech: VALIDATE re-checks the patched draft and records a quote "
              "a mid-speech line gained",
              res.outcome == "translated" and len(recs) == 1, f"{recs}")


def case_9_feedback_until_verdict() -> None:
    reason = "Line 1: omits the speaker's warning about the sword"
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        fake = Fake(faith=lambda n, p: fail(1, n=n, reasons=[reason]) if n == 1 else PASS,
                    patch=lambda n, t, r: {"lines": [{"i": 1, "t": "Listen to me."}]})
        res = run(proj, fake)
        second = fake.of("translate")[1]["prompt"]
        check("9a validate: the original FAITH reason reaches the full retry",
              f"- {reason}" in second
              and [e.get("reason") for e in named(timeline(proj), "patch_escalated")]
              == ["validate"], second[:300])
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        reason = "Line 5: omits the warning about the sword"
        fake = Fake(faith=lambda n, p: fail(5, n=n, reasons=[reason]) if n == 1
                    else ("the reviewer wrote prose" if n == 2 else PASS))
        res = run(proj, fake)
        events = timeline(proj)
        second = fake.of("translate")[1]["prompt"] if fake.count("translate") > 1 else ""
        rejected = draft(1)
        rejected[4] = "Patched1 line 5."
        assert_escalation("faith_error", "faith_error", res, fake, events, rejected,
                          [reason])
        check("9b faith_error: the FAITH failure itself is reported to the retry too",
              "- FAITH review failed: " in second, "")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), {"patch_max_attempts": 1})
        stale, fresh = "Line 5: the stale reading", "Line 5: the fresh reading"
        fake = Fake(faith=lambda n, p: fail(5, n=n, reasons=[stale if n == 1 else fresh])
                    if n <= 2 else PASS)
        run(proj, fake)
        second = fake.of("translate")[1]["prompt"]
        check("9c re-rejection: the latest verdict's reason replaces the stale one",
              f"- {fresh}" in second and stale not in second, second[:300])
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), {"patch_max_attempts": 1})
        same = "Line 5: the same defect, reported twice"
        fake = Fake(faith=lambda n, p: fail(5, n=n, reasons=[same]) if n <= 2 else PASS)
        run(proj, fake)
        second = fake.of("translate")[1]["prompt"]
        check("9d re-rejection: a reason the re-review repeats appears once",
              second.count(same) == 1, f"{second.count(same)}")


def case_10_whipsaw_parity() -> None:
    def line_text(n, i, src):
        if not src.strip():
            return ""
        if n >= 2 and i in (10, 11):
            return "The spirit stone glowed."
        return draft_line(n, i, src)

    def patch(n, targets, rejected):
        if 10 in targets:
            return {"lines": [{"i": t, "t": "A rock."} for t in targets]}
        return default_patch(n, targets, rejected)

    runs = {}
    for budget in (1, 0):
        with tempfile.TemporaryDirectory() as td:
            proj = make_project(Path(td), {"max_attempts": 5, "patch_max_attempts": budget},
                                terms=GLOSSARY)
            fake = Fake(faith=lambda n, p: fail(10, 11, n=n) if n == 5 else fail(5, n=n),
                        patch=patch, line_text=line_text)
            res = run(proj, fake, verify=[])
            runs[budget] = (res, fake, timeline(proj), state_file(proj))
    (on, on_fake, on_ev, on_state), (off, _, off_ev, off_state) = runs[1], runs[0]
    check("10a whipsaw parity: patching on, the sawtooth patch makes no whipsaw stop",
          on_fake.count("patch") == 5 and not named(on_ev, "term_whipsaw")
          and "stopped retranslation" not in on.out, f"{[c['kind'] for c in on_fake.calls]}")
    check("10b whipsaw parity: both runs end the way the unpatched run does",
          on.outcome == off.outcome == "needs-review"
          and "gave up after 5 attempts" in on.out and "gave up after 5 attempts" in off.out
          and not named(off_ev, "term_whipsaw"), f"{on.outcome} {off.outcome}")
    check("10c whipsaw parity: the decline history is identical, one entry per full "
          "attempt",
          on_state.get("term_declines") == off_state.get("term_declines")
          and len(on_state.get("term_declines") or []) == 5,
          f"{on_state.get('term_declines')} {off_state.get('term_declines')}")


LEGACY_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["SUCCESS", "FAILURE"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "reasons"],
    "additionalProperties": False,
}


def legacy_faithfulness(note: bool = True) -> str:
    text = (TEMPLATES / "faithfulness.md").read_text(encoding="utf-8")
    start = text.index("[Source Text]\n\nEach line is ")
    text = text[:start] + "[Source Text]\n\n" + text[text.index("{{source_lines}}"):]
    text = text[:text.index("[Line Anchors]")]
    text += ('Return ONE JSON object: {"verdict": "SUCCESS" or "FAILURE", '
             '"reasons": ["<concrete, actionable reason with line numbers>"]}. '
             "Only when FAILURE, list every concrete reason; on SUCCESS the "
             "reasons array must be empty. Output ONLY the JSON object.\n")
    if note:
        text += "Project note: this project keeps its own reviewer prompt.\n"
    return text


def case_11_legacy_faithfulness() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        (proj / "templates").mkdir()
        (proj / "templates" / "faithfulness.md").write_text(
            legacy_faithfulness(), encoding="utf-8", newline="\n")
        fake = Fake(faith=lambda n, p: fail(5, 22, n=n) if n == 1 else PASS)
        res = run(proj, fake)
        events = timeline(proj)
        faith = fake.of("faith")[0]
        check("11a legacy: the custom template keeps its text and has no \"issues\"",
              '"issues"' not in faith["prompt"]
              and "Project note: this project keeps its own reviewer prompt." in faith["prompt"],
              faith["prompt"][-300:])
        check("11b legacy: FAITH gets the pre-patching verdict schema",
              faith["json_schema"] is schemas.LEGACY_VERDICT_SCHEMA
              and schemas.LEGACY_VERDICT_SCHEMA == LEGACY_SCHEMA, "")
        check("11c legacy: FAITH gets the pre-patching plain string arrays",
              json.dumps(source_lines(), ensure_ascii=False) in faith["prompt"]
              and json.dumps(draft(1), ensure_ascii=False) in faith["prompt"]
              and '{"i": 1,' not in faith["prompt"], "")
        check("11d legacy: issues in the reply never patch; the full retry runs",
              fake.count("patch") == 0 and fake.count("translate") == 2
              and res.outcome == "translated"
              and not named(events, "patch_applied", "patch_escalated"),
              f"{[c['kind'] for c in fake.calls]}")
        check("11e legacy: the retry carries the reasons, not issue lines",
              tail_save(res.saves, 1).get("feedback")
              == ["Line 5: review 1 found a distortion",
                  "Line 22: review 1 found a distortion"], "")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        (proj / "templates").mkdir()
        (proj / "templates" / "faithfulness.md").write_text(
            legacy_faithfulness(), encoding="utf-8", newline="\n")
        fake = Fake(faith=lambda n, p: {"verdict": "FAILURE", "reasons": [],
                                        "issues": [issue(5)]} if n == 1 else PASS)
        res = run(proj, fake)
        check("11f legacy: a rejection with no reasons gets the generic reason, as "
              "before",
              tail_save(res.saves, 1).get("feedback")
              == ["faithfulness review rejected the translation without giving reasons"],
              f"{tail_save(res.saves, 1).get('feedback')}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        (proj / "templates").mkdir()
        shipped = legacy_faithfulness(note=False).encode("utf-8")
        (proj / "templates" / "faithfulness.md").write_bytes(shipped)
        fake = Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS)
        run(proj, fake)
        check("11g legacy: a byte-identical copy of the pre-patching shipped template "
              "is a leftover, resolves to the shipped template, and patches",
              hashlib.sha256(shipped).hexdigest()
              == "91b104cf9ade72da6c83044c5cbe06d3f2cc20b39d7ebad828286eff2a5b8b14"
              and fake.of("faith")[0]["json_schema"] is schemas.VERDICT_SCHEMA
              and fake.count("patch") == 1, f"{[c['kind'] for c in fake.calls]}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        (proj / "templates").mkdir()
        (proj / "templates" / "faithfulness.md").write_text(
            legacy_faithfulness() + 'Never add an "issues" key to the object.\n',
            encoding="utf-8", newline="\n")
        fake = Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS)
        run(proj, fake)
        check("11h legacy: a template that only mentions \"issues\" in prose is still "
              "legacy",
              fake.of("faith")[0]["json_schema"] is schemas.LEGACY_VERDICT_SCHEMA
              and fake.count("patch") == 0, f"{[c['kind'] for c in fake.calls]}")


def case_12_selector_failures() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        v = fail(5)
        v["reasons"] = ["Line 5: distortion; see also line " + "9" * 5000]
        fake = Fake(faith=lambda n, p: v if n == 1 else PASS)
        res = run(proj, fake)
        check("12a 5000-digit citation: no crash, the full retry runs",
              res.exc is None and res.outcome == "translated"
              and fake.count("patch") == 0 and fake.count("translate") == 2,
              f"{res.outcome} {res.exc!r} {[c['kind'] for c in fake.calls]}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        real = patching._select_patch_targets

        def broken(*args, **kwargs):
            raise ValueError("selector bug")
        patching._select_patch_targets = broken
        try:
            fake = Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS)
            res = run(proj, fake)
        finally:
            patching._select_patch_targets = real
        check("12b a selector that raises means no targets: the full retry runs",
              res.exc is None and res.outcome == "translated"
              and fake.count("patch") == 0 and fake.count("translate") == 2
              and not named(timeline(proj), "patch_applied", "patch_escalated"),
              f"{res.outcome} {res.exc!r}")


def case_13_resume_sanitation() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        run(proj, Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS,
                       crash={("patch", 1)}))
        cfg_path = proj / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["patch_max_attempts"] = 0
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        before = len(timeline(proj))
        fake = Fake(faith=lambda n, p: PASS)
        res = run(proj, fake)
        events = timeline(proj)[before:]
        kinds = [c["kind"] for c in fake.calls]
        check("13a disabled: a pending job is dropped without a PATCH call",
              "patch" not in kinds and kinds[0] == "translate"
              and "PATCH" not in [e["stage"] for e in begins(events)]
              and res.outcome == "translated", f"{kinds}")
        esc = [(e.get("attempt"), e.get("reason")) for e in named(events, "patch_escalated")]
        check("13b disabled: one patch_escalated, reason disabled, then the full retry",
              esc == [(1, "disabled")]
              and "[warn] patch escalated (disabled) - full retranslation" in res.out
              and [e.get("stage") for e in named(events, "attempt_failed")] == ["FAITH"],
              f"{esc}")
        prompt = fake.of("translate")[0]["prompt"]
        check("13c disabled: the retry carries the FAITH reason and the rejected draft",
              "- Line 5: review 1 found a distortion" in prompt
              and frag(5, "Draft1 line 5.") in prompt, "")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        run(proj, Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS,
                       crash={("patch", 1)}))
        (proj / "templates").mkdir()
        (proj / "templates" / "faithfulness.md").write_text(
            legacy_faithfulness(), encoding="utf-8", newline="\n")
        fake = Fake(faith=lambda n, p: PASS)
        res = run(proj, fake)
        check("13d disabled: a project now on a legacy faithfulness.md drops the job too",
              fake.count("patch") == 0
              and [e.get("reason") for e in named(timeline(proj), "patch_escalated")]
              == ["disabled"] and res.outcome == "translated",
              f"{[c['kind'] for c in fake.calls]}")
    for bad in (-3, True, "1", 1.5, None):
        with tempfile.TemporaryDirectory() as td:
            proj = make_project(Path(td), {"max_attempts": 1})
            run(proj, Fake(faith=lambda n, p: fail(5, n=n), crash={("patch", 1)}))
            path = proj / "draft" / "CHAPTER_0001.state.json"
            state = json.loads(path.read_text(encoding="utf-8"))
            state["patch_attempts"] = bad
            path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            fake = Fake(faith=lambda n, p: fail(5, n=n))
            res = run(proj, fake)
            check(f"13e patch_attempts {bad!r}: coerced to 0, the budget still bounds "
                  "the attempt",
                  (fake.count("patch"), fake.count("faith")) == (2, 2)
                  and res.outcome == "needs-review",
                  f"{[c['kind'] for c in fake.calls]} {res.outcome}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        run(proj, Fake(faith=lambda n, p: fail(5, 22, n=n) if n == 1 else PASS),
            crash_after=lambda s: s.get("stage") == "VALIDATE"
            and s.get("patch_attempts") == 1)
        path = proj / "draft" / "CHAPTER_0001.state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["lines"] = None
        state["patch"] = {"targets": [5], "issues": [], "feedback_mark": 0}
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        before = len(timeline(proj))
        res = run(proj, Fake(faith=lambda n, p: PASS))
        first = res.saves[0] if res.saves else {}
        check("13f reset: a state forced back to TRANSLATE drops the job, the mark "
              "and the patch budget",
              first.get("patch_attempts") == 0 and "patch" not in first
              and "patch_feedback_mark" not in first and res.outcome == "translated"
              and all(e.get("round") == 0 for e in begins(timeline(proj)[before:])),
              f"{first}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        run(proj, Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS,
                       crash={("patch", 1)}))
        path = proj / "draft" / "CHAPTER_0001.state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["patch"]["targets"] = []
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        fresh = "Line 5: the re-review's own reading"
        fake = Fake(faith=lambda n, p: fail(5, n=n, reasons=[fresh]) if n == 1 else PASS)
        res = run(proj, fake)
        job = next((s for s in res.saves if s.get("stage") == "PATCH"), {})
        check("13g rescue: a job-less PATCH state re-runs FAITH with the stale reasons "
              "cut at the job's mark",
              [c["kind"] for c in fake.calls][:3] == ["faith", "patch", "faith"]
              and job.get("feedback") == [fresh] and res.outcome == "translated",
              f"{job.get('feedback')} {[c['kind'] for c in fake.calls]}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        run(proj, Fake(faith=lambda n, p: fail(5, n=n) if n <= 2 else PASS,
                       crash={("patch", 2)}))
        cfg_path = proj / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["patch_max_attempts"] = 1
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        before = len(timeline(proj))
        fake = Fake(faith=lambda n, p: PASS)
        res = run(proj, fake)
        events = timeline(proj)[before:]
        check("13h lowered budget: a pending job past the new budget is dropped as "
              "disabled, without a PATCH call",
              fake.count("patch") == 0
              and [e.get("reason") for e in named(events, "patch_escalated")]
              == ["disabled"] and "patch 2/1" not in res.out
              and res.outcome == "translated", f"{[c['kind'] for c in fake.calls]}")
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td))
        run(proj, Fake(faith=lambda n, p: fail(5, 22, n=n) if n == 1 else PASS),
            crash_after=lambda s: s.get("stage") == "VALIDATE"
            and s.get("patch_attempts") == 1)
        cfg_path = proj / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["patch_max_lines"] = 0
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        before = len(timeline(proj))
        res = run(proj, Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS))
        events = timeline(proj)[before:]
        check("13i disabled after a splice: the re-rejection escalates as disabled",
              [e.get("reason") for e in named(events, "patch_escalated")]
              == ["disabled"] and res.outcome == "translated",
              f"{[(e.get('event'), e.get('reason')) for e in events]}")


def case_14_whipsaw_in_patch_round() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), terms=GLOSSARY)
        run(proj, Fake(faith=lambda n, p: fail(5, n=n) if n == 1 else PASS),
            verify=[], crash_after=lambda s: s.get("stage") == "VALIDATE"
            and s.get("patch_attempts") == 1)
        path = proj / "draft" / "CHAPTER_0001.state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["term_declines"] = [["灵石"], [], ["灵石"]]
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        before = len(timeline(proj))
        fake = Fake(faith=lambda n, p: fail(5, n=n))
        res = run(proj, fake, verify=[])
        events = timeline(proj)[before:]
        check("14a whipsaw in a patch round: one patch_escalated, reason whipsaw, "
              "before the stop",
              [e.get("reason") for e in named(events, "patch_escalated")] == ["whipsaw"]
              and named(events, "term_whipsaw") and res.outcome == "needs-review"
              and "[warn] patch escalated (whipsaw) - chapter stops for review" in res.out
              and "patch escalated (whipsaw) - full retranslation" not in res.out
              and "stopped retranslation" in res.out and fake.count("patch") == 0,
              f"{[e.get('event') for e in events]}")


def main() -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for case in (case_1_patch_success, case_2_no_target_routes_as_before,
                 case_2_controls, case_3_escalation_at_patch,
                 case_3_escalation_exhausted, case_3_escalation_validate,
                 case_4_bound, case_5_crash_during_patch, case_5_crash_after_splice,
                 case_5_patch_state_without_job, case_6_consensus_patch,
                 case_7_whipsaw, case_8_speech, case_9_feedback_until_verdict,
                 case_10_whipsaw_parity, case_11_legacy_faithfulness,
                 case_12_selector_failures, case_13_resume_sanitation,
                 case_14_whipsaw_in_patch_round):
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
