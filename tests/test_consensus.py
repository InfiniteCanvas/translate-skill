# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.31", "pyyaml>=6.0", "ebooklib>=0.18", "pillow>=10.0", "openai>=1.60", "anthropic>=1.0"]
# ///
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "novel-translator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import config
from lib.llm import consensus as llm_consensus, core as llm_core, errors as llm_errors, probe as llm_probe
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


ANNOUNCE = "[consensus] translator: 2 model(s) - merging results via the consensus provider"
TASK_PROMPT = (
    "Translate the following chapter into English.\n\n"
    "### Source Data\n\n第一行正文。\n第二行正文。\n"
)


def block(model: str | None, base_url: str = "http://fake:1/v1",
          temperature: float = 0.7, max_tokens: int = 4096) -> dict:
    """A hand-built provider block shaped like a normalized one."""
    return {"base_url": base_url, "model": model,
            "temperature": temperature, "max_tokens": max_tokens,
            "thinking": False}


def make_project(root: Path, name: str,
                 local_consensus: str | None = None,
                 local_job_templates: dict[str, str] | None = None) -> Path:
    """A sandbox project with a templates/ dir; consensus.md is left OUT so
    llm.consensus.chat exercises the skill-assets fallback, unless
    local_consensus text is given (then it becomes the project's copy).
    local_job_templates maps any further template file name to the project's
    own text, e.g. a consensus_<job>.md override."""
    proj = root / name
    (proj / "templates").mkdir(parents=True)
    files: dict[str, str] = {}
    if local_consensus is not None:
        files["consensus.md"] = local_consensus
    files.update(local_job_templates or {})
    for filename, text in files.items():
        (proj / "templates" / filename).write_text(
            text, encoding="utf-8", newline="\n")
    return proj


def two_block_cfg(cblock: dict, b1: dict | None = None,
                  b2: dict | None = None) -> dict:
    return {"providers": {"translator": [b1 or block("m1"), b2 or block("m2")],
                          "consensus": [cblock]},
            "log_llm": True}


def read_log_events(proj: Path) -> list[dict]:
    """Every parsed JSONL run line under <proj>/logs/, at any depth.

    These cases make chapter-less calls, so their model IO lands in the
    project bucket (logs/project/) rather than the tier-1 root -- a
    chapter-carrying case would land under logs/chapters/<stem>/. Recursing
    finds all three without the helper needing to know which."""
    events: list[dict] = []
    for path in sorted((proj / "logs").rglob("run-*.jsonl")):
        events.extend(json.loads(line)
                      for line in path.read_text(encoding="utf-8").splitlines()
                      if line.strip())
    return events


def _events_named(proj: Path, name: str) -> list[str]:
    """Reasons of every logged event with this name, for a negative assertion
    ("this event must no longer be emitted here")."""
    return [str(e.get("reason", "")) for e in read_log_events(proj)
            if e.get("event") == name]


def reset_globals() -> None:
    """Per-case module resets: the announce dedup and the logger's run
    pointer (so each sandbox's logs/ owns its run's trace)."""
    llm_consensus._ANNOUNCED.clear()
    logger._run_path = None


