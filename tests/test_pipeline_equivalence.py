"""Equivalence oracle for the _run_chapter decomposition (D5).

Drives chapter.run_chapter end to end on scripted chapters with chat._chat
and llm.consensus.chat stubbed (the established suite convention) and
state.save_state traced, then compares the captured behavioral trace against
golden fixtures captured from the BASE (pre-decomposition) pipeline. The
captured surface is exactly: every model call (job, prompt bytes, schema,
max_tokens, chapter, arbitration) and every investigation (verify) call;
every logger event emitted ABOVE the chat._chat stub, in order (tier-1
orchestration, tier-2 chapter, the project bucket, and index.jsonl) -- the
llm_call/llm_request/llm_response rows are emitted BELOW the stub and are
NOT captured (the call arguments above ARE; the real chat path is covered
by other gate suites); every state.save_state snapshot; every
console line; every project artifact left on disk EXCEPT the logs/ run
files (captured as events), config.json and source/ (inputs); PLUS the two
derived logs artifacts the run writes -- logs/chapters/<stem>/report.md and
logs/findings.jsonl.

Time-derived fields are normalized to shape-asserted placeholders, never
equality-compared against a separately sampled clock (AGENTS.md clock-race
rule): event ts/updated_at -> <TS>, run_id -> <RUN_ID>, elapsed_s ->
<ELAPSED>; report.md prose run ids and ISO timestamps are normalized the same way,
and decimal numbers are substituted BROADLY (the elapsed_s cells, but the
regex would also match any non-time decimal such as a model id -- a known
precision limitation, latent today because the goldens' report.md has no
model-call rows); tree roots -> <ROOT>. findings.jsonl rows carry no
time fields. Scalar comparison is TYPE-AWARE (int != bool != float even when
== would conflate them), and both sides are JSON-loaded so types are stable.
The fixtures carry no machine-local state; the suite runs from any cwd and
in any import order.

Production run_id is second-resolution (logger.py:205:
time.strftime('%Y%m%d-%H%M%S') + command tag + os.getpid()). Two invocations
of run_chapter in ONE process that land in the same second therefore share
a run_id, append to the same tier-1 file, and make report.md's per-run
header (outcome/attempts) order-ambiguous -- a pre-existing production
clock race (the AGENTS.md-named run_id race), not a decomposition
regression. The resume scenarios call run_chapter twice in one process, so
drive() forces a UNIQUE pid per invocation (os.getpid patched to
real_getpid() + an incrementing counter, restored in finally): each
_start_run then computes a distinct run_id even within the same second,
each run gets its own tier-1 file, and report.md deterministically reflects
the FINAL run. run_id is normalized to <RUN_ID> in the comparison, so the
fake pid changes no compared value. This harness seam is applied
identically to base capture and new compare, removing the race from both
sides without masking any decomposition difference; report.md's
outcome/attempts are still fully compared, never normalized away.

Scenario classes (each must actually fire its claimed path, asserted live
besides the fixture comparison): plain success; FAITH rejection patched and
resolved (both count_attempt=False restarts); patch escalation falling back
to the full retry; term whipsaw stopping at needs-review; over-bind
retirement with the corrected-glossary retry; multi-chunk resume after a
mid-TRANSLATE crash AND stage-level resume entering at FAITH (start_idx > 0);
LLMFatal and LLMExhausted riding the fatal channel out of the run; an
empty-source chapter taking prepare()'s early-return needs-review path (no
LLM call, no translated file); and the speech-check refusal floor stopping
the run via _check_refusal_rate. The refusal floor IS seedable through the
fake: check_speech is deterministic arithmetic over source/translation
lines, and C1 (the only refuse tier) fires when the source opens a speech
the translation drops, so a chapter of dropped-opening speeches trips the
floor without any real provider behavior.

Run from anywhere:

    uv run tests/test_pipeline_equivalence.py

Regenerate the golden fixtures (development only, against a trusted BASE
pipeline):

    uv run tests/test_pipeline_equivalence.py --capture
"""

# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.31", "pyyaml>=6.0", "ebooklib>=0.18", "pillow>=10.0", "openai>=1.60", "anthropic>=1.0"]
# ///
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "novel-translator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import config, errors
from lib.pipeline import chapter, chat, state
from lib.llm import consensus as llm_consensus, errors as llm_errors
from lib.logs import logger

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pipeline_equivalence"

PASSED = 0
FAILED: list[str] = []

