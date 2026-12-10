"""Multi-model consensus: fan a task prompt out to every provider block in a
job's array, then let the consensus provider synthesize the final response.

A job with a single provider block behaves exactly as the pre-consensus
pipeline did -- one client.chat call. Every call is trace-logged by the
_trace_hook below: an llm_call summary on the tier-1 orchestration timeline
(never a body), plus llm_request/llm_retry/llm_response in the calling
chapter's tier-2 bucket, or the project bucket when the call is chapter-less.
A job with two or more blocks runs the same prompt through every model in
parallel; each response becomes a labeled candidate, and one extra call to
the "consensus" job's provider (always exactly one block, enforced by
config._normalize_providers) merges the candidates into the final response
under the same JSON schema the task itself uses, so every downstream
validator treats it exactly like a single-model reply.

The arbitrator is resolved PER JOB by config.consensus_provider: an authored
`providers.consensus_<job>` block wins, otherwise it is the global
`providers.consensus` block. Two fan-out jobs can therefore merge through two
different models, and a project that authors no per-job key merges through the
one global arbitrator exactly as before.

Its PROMPT is per job too: a fanning-out job resolves consensus_<job>.md, so
each job in config.CONSENSUS_JOBS arbitrates on what makes a
candidate better for that job rather than on one shared wording. consensus.md
stays shipped and is reached only for a job that has no consensus_<job>.md in
either layer; the skill ships one for every job in config.CONSENSUS_JOBS, so
none of them reaches it. A project's own consensus_<job>.md wins for its own
job under the same overlay every other prompt uses, and a project's own
consensus.md is bypassed for all of them. _resolve_template carries the
resolution order and its exact fallback condition. A call may name its own
arbitration prompt instead (chat's `arbitration`, e.g. "patch" ->
consensus_patch.md) when one job runs a task in a different output shape; the
arbitrator block is still the job's.

Failure policy: TERMINAL. Every failure — a candidate that exhausted its
retries, or a consensus call that exhausted its retries — stops the run with one
[FAIL] line per failed candidate and a `fatal` event in the orchestration log.
There is no survivor fallback and no `degraded` downgrade, deliberately: a
chapter built from whichever model happened to survive is not the chapter the
project configured, and the old silent path cost the multi-model merge (the
thing the run was configured for) while leaving the output looking translated.
Provider failures the provider itself calls irrecoverable (Z.AI auth, balance,
invalid parameter, quota-exhausted) never reach the retry ladder at all --
client raises LLMFatal on the first response.

A call that names an `arbitration` raises the same way, but the decision is
its caller's: PATCH re-raises a provider refusal or exhaustion (the run stops)
and turns any other failure into an escalation to the full-chapter retry. Its
`fatal` event therefore carries "fatal": false and says the call failed, not
that the run stops.

The synthesis is therefore no longer "an enhancement that can be skipped", which
is what this docstring used to claim.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lib import client, config, project
from lib.logs import logger

_ANNOUNCED: set[tuple[str, int]] = set()

_ACTIVE_FANS = 0

_CONSENSUS_TEMPLATE = "consensus.md"

_JOB_TEMPLATE_PREFIX = "consensus_"


def _resolve_template(project_dir: Path, job: str,
                      arbitration: str | None = None) -> tuple[str, str]:
    """The arbitration template for `job`, and the name it resolved to.

    `arbitration`, when given, replaces `job` in the per-job name: the call
    resolves consensus_<arbitration>.md through the same overlay (project
    first, then shipped) and the same fallback to `consensus.md`. A task one
    job runs in more than one output shape uses it -- PATCH is a translator
    call whose candidates are line patches, which consensus_translator.md
    would disqualify for having no title -- while the arbitrator BLOCK stays
    the job's own (config.consensus_provider).

    Every job that fans out merges its candidates through its OWN prompt --
    consensus_<job>.md -- because what makes one candidate better is different
    for each: a translation is judged on structure and pinned terminology, a
    glossary entry on evidence, a reviewer finding on being grounded in the text
    it reviews.

    The precedence this function implements is `consensus_<job>.md` first and
    `consensus.md` second, where "first" means the per-job name resolves at all:
    both names go through pipeline._load_template, and only a PipelineError --
    neither the project's templates/ nor the skill's assets/templates/ holding
    that name -- falls through to the general one. So the general template is
    reached exactly for a job no per-job template exists for.

    The skill ships consensus_<job>.md for every job in
    config.CONSENSUS_JOBS, so for every one of those jobs the first branch
    resolves and `consensus.md` is never read. The consequence for a project:
    its own customized `consensus.md` is bypassed for all fan-out jobs. A
    project written before the per-job templates existed, which customized only
    `consensus.md`, keeps that file on disk and stops arbitrating through it.
    A project-local `consensus_<job>.md` does win for its own job, under the
    same two-layer overlay every other prompt uses.
    """
    from lib import pipeline

    templates_dir = project.paths(project_dir)["templates"]
    job_name = f"{_JOB_TEMPLATE_PREFIX}{arbitration or job}.md"
    try:
        return pipeline._load_template(templates_dir, job_name), job_name
    except pipeline.PipelineError:
        return pipeline._load_template(templates_dir, _CONSENSUS_TEMPLATE), _CONSENSUS_TEMPLATE


def _model_label(block: dict) -> str:
    """Display label for a provider block: its explicit model id, else the
    endpoint's /models default (best effort -- an unreachable endpoint
    degrades to a placeholder instead of raising; the label is cosmetic)."""
    model = block.get("model")
    if model:
        return str(model)
    try:
        return client.resolve_model(str(block.get("base_url", "")),
                                    headers=client.auth_headers(block),
                                    protocol=block.get("protocol", "openai"))
    except Exception:
        return "(unresolved model)"


def _trace_hook(project_dir: Path, job: str, extra: dict | None = None,
                chapter: str | None = None):
    """meta_hook that trace-logs with a job tag -- the single logging owner
    for every call routed through this module.

    On each llm_request meta it also prints one stdout progress line
    (`[llm] <job>: calling <model> ...`) before the HTTP request blocks --
    the JSONL lines are for the dashboard, this one is for a live viewer of
    the run, which otherwise sees nothing between the stage lines that
    bracket the call. On each llm_retry meta it prints the retry itself
    (`[llm] <job>: attempt N failed (...) - retrying ...`), and the
    re-emitted request meta of a guided-schema fallback prints NOTHING: the
    retry line already says why the request goes out again, so stdout must
    not read as a doubled call. The JSONL keeps every event regardless.

    `chapter` is bound HERE, on the calling (main) thread, before any fan-out
    worker starts; ThreadPoolExecutor does not copy context to workers and does
    not need to, because the value is already a closure constant.

    The hook reads no config and applies no gate: log_event routes every
    line by tier and gates them against the per-project flags it resolved
    itself. That matters twice over -- the lines have DIFFERENT gates
    (llm_call is orchestration, llm_request/llm_retry/llm_response are model
    IO), and reading the caller's cfg here would create a second flag source
    that disagrees with log_event's in any sandbox without a config.json."""
    printed: set = set()

    def hook(meta: dict) -> None:
        detail = chapter or ""
        if extra and "candidate" in extra:
            cand = f"candidate {extra['candidate']}/{extra['candidates']}"
            detail = f"{detail}, {cand}" if detail else cand
        suffix = f" ({detail})" if detail else ""
        event = meta.get("event")
        if event == "llm_request":
            # Progress line before the request blocks: a model call is the
            # pipeline's longest silent wait, and stdout says nothing between
            # the stage lines that bracket it. Same vocabulary as the
            # [consensus] announce; one print, so fan-out threads interleave
            # only line-wise. Deduped on call_id: the guided-schema fallback
            # re-emits the request meta for the SAME call, and its retry
            # line below already says why.
            call_id = meta.get("call_id")
            if call_id and call_id not in printed:
                printed.add(call_id)
                print(f"[llm] {job}: calling {meta.get('model')}{suffix}")
        elif event == "llm_retry":
            backoff = meta.get("backoff_s")
            how = (f"retrying in {backoff}s" if backoff is not None
                   else "retrying without the guided schema")
            print(f"[llm] {job}: attempt {meta.get('attempt')} failed "
                  f"({meta.get('error')}) - {how}{suffix}")
        if event == "llm_response":
            logger.log_event(project_dir, {
                "event": "llm_call", "job": job, "chapter": chapter,
                **(extra or {}),
                "model": meta.get("model"),
                "usage": meta.get("usage"),
                "finish_reason": meta.get("finish_reason"),
                "elapsed_s": meta.get("elapsed_s"),
                "error": meta.get("error"),
            })
        logger.log_event(project_dir, {"job": job, "chapter": chapter,
                                       **(extra or {}), **meta})

    return hook