class FakeChat:
    """Stand-in for llm.core.chat, installed by attribute swap on the
    lib.llm.core module. Records every call as a dict (classified later BY
    PROMPT CONTENT, never order) and never invokes meta_hook itself --
    the tests invoke captured hooks explicitly for trace-log checks.
    Failures are scripted per provider-block model (fan-out candidates)
    or for the consensus call as a whole."""

    def __init__(self, fail_models: tuple[str, ...] = (),
                 fail_consensus: bool = False):
        self.calls: list[dict] = []
        self.fail_models = set(fail_models)
        self.fail_consensus = fail_consensus

    def __call__(self, provider_cfg: dict, prompt: str,
                 json_schema: dict | None = None,
                 max_tokens: int | None = None,
                 meta_hook=None,
                 enforce_ceiling: bool = True,
                 **kwargs) -> str:
        self.calls.append({"block": provider_cfg, "prompt": prompt,
                           "json_schema": json_schema,
                           "max_tokens": max_tokens,
                           "enforce_ceiling": enforce_ceiling,
                           "meta_hook": meta_hook})
        if prompt != TASK_PROMPT:
            if self.fail_consensus:
                raise llm_errors.LLMError("consensus endpoint down")
            return "merged-final"
        model = provider_cfg.get("model")
        if model in self.fail_models:
            raise llm_errors.LLMError(f"boom {model}")
        return f"reply-{model}"

    def fanout(self) -> list[dict]:
        """Candidate calls: the task prompt verbatim."""
        return [c for c in self.calls if c["prompt"] == TASK_PROMPT]

    def consensus(self) -> list[dict]:
        """Consensus calls: any prompt OTHER than the task prompt verbatim
        (the arbitration prompt wraps the task, whichever template built
        it -- the shipped copy or a project-local override)."""
        return [c for c in self.calls if c["prompt"] != TASK_PROMPT]


@contextlib.contextmanager
def patched_chat(fake: FakeChat):
    """Swap llm.core.chat on the module singleton (worker threads resolve the
    same module object, so pool.submit captures the fake too)."""
    orig = llm_core.chat
    llm_core.chat = fake
    try:
        yield
    finally:
        llm_core.chat = orig


@contextlib.contextmanager
def patched_resolve_model(raisr):
    """Swap llm.probe.resolve_model (label resolution only; avoids any network)."""
    orig = llm_probe.resolve_model
    llm_probe.resolve_model = raisr
    try:
        yield
    finally:
        llm_probe.resolve_model = orig


