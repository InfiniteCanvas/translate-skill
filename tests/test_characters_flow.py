# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.31", "pyyaml>=6.0", "ebooklib>=0.18", "pillow>=10.0", "openai>=1.60", "anthropic>=1.0"]
# ///
"""Integration: the CHARACTER_UPDATE stage and the [Character Voices] block.

Drives chapter.run_chapter with a fake chat._chat (no provider contacted):
contextual injection into TRANSLATE (every part of a multi-part chapter), FAITH
and PATCH and no other prompt; one advisory extraction call after acceptance
merged into characters.json; concurrent-manual-edit precedence; the advisory
failure paths (malformed response, unreadable sheet, LLMExhausted absorbed,
LLMFatal propagates); off-means-off byte identity; and template fillability.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "novel-translator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import characters, config
from lib.pipeline import chapter, chat
from lib.llm import errors as llm_errors
from lib.logs import logger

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


CHAPTER = "CHAPTER_0001.md"
BODY = ["林凡睁开双眼。", "苏婉递上一杯茶。", "林凡点了点头。", "苏婉转身离去。",
        "林凡踏上修行路。", "苏婉在身后挥手。", "林凡没有回头。", "苏婉轻轻叹息。"]
LONG_BODY = ["林凡说第%d句话，苏婉在一旁静静地听着。" % i for i in range(1, 9)]
BLOCK = "[Character Voices]"

LIN = {"source": "林凡", "aliases": ["凡哥"], "name": "Lin Fan",
       "pronouns": "he/him", "voice": "terse", "address_forms": {},
       "first_seen_chapter": CHAPTER, "last_updated_chapter": CHAPTER}
SU = {"source": "苏婉", "aliases": [], "name": "Su Wan",
      "pronouns": "she/her", "voice": "gentle", "address_forms": {},
      "first_seen_chapter": CHAPTER, "last_updated_chapter": CHAPTER}


def make_project(root: Path, body=None, entries=None, cfg_extra=None, terms=None) -> Path:
    proj = root / "proj"
    proj.mkdir()
    for d in ("source", "translated", "draft", "notes"):
        (proj / d).mkdir()
    (proj / "source" / CHAPTER).write_text("\n".join(body or BODY),
                                         encoding="utf-8", newline="\n")
    (proj / "chapters.json").write_text(
        json.dumps([{"file": CHAPTER, "number": 1, "suffix": "", "order": 0,
                     "status": "pending"}], ensure_ascii=False) + "\n", encoding="utf-8")
    cfg = {"providers": {"translator": {"base_url": "http://test.invalid/v1"}},
           "source_lang": "zh", "target_lang": "en", "auto_build_epub": False,
           "max_attempts": 2}
    cfg.update(cfg_extra or {})
    (proj / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
    (proj / "glossary.json").write_text(json.dumps({"terms": terms or []}, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    if entries is not None:
        characters.save(proj, {"version": 1, "characters": entries})
    return proj


def make_fake(calls, char_response=None, verdicts=None, char_exc=None, on_translate=None):
    state = {"reviewer": 0}

    def fake(project_dir, cfg, job, prompt, json_schema=None, max_tokens=None,
             chapter=None, arbitration=None):
        calls.append({"job": job, "arbitration": arbitration, "prompt": prompt})
        if job == "characters":
            if char_exc is not None:
                raise char_exc
            return char_response if char_response is not None else json.dumps({"updates": []})
        if job == "reviewer":
            i = state["reviewer"]
            state["reviewer"] += 1
            v = verdicts[i] if verdicts and i < len(verdicts) else {"verdict": "SUCCESS", "reasons": []}
            return json.dumps(v, ensure_ascii=False)
        if job == "translator":
            if on_translate is not None:
                on_translate(Path(project_dir))
            if arbitration == "patch":
                targets = [int(x) for x in re.findall(r"\[FIX\] i=(\d+)", prompt)]
                return json.dumps({"lines": [{"i": t, "t": f"Patched line {t}."} for t in targets]},
                                  ensure_ascii=False)
            arr = json.loads(prompt.rsplit("### Source Data", 1)[1].strip())
            return json.dumps({"title": "Mock Title",
                               "lines": [{"i": x["i"], "t": f"Line {x['i']}."} for x in arr]},
                              ensure_ascii=False)
        if job == "glossary":
            return json.dumps({"terms": []})
        if job == "annotator":
            return json.dumps({"notes": []})
        if job == "recap":
            return json.dumps({"recap": "Mock recap of the story so far."})
        return "{}"
    return fake


def run(proj, fake):
    logger._run_path = None
    orig = chat._chat
    chat._chat = fake
    buf = io.StringIO()
    outcome = exc = None
    try:
        with contextlib.redirect_stdout(buf):
            outcome = chapter.run_chapter(proj, CHAPTER, config.load_config(proj))
    except Exception as caught:
        exc = caught
    finally:
        chat._chat = orig
    return outcome, buf.getvalue(), exc


def translate_prompts(calls):
    return [c["prompt"] for c in calls if c["job"] == "translator" and c["arbitration"] is None]


def patch_prompts(calls):
    return [c["prompt"] for c in calls if c["job"] == "translator" and c["arbitration"] == "patch"]


def job_prompts(calls, job):
    return [c["prompt"] for c in calls if c["job"] == job]


def case_injection_and_extraction() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN), dict(SU)])
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls))
        tp = translate_prompts(calls)
        check("1a injection: chapter translated, one characters call",
              exc is None and outcome == "translated"
              and len(job_prompts(calls, "characters")) == 1, f"{outcome} {exc!r}")
        check("1b injection: every TRANSLATE prompt carries the block",
              tp and all(BLOCK in p for p in tp), f"n={len(tp)}")
        check("1c injection: the FAITH prompt carries the block",
              all(BLOCK in p for p in job_prompts(calls, "reviewer")), "")
        check("1d injection: the block names the matched characters and the guidance line",
              any("Lin Fan" in p and "林凡" in p and "pronoun and register consistency" in p for p in tp), "")
        check("1e injection: GLOSSARY_EXPAND and TN_GENERATE prompts do NOT carry the block",
              not any(BLOCK in p for p in job_prompts(calls, "glossary") + job_prompts(calls, "annotator")), "")
        cp = job_prompts(calls, "characters")[0]
        check("1f extraction: the characters prompt carries known_characters JSON, not the block",
              BLOCK not in cp and "林凡" in cp and '"source"' in cp, "")
        check("1g extraction: the call names its arbitration",
              any(c["job"] == "characters" and c["arbitration"] == "characters" for c in calls), "")
        check("1h fillability: no unfilled placeholder survives in the characters prompt",
              "{{" not in cp, cp[:200])
        check("1i extraction: an empty updates list writes nothing",
              characters.read(proj)[0]["characters"] == [LIN, SU], "")


def case_multipart_injection() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), body=LONG_BODY, entries=[dict(LIN), dict(SU)],
                            cfg_extra={"translate_max_output_tokens": 500})
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls))
        tp = translate_prompts(calls)
        check("2a multipart: a multi-part chapter translates",
              exc is None and outcome == "translated" and len(tp) >= 2, f"n={len(tp)} {exc!r}")
        check("2b multipart: EVERY part (first and continuity) carries the block",
              len(tp) >= 2 and all(BLOCK in p for p in tp), f"n={len(tp)}")


def case_patch_injection() -> None:
    verdicts = [{"verdict": "FAILURE", "reasons": ["Line 2: distortion"],
                 "issues": [{"line": 2, "severity": "major", "category": "distortion",
                             "reason": "line 2 distorts the source"}]},
                {"verdict": "SUCCESS", "reasons": []}]
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN), dict(SU)])
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, verdicts=verdicts))
        pp = patch_prompts(calls)
        check("3a patch: a line-anchored rejection patches and reaches translated",
              exc is None and outcome == "translated" and len(pp) == 1, f"{outcome} {exc!r} n={len(pp)}")
        check("3b patch: the PATCH prompt carries the block",
              pp and all(BLOCK in p for p in pp), "")


def case_merge_new_and_pin() -> None:
    resp = json.dumps({"updates": [{"source": "长老", "name": "Elder", "pronouns": "he/him",
                                    "voice": "formal"}]}, ensure_ascii=False)
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN)],
                            terms=[{"source": "长老", "variants": [], "translation": "The Elder",
                                    "definition": "d", "category": "person"}])
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, char_response=resp))
        data, reason = characters.read(proj)
        by = {c["source"]: c for c in data["characters"]}
        check("4a merge: the new character lands and the untouched one is unchanged",
              exc is None and outcome == "translated" and reason is None
              and "长老" in by and by["林凡"] == LIN, f"{by!r}")
        check("4b merge: name pinned to the exact glossary translation, not the proposal",
              by.get("长老", {}).get("name") == "The Elder", f"{by.get('长老')!r}")
        check("4c merge: last_updated_chapter stamped on the changed entry only",
              by.get("长老", {}).get("last_updated_chapter") == CHAPTER
              and by["林凡"]["last_updated_chapter"] == CHAPTER, "")
        check("4d merge: the [ok] line names the applied source",
              "[ok] characters: 1 updated (长老)" in out, out[-300:])


def case_concurrent_edit() -> None:
    resp = json.dumps({"updates": [{"source": "林凡", "voice": "model changed"},
                                   {"source": "苏婉", "voice": "model changed su"}]}, ensure_ascii=False)

    def human_edit(project_dir: Path) -> None:
        d, _ = characters.read(project_dir)
        for c in d["characters"]:
            if c["source"] == "林凡":
                c["name"] = "Human Edit"
        characters.save(project_dir, d)

    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN), dict(SU)])
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, char_response=resp, on_translate=human_edit))
        data, _ = characters.read(proj)
        by = {c["source"]: c for c in data["characters"]}
        check("5a concurrent: the manual edit wins over the stage's touched entry",
              exc is None and outcome == "translated"
              and by["林凡"]["name"] == "Human Edit" and by["林凡"]["voice"] == "terse",
              f"{by['林凡']!r}")
        check("5b concurrent: the stage's change to the untouched entry still lands",
              by["苏婉"]["voice"] == "model changed su", f"{by['苏婉']!r}")
        check("5c concurrent: one [warn] names the kept edit",
              "[warn] characters: kept your edit to 林凡" in out, out[-300:])
        check("5d concurrent: the [ok] line counts only the entry actually written",
              "[ok] characters: 1 updated (苏婉)" in out
              and "[ok] characters: 2 updated" not in out, out[-300:])


def case_advisory_malformed() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN)])
        before = (proj / "characters.json").read_bytes()
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, char_response='{"updates": 5}'))
        check("6a advisory: a malformed response never fails the chapter",
              exc is None and outcome == "translated", f"{outcome} {exc!r}")
        check("6b advisory: one [warn] names the failure and the sheet is unchanged",
              "character extraction failed - continuing" in out
              and (proj / "characters.json").read_bytes() == before, out[-300:])


def case_unreadable_sheet() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN)])
        (proj / "characters.json").write_text("{not valid json", encoding="utf-8", newline="\n")
        before = (proj / "characters.json").read_bytes()
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls))
        check("7a unreadable: the chapter still translates and spends NO characters call",
              exc is None and outcome == "translated"
              and len(job_prompts(calls, "characters")) == 0, f"{outcome} {exc!r}")
        check("7b unreadable: one [warn] at entry and the file is byte-identical",
              "skipped character update: characters.json unreadable" in out
              and (proj / "characters.json").read_bytes() == before, out[-300:])
        check("7c unreadable: no TRANSLATE prompt carries a block",
              not any(BLOCK in p for p in translate_prompts(calls)), "")


def case_exhausted_absorbed() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN)])
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, char_exc=llm_errors.LLMExhausted("rate limited")))
        check("8a exhausted: LLMExhausted is absorbed, chapter translates",
              exc is None and outcome == "translated"
              and "character extraction failed - continuing" in out, f"{outcome} {exc!r}")


def case_fatal_propagates() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN)])
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, char_exc=llm_errors.LLMFatal("dead key")))
        check("9a fatal: LLMFatal propagates out of run_chapter",
              isinstance(exc, llm_errors.LLMFatal), f"outcome={outcome} exc={exc!r}")


def case_off_means_off() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN), dict(SU)],
                            cfg_extra={"characters_enabled": False})
        before = (proj / "characters.json").read_bytes()
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls))
        check("10a off: chapter translates with no characters call and no CHARACTER_UPDATE stage",
              exc is None and outcome == "translated"
              and len(job_prompts(calls, "characters")) == 0
              and "CHARACTER_UPDATE" not in out, f"{outcome} {exc!r}")
        check("10b off: no prompt carries the block",
              not any(BLOCK in c["prompt"] for c in calls), "")
        check("10c off: characters.json is never read or written (byte-identical)",
              (proj / "characters.json").read_bytes() == before, "")


def case_off_malformed_untouched() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN)],
                            cfg_extra={"characters_enabled": False})
        (proj / "characters.json").write_text("{bad", encoding="utf-8", newline="\n")
        before = (proj / "characters.json").read_bytes()
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, char_response='{"updates": []}'))
        check("11a off+malformed: disabled feature never reads the malformed sheet",
              exc is None and outcome == "translated"
              and (proj / "characters.json").read_bytes() == before
              and "skipped character update" not in out, f"{outcome} {exc!r}")


def case_write_failure_warns() -> None:
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[dict(LIN)])
        resp = json.dumps({"updates": [{"source": "林凡", "voice": "new voice"}]},
                          ensure_ascii=False)
        real_save = characters.save

        def locked(project_dir, data):
            raise OSError("the file is locked by another process")

        characters.save = locked
        try:
            calls: list[dict] = []
            outcome, out, exc = run(proj, make_fake(calls, char_response=resp))
        finally:
            characters.save = real_save
        check("12a write failure: the chapter still translates",
              exc is None and outcome == "translated", f"{outcome} {exc!r}")
        check("12b write failure: one [warn] names it and no [ok] claims an update",
              "characters.json could not be written" in out
              and "[ok] characters:" not in out, out[-300:])


def case_prefix_named_sources() -> None:
    short = dict(LIN, source="林", name="Lin")
    resp = json.dumps({"updates": [{"source": "林", "voice": "model changed lin"},
                                   {"source": "林凡", "voice": "model changed fan"}]},
                      ensure_ascii=False)

    def human_edit(project_dir: Path) -> None:
        d, _ = characters.read(project_dir)
        for c in d["characters"]:
            if c["source"] == "林凡":
                c["name"] = "Human Edit"
        characters.save(project_dir, d)

    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), entries=[short, dict(LIN)])
        calls: list[dict] = []
        outcome, out, exc = run(proj, make_fake(calls, char_response=resp,
                                            on_translate=human_edit))
        data, _ = characters.read(proj)
        by = {c["source"]: c for c in data["characters"]}
        check("13a prefix: a kept edit to 林凡 does not suppress 林's own write",
              exc is None and outcome == "translated"
              and by["林"]["voice"] == "model changed lin"
              and by["林凡"]["name"] == "Human Edit", f"{by!r}")
        check("13b prefix: the [ok] line names exactly the written source",
              "[ok] characters: 1 updated (林)" in out, out[-300:])


def main() -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    case_injection_and_extraction()
    case_multipart_injection()
    case_patch_injection()
    case_merge_new_and_pin()
    case_concurrent_edit()
    case_advisory_malformed()
    case_unreadable_sheet()
    case_exhausted_absorbed()
    case_fatal_propagates()
    case_off_means_off()
    case_off_malformed_untouched()
    case_write_failure_warns()
    case_prefix_named_sources()
    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        print("failed checks:")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