def _log_fatal(project_dir: Path, chapter: str | None, job: str,
               reason: str, arbitration: str | None = None) -> None:
    """Record a terminal consensus failure in the orchestration log.

    Tier 1, not tier 2: this is a pipeline event about the run, not the
    pipeline's reading of one model output. logger.log_event already swallows
    its own failures (`logger.py:326`), so it cannot break the path that is
    about to raise.

    With `arbitration` set the failure is the CALLER's to judge, so the same
    event also carries "fatal": false and the arbitration name; without it
    the event is unchanged.
    """
    extra = ({"fatal": False, "arbitration": arbitration}
             if arbitration is not None else {})
    logger.log_event(project_dir, {
        "event": "fatal", "chapter": chapter, "where": "consensus",
        "job": job, "reason": reason, **extra,
    })


def chat(project_dir: Path, cfg: dict, job: str, prompt: str,
         json_schema: dict | None = None,
         max_tokens: int | None = None,
         chapter: str | None = None,
         arbitration: str | None = None) -> str:
    """client.chat for a job, with multi-model fan-out and consensus merging.

    `arbitration`, when given, picks the merge PROMPT
    (consensus_<arbitration>.md, see _resolve_template) and adds an
    "arbitration" field to every trace and ledger line this call writes;
    the fan-out and the arbitrator block are unchanged. None -- the default
    -- leaves the call byte-identical to one that never passed it.

    `chapter` is the calling chapter's file stem, or None for a chapter-less
    job (profile, the review passes); it decides which tier-2 bucket the model
    exchange lands in and is threaded explicitly so the logger never has to
    infer it.

    Single-block job: one call, meta tagged {"job": job} -- byte-identical
    trace lines to the old pipeline._chat. Multi-block job: one parallel
    call per block (meta tagged {"job": job, "candidate": i, "candidates":
    n}, i 1-based), then one consensus-provider call over the original
    prompt plus all surviving candidates (meta tagged {"job": "consensus",
    "consensus_for": job}). The consensus call reuses the task's json_schema
    and never caps below either the task's explicit max_tokens or the
    consensus block's own max_tokens -- it is the one call site that passes
    enforce_ceiling=False to client.chat, so the ceiling clamp that bounds
    every other call cannot silently shrink a merge below what the surviving
    candidates need.

    Which arbitrator runs is `config.consensus_provider(cfg, job)`: the job's
    own `providers.consensus_<job>` block when authored, else the global
    `providers.consensus`. Everything below that point -- the max_tokens floor,
    the `max_tokens_limit` clamp, the trace tags, the terminal failure policy --
    reads the block that function returns, so it all follows the per-job choice
    with no special casing. The trace tags are deliberately UNCHANGED
    (`job="consensus"`, `consensus_for=<task>`): the dashboard groups on
    `consensus_for` and prints the arbitrator's own model as the column header,
    so the routing is already visible in the ledger.

    The fan-out candidates themselves ARE clamped by client.chat to their own
    block's cap, so a task cap above a block's limit can never raise that
    block past what its provider accepts.

    enforce_ceiling=False raises the FLOOR, never removes the ceiling. A block
    that declares `max_tokens_limit` -- its provider's hard rejection
    threshold, distinct from the budget it asks for -- is still clamped to it
    by client._resolve_cap, because that limit is not negotiable and no merge
    is worth an HTTP 400. Without it, a consensus block set to its provider's
    real limit under a larger task cap was sent the task cap and the merge
    silently degraded to the first candidate.
    """
    blocks = config.provider_list(cfg, job)
    # One policy for the whole fan-out: the candidates and the arbitrator
    # share the project's retry budget/backoff, so a rate-limited provider is
    # waited out consistently instead of each call inventing its own ladder.
    policy = config.retry_policy(cfg)
    tagged = {"arbitration": arbitration} if arbitration is not None else {}
    if len(blocks) == 1:
        return client.chat(blocks[0], prompt, json_schema=json_schema,
                           max_tokens=max_tokens,
                           meta_hook=_trace_hook(project_dir, job,
                                                 tagged or None,
                                                 chapter=chapter),
                           retry=policy)

    n = len(blocks)
    if (job, n) not in _ANNOUNCED:
        _ANNOUNCED.add((job, n))
        print(f"[consensus] {job}: {n} model(s) - merging results "
              "via the consensus provider")

    global _ACTIVE_FANS
    _ACTIVE_FANS += 1
    outcomes: list[str | None] = [None] * n
    errors: list[Exception | None] = [None] * n
    pool = ThreadPoolExecutor(max_workers=n)
    try:
        futures = [
            pool.submit(client.chat, block, prompt,
                        json_schema=json_schema, max_tokens=max_tokens,
                        meta_hook=_trace_hook(project_dir, job,
                                              {"candidate": i, "candidates": n,
                                               **tagged},
                                              chapter),
                        retry=policy)
            for i, block in enumerate(blocks, start=1)
        ]
        for i, future in enumerate(futures):
            try:
                outcomes[i] = future.result()
            except Exception as exc:
                errors[i] = exc
    except KeyboardInterrupt:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
    _ACTIVE_FANS -= 1

    survivors = [(i, outcomes[i - 1]) for i in range(1, n + 1)
                 if outcomes[i - 1] is not None]
    failures = [(i, errors[i - 1]) for i in range(1, n + 1)
                if errors[i - 1] is not None]
    if failures:
        for i, exc in failures:
            print(f"[FAIL] consensus: {job} candidate {i}/{n} "
                  f"({_model_label(blocks[i - 1])}) failed: "
                  f"{type(exc).__name__}: {exc}")
        if arbitration is None:
            _log_fatal(project_dir, chapter, job,
                       f"{len(failures)}/{n} candidates failed after their retries "
                       f"- the run stops rather than merging a partial fan-out")
        else:
            _log_fatal(project_dir, chapter, job,
                       f"{len(failures)}/{n} candidates failed after their retries "
                       f"- the {arbitration} call fails rather than merging a "
                       f"partial fan-out; its caller decides whether the run stops",
                       arbitration)
        # Raise the most actionable failure: a permanent provider refusal must
        # win over a resumable exhaustion, and exhaustion must win over a plain
        # content error. Otherwise failures[0] can mask the signal the caller
        # needs to decide between "stop forever" (exit 3) and "resume later"
        # (exit 4). The failure set is still terminal either way -- there is no
        # survivor fallback.
        for failure_type in (client.LLMFatal, client.LLMExhausted):
            preferred = next(
                (exc for _, exc in failures if isinstance(exc, failure_type)), None)
            if preferred is not None:
                raise preferred
        raise failures[0][1]

    from lib import pipeline
    cblock = config.consensus_provider(cfg, job)
    sections = [
        f"### Candidate {i} (model: {_model_label(blocks[i - 1])})\n\n{text}"
        for i, text in survivors
    ]
    template, template_name = _resolve_template(project_dir, job, arbitration)
    c_prompt = pipeline.fill(
        template,
        {"task_prompt": prompt,
         "candidates_section": "\n\n".join(sections)},
        template_name)
    c_max = max(max_tokens or 0, int(cblock.get("max_tokens") or 0)) or None
    return client.chat(
        cblock, c_prompt, json_schema=json_schema, max_tokens=c_max,
        enforce_ceiling=False,
        meta_hook=_trace_hook(project_dir, "consensus",
                              {"consensus_for": job, **tagged}, chapter),
        retry=policy)