def case_a_single_block() -> None:
    """One block: one call, its text back, silent console, trace line
    tagged with the job name."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        b1 = block("m1")
        cfg = {"providers": {"translator": [b1],
                             "consensus": [block("c-merge", temperature=0.2)]},
               "log_llm": True}
        schema = {"type": "object"}
        fake = FakeChat()
        buf = io.StringIO()
        with patched_chat(fake), contextlib.redirect_stdout(buf):
            text = llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT,
                                  json_schema=schema, max_tokens=1000)
        out = buf.getvalue()
        check("a1 single block: exactly one chat call with that block and the task args",
              len(fake.calls) == 1 and fake.calls[0]["block"] is b1
              and fake.calls[0]["prompt"] == TASK_PROMPT
              and fake.calls[0]["json_schema"] is schema
              and fake.calls[0]["max_tokens"] == 1000,
              f"calls={len(fake.calls)}")
        check("a2 single block: returns its text, no consensus/console output",
              text == "reply-m1" and out == "",
              f"text={text!r} out={out!r}")
        hook = fake.calls[0]["meta_hook"]
        check("a3 single block: meta_hook captured for the call",
              callable(hook))
        hook({"event": "llm_request", "model": "m1", "call_id": "case-a"})
        events = read_log_events(proj)
        hit = [e for e in events if e.get("call_id") == "case-a"]
        check("a4 single block: hook writes a JSONL line tagged job=translator",
              len(hit) == 1 and hit[0]["job"] == "translator"
              and hit[0]["event"] == "llm_request"
              and hit[0]["model"] == "m1",
              f"hit={hit!r}")


def case_b_two_blocks() -> None:
    """Two blocks: fan-out + one consensus call over the shipped template
    (skill-assets fallback: the sandbox templates/ has no consensus.md),
    exact announce line once across TWO chat() invocations (dedup)."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cblock = block("c-merge", temperature=0.2, max_tokens=2048)
        cfg = two_block_cfg(cblock)
        schema = {"type": "object", "properties": {"lines": {"type": "array"}}}
        fake = FakeChat()
        buf = io.StringIO()
        with patched_chat(fake), contextlib.redirect_stdout(buf):
            r1 = llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT,
                                json_schema=schema, max_tokens=1000)
            r2 = llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT,
                                json_schema=schema, max_tokens=1000)
        out = buf.getvalue()
        fan, con = fake.fanout(), fake.consensus()
        check("b1 two blocks: two fan-out calls per invocation, task args verbatim",
              len(fan) == 4
              and all(c["json_schema"] is schema and c["max_tokens"] == 1000
                      for c in fan)
              and {c["block"]["model"] for c in fan} == {"m1", "m2"},
              f"fan={len(fan)}")
        check("b2 two blocks: one consensus call per invocation with the cblock",
              len(con) == 2
              and all(c["block"] is cblock for c in con),
              f"con={len(con)}")
        c = con[0]
        check("b3 two blocks: consensus prompt renders the translator's own "
              "template with both candidates",
              "You are the consensus arbitrator for the TRANSLATION job." in c["prompt"]
              and "### Candidate 1 (model: m1)\n\nreply-m1" in c["prompt"]
              and "### Candidate 2 (model: m2)\n\nreply-m2" in c["prompt"]
              and TASK_PROMPT in c["prompt"],
              f"prompt={c['prompt'][:300]!r}")
        check("b4 two blocks: consensus call keeps the schema, caps at max(task, cblock)",
              c["json_schema"] is schema and c["max_tokens"] == 2048,
              f"schema={c['json_schema']!r} max_tokens={c['max_tokens']!r}")
        check("b5 two blocks: the consensus response is the return value",
              r1 == r2 == "merged-final", f"r1={r1!r} r2={r2!r}")
        check("b6 two blocks: announce line exactly once across both invocations, no warns",
              out.count(ANNOUNCE) == 1 and "[warn] consensus:" not in out,
              f"count={out.count(ANNOUNCE)} out={out!r}")

    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cfg = two_block_cfg(block("c-merge", temperature=0.2, max_tokens=512))
        fake = FakeChat()
        with patched_chat(fake):
            llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT,
                           json_schema=None, max_tokens=4096)
        con = fake.consensus()
        check("b7 two blocks: consensus max_tokens never drops below the task cap",
              len(con) == 1 and con[0]["max_tokens"] == 4096,
              f"max_tokens={con[0]['max_tokens'] if con else None!r}")
        check("b8 two blocks: synthesis opts out of the client ceiling clamp",
              len(con) == 1 and con[0]["enforce_ceiling"] is False,
              f"enforce_ceiling={con[0]['enforce_ceiling'] if con else None!r}")
        fan = [c for c in fake.calls if c["prompt"] == TASK_PROMPT]
        check("b9 two blocks: fan-out candidates stay clamped",
              len(fan) == 2 and all(c["enforce_ceiling"] is True for c in fan),
              f"n={len(fan)} "
              f"flags={[c['enforce_ceiling'] for c in fan]!r}")