CHAPTER = "CHAPTER_0001.md"
STEM = "CHAPTER_0001"
N_PATCH = 40
SPEECH = {1: "\u201c\u4f60\u542c\u6211\u8bf4\u3002", 2: "\u8fd9\u4ef6\u4e8b\u4e0d\u80fd\u6025\u3002", 3: "\u4f60\u660e\u767d\u5417\uff1f\u201d"}
TERM_LINES = {10: "\u4ed6\u6361\u8d77\u4e00\u5757\u7075\u77f3\u3002", 11: "\u7075\u77f3\u53d1\u5149\u4e86\u3002"}
EMPTY_LINE = 20
SRC_PLAIN = ["\u8fd9\u662f\u7b2c\u4e00\u53e5\u8bdd\u3002", "\u8fd9\u662f\u7b2c\u4e8c\u53e5\u8bdd\u3002", "\u8fd9\u662f\u7b2c\u4e09\u53e5\u8bdd\u3002"]
SRC_TERM = ["\u4ed6\u6361\u8d77\u4e00\u5757\u7075\u77f3\u3002", "\u7075\u77f3\u53d1\u5149\u4e86\u3002", "\u7b2c\u4e09\u884c\u3002"]
TERM_ENTRY = {"source": "\u7075\u77f3", "variants": [], "translation": "spirit stone",
              "alt_translations": [], "category": "item",
              "definition": "A spirit stone."}
DECLINING = ["Translated line 1.", "Translated line 2.", "Translated line 3."]
COMPLYING = ["It is a spirit stone.", "Translated line 2.", "Translated line 3."]
CHUNK_LINE = "\u4e2d" * 20
REFUSAL_SOURCE = ["\u201c\u4f60\u597d" + str(i) + "\u3002" for i in range(1, 6)]
PASS_VERDICT = {"verdict": "SUCCESS", "reasons": [], "issues": []}
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:\+00:00|Z)?$")
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-[a-z0-9-]+-\d+$")
RUN_ID_SUB = re.compile(r"\d{8}-\d{6}-[a-z0-9-]+-\d+")
ISO_SUB = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:\+00:00|Z)?")
FLOAT_SUB = re.compile(r"\d+\.\d+")


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
        print(f"PASS  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))


def is_int(value) -> bool:
    return type(value) is int


def patch_source() -> list[str]:
    out = []
    for i in range(1, N_PATCH + 1):
        if i in SPEECH:
            out.append(SPEECH[i])
        elif i in TERM_LINES:
            out.append(TERM_LINES[i])
        elif i == EMPTY_LINE:
            out.append("")
        else:
            out.append(f"\u8fd9\u662f\u7b2c{i}\u53e5\u8bdd\u3002")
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


def fail_verdict(lines: list[int], n: int) -> dict:
    return {"verdict": "FAILURE",
            "reasons": [f"Line {x}: review {n} found a distortion" for x in lines],
            "issues": [{"line": x, "severity": "major", "category": "distortion",
                        "reason": f"line {x} distorts the source"} for x in lines]}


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


def source_entries(prompt: str) -> list[dict]:
    return json.loads(prompt.rsplit("### Source Data", 1)[1].strip())


def fix_targets(prompt: str) -> list[int]:
    return [int(x) for x in re.findall(r"\[FIX\] i=(\d+)", prompt)]


def fix_rejected(prompt: str) -> dict[int, str]:
    return {int(i): t for i, t in re.findall(
        r"\[FIX\] i=(\d+)\n  source: [^\n]*\n  REJECTED: ([^\n]*)", prompt)}


def default_translate(n: int, entries: list[dict]) -> dict:
    return {"title": "Mock Title",
            "lines": [{"i": x["i"], "t": draft_line(n, x["i"], x["t"])}
                      for x in entries]}


def default_patch(n: int, targets: list[int], rejected: dict[int, str]) -> dict:
    return {"lines": [{"i": t, "t": quoted(t, f"Patched{n} line {t}.")}
                      for t in targets]}


class Scripted:
    """chat._chat fake: canned answers classified by prompt content, with
    per-kind call-indexed scripts and crash/fatal injection points."""

    def __init__(self, translate=None, faith=None, patch=None,
                 crash=(), fatal=(), cleanup="keep"):
        self.calls: list[dict] = []
        self.translate = translate or default_translate
        self.faith = faith or (lambda n, prompt: PASS_VERDICT)
        self.patch = patch or default_patch
        self.crash = set(crash)
        self.fatal = list(fatal)
        self.cleanup = cleanup

    def count(self, kind: str) -> int:
        return sum(1 for c in self.calls if c["kind"] == kind)

    def of(self, kind: str) -> list[dict]:
        return [c for c in self.calls if c["kind"] == kind]

    def __call__(self, project_dir, cfg, job, prompt, json_schema=None,
                 max_tokens=None, chapter=None, arbitration=None):
        kind = sniff(job, prompt)
        self.calls.append({
            "job": job, "kind": kind, "prompt": prompt,
            "schema": (json.dumps(json_schema, sort_keys=True, ensure_ascii=False)
                       if json_schema is not None else None),
            "max_tokens": max_tokens, "chapter": chapter,
            "arbitration": arbitration})
        n = self.count(kind)
        if (kind, n) in self.crash:
            raise errors.PipelineError(f"simulated crash in {kind} call {n}")
        for fkind, fn, exc in self.fatal:
            if (kind, n) == (fkind, fn):
                raise exc
        if kind == "patch":
            out = self.patch(n, fix_targets(prompt), fix_rejected(prompt))
        elif kind == "faith":
            out = self.faith(n, prompt)
        elif kind == "translate":
            out = self.translate(n, source_entries(prompt))
        elif kind == "cleanup":
            if self.cleanup == "empty":
                out = {"decisions": []}
            else:
                found = [s.split()[0] for s in
                         prompt.rsplit("[Flagged Terms]", 1)[1]
                         .rsplit("[Sample Source Lines]", 1)[0].split("\n")
                         if s.strip().startswith("- ")]
                out = {"decisions": [{"source": t, "keep": True,
                                      "reason": "named entity"} for t in found]}
        elif kind == "characters":
            out = {"updates": []}
        elif kind == "terms":
            out = {"terms": []}
        elif kind == "notes":
            out = {"notes": []}
        elif kind == "recap":
            out = {"recap": "Mock recap of the story so far."}
        else:
            out = {}
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)