def case_c_meta_keys() -> None:
    """Trace tags: fan-out lines carry candidate/candidates; the consensus
    line carries job=consensus + consensus_for."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cfg = two_block_cfg(block("c-merge", temperature=0.2))
        fake = FakeChat()
        with patched_chat(fake):
            llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT,
                           json_schema=None, max_tokens=1000)
        for i, call in enumerate(fake.calls):
            call["meta_hook"]({"event": "llm_request",
                               "model": call["block"].get("model"),
                               "call_id": f"case-c-{i}"})
        events = read_log_events(proj)
        fan_lines = [e for e in events if e.get("job") == "translator"]
        con_lines = [e for e in events if e.get("job") == "consensus"]
        check("c1 meta: fan-out lines carry 1-based candidate and candidates counts",
              len(fan_lines) == 2
              and sorted(e["candidate"] for e in fan_lines) == [1, 2]
              and all(e["candidates"] == 2 for e in fan_lines),
              f"fan={fan_lines!r}")
        check("c2 meta: consensus line tagged job=consensus with consensus_for",
              len(con_lines) == 1
              and con_lines[0]["consensus_for"] == "translator"
              and con_lines[0]["model"] == "c-merge",
              f"con={con_lines!r}")


def case_d_second_candidate_fails() -> None:
    """Candidate 2 fails after its retries: the run STOPS.

    This case used to pin the opposite -- survivor 1's text returned verbatim
    with a `[warn] ... continuing with the remaining candidates`. That fallback
    is gone. A chapter assembled from whichever model happened to answer is not
    the chapter the project configured, and the multi-model merge the run was
    set up for silently did not happen.
    """
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cfg = two_block_cfg(block("c-merge", temperature=0.2))
        fake = FakeChat(fail_models=("m2",))
        buf = io.StringIO()
        exc: Exception | None = None
        with patched_chat(fake), contextlib.redirect_stdout(buf):
            try:
                llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT)
            except Exception as caught:
                exc = caught
        out = buf.getvalue()
        check("d1 candidate 2 failed: the call raises instead of returning",
              exc is not None and isinstance(exc, llm_errors.LLMError),
              f"exc={exc!r}")
        check("d2 candidate 2 failed: no consensus call was made",
              len(fake.consensus()) == 0, f"con={len(fake.consensus())}")
        check("d3 candidate 2 failed: one [FAIL] naming the model, no fallback",
              "[FAIL] consensus: translator candidate 2/2 (m2) failed: "
              "LLMError: boom m2" in out
              and "continuing with the remaining candidates" not in out,
              f"out={out!r}")


def case_e_first_candidate_fails() -> None:
    """The mirror: candidate 1 fails, and that stops the run too."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cfg = two_block_cfg(block("c-merge", temperature=0.2))
        fake = FakeChat(fail_models=("m1",))
        buf = io.StringIO()
        exc: Exception | None = None
        with patched_chat(fake), contextlib.redirect_stdout(buf):
            try:
                llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT)
            except Exception as caught:
                exc = caught
        check("e1 candidate 1 failed: raises, no survivor is substituted",
              exc is not None and isinstance(exc, llm_errors.LLMError)
              and len(fake.consensus()) == 0
              and "candidate 1/2 (m1) failed: LLMError: boom m1"
              in buf.getvalue(), f"exc={exc!r} out={buf.getvalue()!r}")


def case_f_all_candidates_fail() -> None:
    """Every candidate failed: raises, and NAMES every one of them.

    Naming all failures before raising is the point -- an operator fixing a
    broken fan-out needs to know which models failed, not only the first.
    """
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cfg = two_block_cfg(block("c-merge", temperature=0.2))
        fake = FakeChat(fail_models=("m1", "m2"))
        exc: Exception | None = None
        buf = io.StringIO()
        with patched_chat(fake), contextlib.redirect_stdout(buf):
            try:
                llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT)
            except Exception as caught:
                exc = caught
        check("f1 all failed: raises llm.errors.LLMError",
              isinstance(exc, llm_errors.LLMError), f"exc={exc!r}")
        check("f2 all failed: BOTH candidates are named before the raise",
              "[FAIL] consensus: translator candidate 1/2 (m1) failed: "
              "LLMError: boom m1" in buf.getvalue()
              and "[FAIL] consensus: translator candidate 2/2 (m2) failed: "
              "LLMError: boom m2" in buf.getvalue(),
              f"out={buf.getvalue()!r}")


def case_g_consensus_call_fails() -> None:
    """The merge itself fails: fatal, NOT a degrade.

    This was the worst failure in the pipeline. The chapter came out looking
    translated, `chapters.json` said `translated`, and the multi-model merge
    everyone configured had simply never run -- behind one `[warn]` line and a
    tier-1 `degraded` event nobody reads during a batch.
    """
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cfg = two_block_cfg(block("c-merge", temperature=0.2))
        fake = FakeChat(fail_consensus=True)
        buf = io.StringIO()
        exc: Exception | None = None
        with patched_chat(fake), contextlib.redirect_stdout(buf):
            try:
                llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT)
            except Exception as caught:
                exc = caught
        check("g1 consensus call failed: raises instead of degrading",
              exc is not None and isinstance(exc, llm_errors.LLMError),
              f"exc={exc!r}")
        check("g2 consensus call failed: no 'without merging' fallback remains",
              "without merging" not in buf.getvalue()
              and len(fake.consensus()) == 1,
              f"out={buf.getvalue()!r}")
        check("g3 consensus call failed: no `degraded` event is emitted",
              not _events_named(proj, "degraded"),
              f"events={_events_named(proj, 'degraded')}")


def case_h_explicit_consensus_array() -> None:
    """A load_config'd project with an explicitly authored 2-block
    consensus array: the exact contractual ValueError at load time."""
    with tempfile.TemporaryDirectory() as td:
        proj = Path(td)
        (proj / "config.json").write_text(json.dumps({
            "providers": {
                "translator": {"base_url": "http://x/v1", "model": "m1"},
                "consensus": [{"model": "c1"}, {"model": "c2"}],
            },
        }), encoding="utf-8")
        exc: Exception | None = None
        try:
            config.load_config(proj)
        except Exception as caught:
            exc = caught
        check("h1 explicit 2-block consensus: load_config raises the exact ValueError",
              isinstance(exc, ValueError)
              and str(exc) == "providers.consensus must list exactly one model (got 2)",
              f"exc={exc!r}")


def case_i_unresolved_model_label() -> None:
    """A block with model None and an unresolvable endpoint labels its
    candidate "(unresolved model)" instead of failing the task. The label
    path is isolated by swapping llm.probe.resolve_model with a raiser (no
    network, no /models dependency)."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        cfg = two_block_cfg(block("c-merge", temperature=0.2),
                            b1=block(None, base_url="http://127.0.0.1:9/v1"))

        def boom_resolve(base_url, headers=None, protocol="openai"):
            raise RuntimeError("no models here")

        fake = FakeChat()
        with patched_resolve_model(boom_resolve), patched_chat(fake):
            text = llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT)
        con = fake.consensus()
        check("i1 unresolved model: candidate labeled (unresolved model), task still merges",
              len(con) == 1
              and "### Candidate 1 (model: (unresolved model))" in con[0]["prompt"]
              and "### Candidate 2 (model: m2)" in con[0]["prompt"]
              and text == "merged-final",
              f"prompt={con[0]['prompt'][:300] if con else None!r}")


def case_local_template_wins() -> None:
    """The overlay applies to whichever arbitration NAME a fan-out job
    resolves: a project-local consensus_<job>.md wins for that job, and the
    general consensus.md stays the fallback a project-local copy still wins
    for a job that ships no per-job template of its own."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(
            Path(td), "proj",
            local_consensus="LOCAL arbitrator.\n{{task_prompt}}\n***\n"
                            "{{candidates_section}}\n",
            local_job_templates={
                "consensus_translator.md": "LOCAL translator arbitrator.\n"
                                           "{{task_prompt}}\n***\n"
                                           "{{candidates_section}}\n"})
        cfg = two_block_cfg(block("c-merge", temperature=0.2))
        fake = FakeChat()
        with patched_chat(fake):
            llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT)
        con = fake.consensus()
        check("local template: the project's consensus_<job>.md wins over the "
              "skill's copy of the same name",
              len(con) == 1
              and con[0]["prompt"].startswith("LOCAL translator arbitrator.")
              and "You are the consensus arbitrator" not in con[0]["prompt"]
              and TASK_PROMPT in con[0]["prompt"]
              and "### Candidate 1 (model: m1)" in con[0]["prompt"],
              f"prompt={con[0]['prompt'][:200] if con else None!r}")

    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(
            Path(td), "proj",
            local_consensus="LOCAL arbitrator.\n{{task_prompt}}\n***\n"
                            "{{candidates_section}}\n")
        cfg = {"providers": {"auditor": [block("m1"), block("m2")],
                             "consensus": [block("c-merge", temperature=0.2)]},
               "log_llm": True}
        fake = FakeChat()
        with patched_chat(fake):
            llm_consensus.chat(proj, cfg, "auditor", TASK_PROMPT)
        con = fake.consensus()
        check("fallback: a job with no per-job template resolves the general "
              "consensus.md, and the project's copy of it still wins",
              len(con) == 1
              and con[0]["prompt"].startswith("LOCAL arbitrator.")
              and "You are the consensus arbitrator" not in con[0]["prompt"]
              and TASK_PROMPT in con[0]["prompt"]
              and "### Candidate 1 (model: m1)" in con[0]["prompt"],
              f"prompt={con[0]['prompt'][:200] if con else None!r}")

    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(
            Path(td), "proj",
            local_consensus="LOCAL arbitrator.\n{{task_prompt}}\n***\n"
                            "{{candidates_section}}\n")
        cfg = two_block_cfg(block("c-merge", temperature=0.2))
        fake = FakeChat()
        with patched_chat(fake):
            llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT)
        con = fake.consensus()
        check("precedence: a shipped per-job template beats a project-local "
              "general consensus.md (the per-job name resolves first)",
              len(con) == 1
              and con[0]["prompt"].startswith(
                  "You are the consensus arbitrator for the TRANSLATION job.")
              and "LOCAL arbitrator." not in con[0]["prompt"],
              f"prompt={con[0]['prompt'][:200] if con else None!r}")