def make_project(root: Path, lines: list[str], terms: list[dict] | None = None,
                 extra: dict | None = None) -> Path:
    proj = root / "proj"
    proj.mkdir()
    for name in ("source", "translated", "draft", "notes"):
        (proj / name).mkdir()
    (proj / "source" / CHAPTER).write_text(
        "\n".join(lines), encoding="utf-8", newline="\n")
    (proj / "chapters.json").write_text(
        json.dumps([{"file": CHAPTER, "number": 1, "suffix": "", "order": 0,
                     "status": "pending"}], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    block = {"base_url": "http://test.invalid/v1", "model": "m",
             "api_key_env": "K", "timeout_s": 5, "max_retries": 1}
    cfg = dict(config.DEFAULTS)
    cfg["providers"] = {job: [dict(block)] for job in config.PROVIDER_JOBS}
    cfg["source_lang"] = "zh"
    cfg["target_lang"] = "en"
    cfg["auto_build_epub"] = False
    cfg["log_llm_keep_runs"] = 10
    cfg["log_chapter_keep_runs"] = 10
    cfg.update(extra or {})
    (proj / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (proj / "glossary.json").write_text(
        json.dumps({"terms": list(terms or [])}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return proj


def drive(proj: Path, scripted: Scripted, verify_rows, run_count: int = 1) -> dict:
    """run_chapter under the provider seams, once per run, with every
    state.save_state snapshot recorded in order."""
    saves: list[dict] = []
    verify_calls: list[dict] = []
    real_chat, real_save, real_consensus = (chat._chat, state.save_state,
                                            llm_consensus.chat)

    def tracing(draft_dir, file, st):
        real_save(draft_dir, file, st)
        snap = json.loads(json.dumps(st, ensure_ascii=False))
        snap.pop("updated_at", None)
        saves.append(snap)

    def verify_stub(project_dir, cfg, job, prompt, json_schema=None,
                    max_tokens=None, chapter=None, arbitration=None):
        if job != "verify":
            raise AssertionError(f"unexpected consensus job: {job}")
        verify_calls.append({
            "prompt": prompt,
            "schema": (json.dumps(json_schema, sort_keys=True, ensure_ascii=False)
                       if json_schema is not None else None)})
        rows = (verify_rows(len(verify_calls)) if callable(verify_rows)
                else verify_rows)
        return json.dumps({"verdicts": list(rows or [])}, ensure_ascii=False)

    chat._chat = scripted
    state.save_state = tracing
    llm_consensus.chat = verify_stub
    real_getpid = os.getpid
    pid_seq = {"n": 0}

    def unique_getpid():
        pid_seq["n"] += 1
        return real_getpid() + pid_seq["n"]

    os.getpid = unique_getpid
    runs: list[dict] = []
    try:
        for _ in range(run_count):
            logger._run_path = None
            buf = io.StringIO()
            outcome = None
            exc = None
            try:
                with contextlib.redirect_stdout(buf):
                    outcome = chapter.run_chapter(
                        proj, CHAPTER, config.load_config(proj))
            except Exception as caught:
                exc = caught
            runs.append({
                "outcome": outcome,
                "exc": (None if exc is None else
                        {"type": type(exc).__name__, "message": str(exc)}),
                "stdout": buf.getvalue().splitlines()})
    finally:
        os.getpid = real_getpid
        chat._chat = real_chat
        state.save_state = real_save
        llm_consensus.chat = real_consensus
    return {"runs": runs, "saves": saves, "calls": scripted.calls,
            "verify_calls": verify_calls}


def _norm(value, root: Path):
    if isinstance(value, dict):
        out = {}
        for key in sorted(value):
            item = value[key]
            if key == "ts":
                assert isinstance(item, str) and ISO_RE.match(item), f"ts shape: {item!r}"
                out[key] = "<TS>"
            elif key == "run_id":
                assert isinstance(item, str) and RUN_ID_RE.match(item), f"run_id shape: {item!r}"
                out[key] = "<RUN_ID>"
            elif key == "elapsed_s":
                assert isinstance(item, (int, float)) and item >= 0, f"elapsed_s shape: {item!r}"
                out[key] = "<ELAPSED>"
            elif key == "updated_at":
                assert isinstance(item, str) and (item == "" or ISO_RE.match(item)), f"updated_at shape: {item!r}"
                out[key] = "<TS>"
            else:
                out[key] = _norm(item, root)
        return out
    if isinstance(value, list):
        return [_norm(item, root) for item in value]
    if isinstance(value, str):
        text = value.replace(str(root), "<ROOT>").replace(root.as_posix(), "<ROOT>")
        if ISO_RE.match(text):
            return "<TS>"
        return text
    return value


def _norm_report(text: str, root: Path) -> str:
    """report.md prose: normalize the run id, the ISO 'began' timestamps and
    the elapsed_s floats (its only time-derived fields) to the same
    shape-asserted placeholders the events use, plus the tree root."""
    text = text.replace(str(root), "<ROOT>").replace(root.as_posix(), "<ROOT>")
    text = RUN_ID_SUB.sub("<RUN_ID>", text)
    text = ISO_SUB.sub("<TS>", text)
    text = FLOAT_SUB.sub("<ELAPSED>", text)
    return text


def _jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def collect(proj: Path, result: dict) -> dict:
    tier1: list[dict] = []
    for path in sorted((proj / "logs").glob("run-*.jsonl")):
        tier1.extend(_jsonl(path))
    tier2: list[dict] = []
    for path in sorted((proj / "logs" / "chapters").glob("*/run-*.jsonl")):
        tier2.extend(_jsonl(path))
    project_bucket: list[dict] = []
    for path in sorted((proj / "logs" / "project").glob("run-*.jsonl")):
        project_bucket.extend(_jsonl(path))
    index: list[dict] = []
    for path in sorted((proj / "logs").rglob("index.jsonl")):
        index.extend(_jsonl(path))
    reports: dict = {}
    for path in sorted((proj / "logs" / "chapters").glob("*/report.md")):
        reports[path.parent.name] = _norm_report(
            path.read_text(encoding="utf-8"), proj)
    findings = _norm(_jsonl(proj / "logs" / "findings.jsonl"), proj)
    artifacts: dict = {}
    for path in sorted(proj.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(proj).as_posix()
        if rel.startswith("logs/") or rel == "config.json" or rel.startswith("source/"):
            continue
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".json":
            artifacts[rel] = json.loads(text)
        else:
            artifacts[rel] = text
    return _norm({"runs": result["runs"], "saves": result["saves"],
                  "calls": result["calls"], "verify_calls": result["verify_calls"],
                  "tier1": tier1, "tier2": tier2, "project_bucket": project_bucket,
                  "index": index, "reports": reports, "findings": findings,
                  "artifacts": artifacts}, proj)


def named(events: list[dict], name: str) -> list[dict]:
    return [e for e in events if e.get("event") == name]


def begins(events: list[dict]) -> list[str]:
    return [e["stage"] for e in events
            if e.get("event") == "stage" and e.get("phase") == "begin"]


def first_diff(a, b, path: str = "$") -> str | None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            if key not in a:
                return f"{path}.{key}: missing in captured"
            if key not in b:
                return f"{path}.{key}: missing in fixture"
            diff = first_diff(a[key], b[key], f"{path}.{key}")
            if diff:
                return diff
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            diff = first_diff(x, y, f"{path}[{i}]")
            if diff:
                return diff
        return None
    if type(a) is not type(b):
        return f"{path}: type {type(a).__name__} != {type(b).__name__}"
    if a != b:
        sa, sb = json.dumps(a, ensure_ascii=False), json.dumps(b, ensure_ascii=False)
        return f"{path}: {sa[:160]} != {sb[:160]}"
    return None


def scenario(name: str, build, evidence, capture: bool) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, result, runs = build(root)
        captured = collect(proj, result)
    captured = json.loads(json.dumps(captured, ensure_ascii=False))
    try:
        evidence(captured, result, runs)
    except Exception as exc:
        check(f"{name} evidence", False, f"{type(exc).__name__}: {exc}")
    fixture = FIXTURES / f"{name}.json"
    if capture:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        fixture.write_text(
            json.dumps(captured, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        check(f"{name} fixture captured", fixture.is_file(), str(fixture))
        return
    if not fixture.is_file():
        check(f"{name} fixture present", False, str(fixture))
        return
    golden = json.loads(fixture.read_text(encoding="utf-8"))
    diff = first_diff(captured, golden)
    check(f"{name} trace identical to the pre-decomposition golden", diff is None,
          diff or "")


def ev_success(cap, result, runs) -> None:
    check("success outcome translated",
          runs[0]["exc"] is None and runs[0]["outcome"] == "translated",
          str(runs[0]))
    ends = named(cap["tier1"], "chapter_end")
    clean = [s for s in chapter.STAGES if s != "PATCH"]
    check("success one attempt, every non-PATCH stage",
          len(ends) == 1 and is_int(ends[0]["attempts"]) and ends[0]["attempts"] == 1
          and ends[0]["stages_run"] == clean, str(ends))
    kinds = [c["kind"] for c in cap["calls"]]
    check("success call sequence",
          kinds == ["translate", "faith", "terms", "characters", "notes", "recap"],
          str(kinds))
    check("success stage begins in order", begins(cap["tier1"]) == clean,
          str(begins(cap["tier1"])))


def ev_patch_resolve(cap, result, runs) -> None:
    check("patch-resolve outcome translated",
          runs[0]["exc"] is None and runs[0]["outcome"] == "translated",
          str(runs[0]))
    kinds = [c["kind"] for c in cap["calls"]]
    check("patch-resolve one PATCH between two FAITH, no second TRANSLATE",
          kinds == ["translate", "faith", "patch", "faith", "terms", "characters",
                    "notes", "recap"], str(kinds))
    applied = named(cap["tier1"], "patch_applied")
    check("patch-resolve patch_applied fired (FAITH->PATCH restart)",
          len(applied) == 1 and applied[0]["target_lines"] == [5, 22]
          and is_int(applied[0]["patch"]) and applied[0]["patch"] == 1
          and is_int(applied[0]["attempt"]) and applied[0]["attempt"] == 1,
          str(applied))
    resolved = named(cap["tier1"], "patch_resolved")
    check("patch-resolve patch_resolved fired (PATCH->VALIDATE restart)",
          len(resolved) == 1 and is_int(resolved[0]["patches"])
          and resolved[0]["patches"] == 1, str(resolved))
    check("patch-resolve stage sequence re-enters VALIDATE",
          begins(cap["tier1"]) == ["TRANSLATE", "VALIDATE", "BALANCE", "FAITH",
                                   "PATCH", "VALIDATE", "BALANCE", "FAITH",
                                   "GLOSSARY_EXPAND", "CHARACTER_UPDATE",
                                   "TN_GENERATE", "TN_DEDUP", "ASSEMBLE"],
          str(begins(cap["tier1"])))
    ends = named(cap["tier1"], "chapter_end")
    attempts = named(cap["tier1"], "attempt")
    check("patch-resolve both restarts uncounted: one attempt event, attempts=1",
          len(attempts) == 1 and is_int(ends[0]["attempts"])
          and ends[0]["attempts"] == 1, str(ends))
    rounds = [(e["stage"], e.get("round")) for e in cap["tier1"]
              if e.get("event") == "stage" and e.get("phase") == "begin"]
    check("patch-resolve re-verification runs at round 1",
          rounds[5:8] == [("VALIDATE", 1), ("BALANCE", 1), ("FAITH", 1)]
          and all(is_int(r) for _s, r in rounds[5:8]),
          str(rounds))


def ev_patch_escalate(cap, result, runs) -> None:
    check("patch-escalate outcome translated after the full retry",
          runs[0]["exc"] is None and runs[0]["outcome"] == "translated",
          str(runs[0]))
    escalated = named(cap["tier1"], "patch_escalated")
    check("patch-escalate one unchanged escalation",
          len(escalated) == 1 and escalated[0]["reason"] == "unchanged",
          str(escalated))
    failed = named(cap["tier1"], "attempt_failed")
    check("patch-escalate failure tail ran on FAITH",
          len(failed) == 1 and failed[0]["stage"] == "FAITH"
          and is_int(failed[0]["attempt"]) and failed[0]["attempt"] == 1,
          str(failed))
    ends = named(cap["tier1"], "chapter_end")
    check("patch-escalate two counted attempts, one patch call",
          is_int(ends[0]["attempts"]) and ends[0]["attempts"] == 2
          and sum(1 for c in cap["calls"] if c["kind"] == "patch") == 1
          and sum(1 for c in cap["calls"] if c["kind"] == "translate") == 2,
          str(ends))


def ev_whipsaw(cap, result, runs) -> None:
    check("whipsaw outcome needs-review",
          runs[0]["exc"] is None and runs[0]["outcome"] == "needs-review",
          str(runs[0]))
    whips = named(cap["tier1"], "term_whipsaw")
    check("whipsaw event carries the sawtooth history",
          len(whips) == 1 and whips[0]["term"] == "\u7075\u77f3"
          and whips[0]["pinned"] == "spirit stone"
          and whips[0]["decline_history"] == [["\u7075\u77f3"], [], ["\u7075\u77f3"]],
          str(whips))
    check("whipsaw stopped at the third attempt, no patch path",
          sum(1 for c in cap["calls"] if c["kind"] == "translate") == 3
          and not [c for c in cap["calls"] if c["kind"] == "patch"], "")
    out = "\n".join(runs[0]["stdout"])
    check("whipsaw console stop block",
          "glossary pin contested: '\u7075\u77f3' -> 'spirit stone'" in out
          and "stopped retranslation - marked needs-review" in out, out[-400:])
    ends = named(cap["tier1"], "chapter_end")
    check("whipsaw chapter_end needs-review after 3 attempts",
          ends[0]["outcome"] == "needs-review" and is_int(ends[0]["attempts"])
          and ends[0]["attempts"] == 3, str(ends))
    g = cap["artifacts"].get("glossary.json", {})
    check("whipsaw glossary untouched",
          [t["source"] for t in g.get("terms", [])] == ["\u7075\u77f3"]
          and not g.get("retired"), json.dumps(g, ensure_ascii=False))


def ev_overbind(cap, result, runs) -> None:
    check("overbind outcome translated on the corrected-glossary retry",
          runs[0]["exc"] is None and runs[0]["outcome"] == "translated",
          str(runs[0]))
    fixes = named(cap["tier1"], "glossary_overbind_fix")
    check("overbind retirement event fired",
          len(fixes) == 1 and fixes[0]["removed"] == [
              {"source": "\u7075\u77f3", "reason": "over-bound mock entry"}],
          str(fixes))
    g = cap["artifacts"].get("glossary.json", {})
    check("overbind glossary retired shape",
          g.get("terms") == [] and g.get("retired") == ["\u7075\u77f3"],
          json.dumps(g, ensure_ascii=False))
    prompts = [c["prompt"] for c in cap["calls"] if c["kind"] == "translate"]
    check("overbind retry prompt dropped the retired pin",
          len(prompts) == 2 and "spirit stone" in prompts[0]
          and "spirit stone" not in prompts[1], f"{len(prompts)} prompts")
    check("overbind investigation called once", len(cap["verify_calls"]) == 1,
          str(len(cap["verify_calls"])))
    ends = named(cap["tier1"], "chapter_end")
    check("overbind two attempts", is_int(ends[0]["attempts"])
          and ends[0]["attempts"] == 2, str(ends))


def ev_resume_chunks(cap, result, runs) -> None:
    check("chunk-resume first run crashed, second translated",
          runs[0]["exc"] is not None
          and runs[0]["exc"]["type"] == "PipelineError"
          and runs[1]["exc"] is None and runs[1]["outcome"] == "translated",
          str(runs))
    ends = named(cap["tier1"], "chapter_end")
    check("chunk-resume crashed then translated chapter_end pair",
          [e["outcome"] for e in ends] == ["crashed", "translated"], str(ends))
    check("chunk-resume second run resumed at part 2/3",
          any("resuming translation at part 2/3 (4 lines already done)" in line
              for line in runs[1]["stdout"]), str(runs[1]["stdout"]))
    starts = named(cap["tier1"], "chapter_start")
    check("chunk-resume chapter_start carries the saved chunk",
          len(starts) == 2 and is_int(starts[1]["resume_chunks"])
          and starts[1]["resume_chunks"] == 1
          and starts[1]["resume_stage"] == "TRANSLATE", str(starts))
    chunks = named(cap["tier2"], "chunk")
    check("chunk-resume three ok chunk events across the runs",
          len(chunks) == 3 and all(c["outcome"] == "ok" for c in chunks)
          and [(c["index"], c["total"]) for c in chunks] == [(1, 3), (2, 3), (3, 3)]
          and all(is_int(c["index"]) and is_int(c["total"]) for c in chunks),
          str(chunks))
    check("chunk-resume a save persisted exactly one completed chunk",
          any(isinstance(s.get("chunks"), list) and len(s["chunks"]) == 1
              for s in cap["saves"]), "")


def ev_resume_stage(cap, result, runs) -> None:
    check("stage-resume first run crashed at FAITH, second translated",
          runs[0]["exc"] is not None
          and runs[0]["exc"]["type"] == "PipelineError"
          and runs[1]["exc"] is None and runs[1]["outcome"] == "translated",
          str(runs))
    starts = named(cap["tier1"], "chapter_start")
    check("stage-resume second run entered at FAITH (start_idx > 0)",
          len(starts) == 2 and starts[1]["resume_stage"] == "FAITH",
          str(starts))
    ends_idx = [i for i, e in enumerate(cap["tier1"])
                if e.get("event") == "chapter_end"]
    run2 = cap["tier1"][ends_idx[0] + 1:]
    check("stage-resume no TRANSLATE begin and no attempt event on the resume",
          "TRANSLATE" not in begins(run2) and not named(run2, "attempt"),
          str(begins(run2)))
    check("stage-resume first resumed stage is FAITH",
          begins(run2)[0] == "FAITH", str(begins(run2)))
    check("stage-resume resume console line",
          any("resuming at stage FAITH (attempt 0)" in line
              for line in runs[1]["stdout"]), str(runs[1]["stdout"]))


def ev_fatal(cap, result, runs) -> None:
    check("fatal LLMFatal propagated out of run_chapter",
          runs[0]["exc"] is not None and runs[0]["exc"]["type"] == "LLMFatal",
          str(runs[0]))
    ends = named(cap["tier1"], "chapter_end")
    check("fatal chapter_end crashed with the error recorded",
          len(ends) == 1 and ends[0]["outcome"] == "crashed"
          and str(ends[0].get("error", "")).startswith("LLMFatal:"), str(ends))
    check("fatal TRANSLATE began but never ended",
          begins(cap["tier1"]) == ["TRANSLATE"]
          and not [e for e in cap["tier1"]
                   if e.get("event") == "stage" and e.get("phase") == "end"], "")
    rows = cap["index"]
    check("fatal index closed the chapter",
          [r["phase"] for r in rows] == ["open", "close"]
          and rows[-1]["outcome"] == "crashed", str(rows))


def ev_exhausted(cap, result, runs) -> None:
    check("exhausted LLMExhausted propagated out of run_chapter",
          runs[0]["exc"] is not None
          and runs[0]["exc"]["type"] == "LLMExhausted", str(runs[0]))
    ends = named(cap["tier1"], "chapter_end")
    check("exhausted chapter_end crashed with the error recorded",
          len(ends) == 1 and ends[0]["outcome"] == "crashed"
          and str(ends[0].get("error", "")).startswith("LLMExhausted:"),
          str(ends))


def ev_empty_source(cap, result, runs) -> None:
    check("empty-source outcome needs-review, no exception",
          runs[0]["exc"] is None and runs[0]["outcome"] == "needs-review",
          str(runs[0]))
    check("empty-source made no model or investigation call",
          cap["calls"] == [] and cap["verify_calls"] == [], str(cap["calls"]))
    check("empty-source warn line reached the console",
          any("source chapter has no content - marked needs-review" in line
              for line in runs[0]["stdout"]), str(runs[0]["stdout"]))
    check("empty-source wrote no translated file",
          "translated/CHAPTER_0001.md" not in cap["artifacts"],
          str(sorted(cap["artifacts"])))
    ends = named(cap["tier1"], "chapter_end")
    check("empty-source chapter_end needs-review, zero attempts/stages",
          len(ends) == 1 and ends[0]["outcome"] == "needs-review"
          and is_int(ends[0]["attempts"]) and ends[0]["attempts"] == 0
          and ends[0]["stages_run"] == [], str(ends))
    check("empty-source logged no chapter_start (early return precedes it)",
          not named(cap["tier1"], "chapter_start"), str(cap["tier1"]))
    manifest = cap["artifacts"].get("chapters.json", [])
    check("empty-source manifest marked needs-review",
          manifest and manifest[0]["status"] == "needs-review", str(manifest))


def ev_refusal_stop(cap, result, runs) -> None:
    check("refusal-stop PipelineError propagated out of run_chapter",
          runs[0]["exc"] is not None
          and runs[0]["exc"]["type"] == "PipelineError"
          and "the speech check refused 5 of 5" in runs[0]["exc"]["message"],
          str(runs[0]))
    ends = named(cap["tier1"], "chapter_end")
    check("refusal-stop chapter_end crashed",
          len(ends) == 1 and ends[0]["outcome"] == "crashed"
          and str(ends[0].get("error", "")).startswith("PipelineError:"),
          str(ends))
    check("refusal-stop only TRANSLATE then VALIDATE began, VALIDATE never ended",
          begins(cap["tier1"]) == ["TRANSLATE", "VALIDATE"]
          and [e["stage"] for e in cap["tier1"]
               if e.get("event") == "stage" and e.get("phase") == "end"]
          == ["TRANSLATE"], str(begins(cap["tier1"])))
    check("refusal-stop burned only the translate call, no review",
          [c["kind"] for c in cap["calls"]] == ["translate"]
          and cap["verify_calls"] == [], str([c["kind"] for c in cap["calls"]]))
    rows = cap["index"]
    check("refusal-stop index closed the chapter as crashed",
          [r["phase"] for r in rows] == ["open", "close"]
          and rows[-1]["outcome"] == "crashed", str(rows))


def build_success(root):
    proj = make_project(root, SRC_PLAIN)
    scripted = Scripted()
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


def build_patch_resolve(root):
    proj = make_project(root, patch_source())
    scripted = Scripted(faith=lambda n, p: fail_verdict([5, 22], n) if n == 1
                        else PASS_VERDICT)
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


def build_patch_escalate(root):
    proj = make_project(root, patch_source())
    scripted = Scripted(
        faith=lambda n, p: fail_verdict([5, 22], n) if n == 1 else PASS_VERDICT,
        patch=lambda n, targets, rejected: {
            "lines": [{"i": t, "t": rejected[t]} for t in targets]})
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


def build_whipsaw(root):
    proj = make_project(root, SRC_TERM, terms=[TERM_ENTRY])
    scripted = Scripted(
        translate=lambda n, entries: {
            "title": "Mock Chapter Title",
            "lines": [{"i": x["i"],
                       "t": (COMPLYING if n == 2 else DECLINING)[x["i"] - 1]}
                      for x in entries]},
        faith=lambda n, p: {"verdict": "FAILURE",
                            "reasons": ["the review rejects this rendering"]},
        cleanup="empty")
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


def build_overbind(root):
    proj = make_project(root, SRC_TERM, terms=[TERM_ENTRY])
    verdicts = [(False, ["the review invented an event"]), (True, [])]

    def faith(n, prompt):
        ok, reasons = verdicts[n - 1] if n <= len(verdicts) else verdicts[-1]
        return {"verdict": "SUCCESS" if ok else "FAILURE", "reasons": reasons}

    scripted = Scripted(
        translate=lambda n, entries: {
            "title": "Mock Chapter Title",
            "lines": [{"i": x["i"], "t": x["t"]} for x in entries]},
        faith=faith)
    rows = [{"source": "\u7075\u77f3", "chapter": CHAPTER, "mistranslates": True,
             "action": "retire", "reason": "over-bound mock entry"}]
    result = drive(proj, scripted, rows)
    return proj, result, result["runs"]


def build_resume_chunks(root):
    proj = make_project(root, [CHUNK_LINE] * 10,
                        extra={"translate_max_output_tokens": 500})
    scripted = Scripted(crash={("translate", 2)})
    result = drive(proj, scripted, [], run_count=2)
    return proj, result, result["runs"]


def build_resume_stage(root):
    proj = make_project(root, SRC_PLAIN)
    scripted = Scripted(crash={("faith", 1)})
    result = drive(proj, scripted, [], run_count=2)
    return proj, result, result["runs"]


def build_fatal(root):
    proj = make_project(root, SRC_PLAIN)
    scripted = Scripted(fatal=[("translate", 1,
                                llm_errors.LLMFatal("provider fatal: mock"))])
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


def build_exhausted(root):
    proj = make_project(root, SRC_PLAIN)
    scripted = Scripted(fatal=[("translate", 1,
                                llm_errors.LLMExhausted("provider exhausted: mock"))])
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


def build_empty_source(root):
    proj = make_project(root, [])
    scripted = Scripted()
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


def build_refusal_stop(root):
    proj = make_project(root, REFUSAL_SOURCE)
    scripted = Scripted(translate=lambda n, entries: {
        "title": "Mock Title",
        "lines": [{"i": x["i"], "t": f"Plain line {x['i']}."} for x in entries]})
    result = drive(proj, scripted, [])
    return proj, result, result["runs"]


SCENARIOS = [
    ("success", build_success, ev_success),
    ("patch_resolve", build_patch_resolve, ev_patch_resolve),
    ("patch_escalate", build_patch_escalate, ev_patch_escalate),
    ("whipsaw", build_whipsaw, ev_whipsaw),
    ("overbind_retire", build_overbind, ev_overbind),
    ("resume_chunks", build_resume_chunks, ev_resume_chunks),
    ("resume_stage", build_resume_stage, ev_resume_stage),
    ("fatal", build_fatal, ev_fatal),
    ("exhausted", build_exhausted, ev_exhausted),
    ("empty_source", build_empty_source, ev_empty_source),
    ("refusal_stop", build_refusal_stop, ev_refusal_stop),
]


def main() -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    capture = "--capture" in sys.argv[1:]
    for name, build, evidence in SCENARIOS:
        try:
            scenario(name, build, evidence, capture)
        except Exception as exc:
            check(f"{name} scenario ran", False, f"{type(exc).__name__}: {exc}")
    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    for name in FAILED:
        print(f"  FAILED: {name}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