def case_j_per_job_arbitrator() -> None:
    """Two fan-out jobs, two different arbitrators (v015).

    The point of the case is that the routing is PER JOB and not a coincidence:
    the translator merges through `consensus_translator` while the annotator,
    with no key of its own, still merges through the global `consensus`. Both
    jobs carry the SAME two candidate models, so only the arbitrator selection
    can explain the difference.

    Also pins that an absent key is the pre-v015 path untouched -- the existing
    case (b2) already asserts `c["block"] is cblock`, which is the identity
    guarantee every project without a per-job key keeps."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj = make_project(root, "perjob")
        global_arb = block("global-arb")
        translator_arb = block("translator-arb", max_tokens=4096)
        cfg = {"providers": {
                   "translator": [block("m1"), block("m2")],
                   "annotator": [block("m1"), block("m2")],
                   "consensus": [global_arb],
                   "consensus_translator": [{"model": "translator-arb"}],
               },
               "log_llm": True}
        fake = FakeChat()
        with patched_chat(fake), contextlib.redirect_stdout(io.StringIO()):
            r_t = llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT,
                                 max_tokens=1000)
            t_con = list(fake.consensus())
            fake.calls.clear()
            r_a = llm_consensus.chat(proj, cfg, "annotator", TASK_PROMPT,
                                 max_tokens=1000)
            a_con = list(fake.consensus())

        check("j1 routing: the translator merged through its OWN arbitrator",
              len(t_con) == 1
              and t_con[0]["block"].get("model") == "translator-arb",
              f"models={[c['block'].get('model') for c in t_con]!r}")
        check("j2 routing: the annotator, having no key of its own, merged "
              "through the global arbitrator (a per-job key never leaks sideways)",
              len(a_con) == 1 and a_con[0]["block"] is global_arb,
              f"blocks={[c['block'].get('model') for c in a_con]!r}")
        check("j3 inheritance: the partial per-job block inherited the global's "
              "base_url instead of falling back to the hard-coded default",
              t_con[0]["block"].get("base_url") == global_arb.get("base_url"),
              f"block={t_con[0]['block']!r}")
        check("j4 cap: the synthesis floor follows the per-job block "
              "(max(task cap, that block's max_tokens))",
              t_con[0]["max_tokens"] == 4096,
              f"max_tokens={t_con[0]['max_tokens']!r}")
        check("j5 both merges returned the synthesizer's output",
              r_t == r_a == "merged-final", f"t={r_t!r} a={r_a!r}")


def case_k_retry_stdout() -> None:
    """The hook's stdout is transparent about retries: one "calling" line
    per call (the guided fallback's re-emitted request meta must not double
    it -- the retry line already says why), one explicit line per llm_retry
    meta, and every event still reaching the JSONL trace."""
    reset_globals()
    with tempfile.TemporaryDirectory() as td:
        proj = make_project(Path(td), "proj")
        hook = llm_consensus._trace_hook(proj, "reviewer",
                                     chapter="CHAPTER_0001.md")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            hook({"event": "llm_request", "call_id": "c1", "model": "m1"})
            hook({"event": "llm_retry", "call_id": "c1", "attempt": 1,
                  "kind": "guided_fallback", "error": "HTTP 400: no schemas",
                  "backoff_s": None})
            hook({"event": "llm_request", "call_id": "c1", "model": "m1"})
            hook({"event": "llm_retry", "call_id": "c1", "attempt": 2,
                  "kind": "status", "error": "HTTP 502: bad gateway",
                  "backoff_s": 2})
            hook({"event": "llm_response", "call_id": "c1", "model": "m1",
                  "usage": {"total_tokens": 5}, "error": None})
        out = buf.getvalue()
        check("k1 retry stdout: one calling line despite the re-emitted request",
              out.count("[llm] reviewer: calling m1") == 1
              and "(CHAPTER_0001.md)" in out, f"out={out!r}")
        check("k2 retry stdout: the guided fallback names the failure and the fix",
              "attempt 1 failed (HTTP 400: no schemas) - retrying without "
              "the guided schema (CHAPTER_0001.md)" in out, f"out={out!r}")
        check("k3 retry stdout: a backoff retry announces the wait",
              "attempt 2 failed (HTTP 502: bad gateway) - retrying in 2s "
              "(CHAPTER_0001.md)" in out, f"out={out!r}")
        events = read_log_events(proj)
        check("k4 retry jsonl: every event reaches the trace regardless",
              [e.get("event") for e in events]
              == ["llm_request", "llm_retry", "llm_request", "llm_retry",
                  "llm_response", "llm_call"],
              f"events={[e.get('event') for e in events]}")


def case_l_arbitration_failure_is_the_callers() -> None:
    def fatal_events(proj: Path) -> list[dict]:
        return [{k: v for k, v in e.items() if k not in ("ts", "run_id")}
                for e in read_log_events(proj) if e.get("event") == "fatal"]

    for arbitration in (None, "patch"):
        reset_globals()
        with tempfile.TemporaryDirectory() as td:
            proj = make_project(Path(td), "proj")
            cfg = two_block_cfg(block("c-merge", temperature=0.2))
            fake = FakeChat(fail_models=("m2",))
            extra = {} if arbitration is None else {"arbitration": arbitration}
            exc: Exception | None = None
            with patched_chat(fake), contextlib.redirect_stdout(io.StringIO()):
                try:
                    llm_consensus.chat(proj, cfg, "translator", TASK_PROMPT, **extra)
                except Exception as caught:
                    exc = caught
            events = fatal_events(proj)
            check(f"l1 arbitration={arbitration}: a failed candidate still raises",
                  isinstance(exc, llm_errors.LLMError) and not fake.consensus(),
                  f"exc={exc!r}")
            if arbitration is None:
                check("l2 default: the fatal event is unchanged and says the run stops",
                      events == [{"event": "fatal", "chapter": None,
                                  "where": "consensus", "job": "translator",
                                  "reason": "1/2 candidates failed after their "
                                            "retries - the run stops rather than "
                                            "merging a partial fan-out"}],
                      f"{events}")
            else:
                check("l3 arbitration: the event says the call failed and the caller "
                      "decides, with fatal false",
                      events == [{"event": "fatal", "chapter": None,
                                  "where": "consensus", "job": "translator",
                                  "reason": "1/2 candidates failed after their "
                                            "retries - the patch call fails rather "
                                            "than merging a partial fan-out; its "
                                            "caller decides whether the run stops",
                                  "fatal": False, "arbitration": "patch"}]
                      and "the run stops rather" not in str(events), f"{events}")


def main() -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    case_a_single_block()
    case_b_two_blocks()
    case_c_meta_keys()
    case_d_second_candidate_fails()
    case_e_first_candidate_fails()
    case_f_all_candidates_fail()
    case_g_consensus_call_fails()
    case_h_explicit_consensus_array()
    case_i_unresolved_model_label()
    case_j_per_job_arbitrator()
    case_local_template_wins()
    case_k_retry_stdout()
    case_l_arbitration_failure_is_the_callers()

    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        print("failed checks:")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
