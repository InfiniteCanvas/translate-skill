"""Configuration loading/saving and per-job LLM provider settings.

A config resolves in three layers, lowest precedence first: DEFAULTS /
PROVIDER_DEFAULTS (layer 0, this module), the skill's config.local.json
(layer 1, located through SKILL_ROOT), and the project's own config.json
(layer 2). load_config() composes them at READ time and never writes layer 0
or layer 1 into layer 2, so a project's config.json holds only the keys a
human put there.

Two module constants exist for that layering. SKILL_ROOT is the skill package
directory, which is where config.local.json lives -- lib modules reach the
overlay through it without the CLI having to pass anything. RETIRED_BASE_URL
is the private LAN address PROVIDER_DEFAULTS used to ship as a fallback; no
code resolves it any more, and it is kept only so migration v016 can
recognize the value in an existing project's config.json and strip it."""

import json
from pathlib import Path

PROVIDER_JOBS = ("translator", "glossary", "reviewer", "annotator", "recap", "profile", "verify", "characters", "consensus")

CONSENSUS_PREFIX = "consensus_"
CONSENSUS_JOBS = tuple(j for j in PROVIDER_JOBS if j != "consensus")

JOB_INHERITANCE = {"characters": "glossary"}
ARBITRATOR_INHERITANCE = {"characters": "glossary"}

PROTOCOLS = ("openai", "anthropic")

DEFAULTS: dict = {
    "seed_min_count": 3,
    "min_term_occurrences": 3,
    "min_term_coverage": 0.25,
    "fuzzy_max_distance": 2,
    "tn_gap_chapters": 10,
    "tn_keep_low_confidence": False,
    "max_attempts": 3,
    "contextual_glossary_cap": 200,
    "contextual_characters_cap": 30,
    "characters_enabled": True,
    "max_character_updates": 15,
    "context_prev_chapters": 1,
    "context_next_chapters": 1,
    "max_new_terms_per_chapter": 15,
    "max_notes_per_chapter": 10,
    "translate_max_output_tokens": 65536,
    "style_sample_chapters": 4,
    "style_sample_chars": 12000,
    "log_orchestration": True,
    "log_llm": True,
    "log_prompt_bodies": True,
    "log_llm_keep_runs": 10,
    "log_chapter_keep_runs": 3,
    "auto_build_epub": True,
    "glossary_auto_cleanup": True,
    "glossary_overbind_autofix": True,
    "git_commits": True,
    "review_batch_size": 40,
    "review_report_path": "review-report.md",
    # Completeness: how many chapters the source says the book has, when the
    # project carries no table of contents of its own (None = nobody has
    # said, and no shortfall can be measured); and the fraction of the
    # book's median chapter length below which a chapter is reported as
    # suspiciously short. See lib/project.py's completeness_report.
    "expected_chapters": None,
    "completeness_outlier_ratio": 0.3,
    # The refusal tier of the speech check stops the run when it fires on
    # more than this fraction of a chapter's paragraphs - a check that
    # fires on everything is misfiring, and re-translating the book would
    # burn the quota and deliver nothing. The floor is 3 refusals, so a
    # short chapter is never stopped by one legitimate firing. 0 = off.
    "refusal_rate_bound": 0.05,
    "patch_max_fraction": 0.15,
    "patch_max_lines": 8,
    "patch_context_window": 3,
    "patch_max_attempts": 2,
    # Per-call transport retry policy (the llm package's ladder). Structured as a
    # nested object so a project or the local overlay can tune one knob
    # without restating the rest; see retry_policy() for the resolved shape
    # and the validation contract.
    "retry": {
        "max_attempts": 4,
        "backoff_seconds": [5, 30, 120],
        "max_wait_seconds": 300,
        "jitter": 0.25,
        "respect_retry_after": True,
    },
}

SKILL_ROOT = Path(__file__).resolve().parent.parent.parent

DEFAULT_MAX_TOKENS = 65536

RETIRED_BASE_URL = "http://100.85.218.125:8888/v1"

LOCAL_CONFIG_NAME = "config.local.json"

LOCAL_CONFIG_FORBIDDEN = ("version",)

PROVIDER_DEFAULTS: dict[str, dict] = {
    "translator": {"model": None, "temperature": 0.7, "top_p": 1.0, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "glossary": {"model": None, "temperature": 0.2, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "characters": {"model": None, "temperature": 0.2, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "reviewer": {"model": None, "temperature": 0.0, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "annotator": {"model": None, "temperature": 0.2, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "recap": {"model": None, "temperature": 0.2, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "profile": {"model": None, "temperature": 0.3, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "verify": {"model": None, "temperature": 0.0, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
    "consensus": {"model": None, "temperature": 0.2, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False},
}


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge override onto base, returning new dicts."""
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _provider_blocks(providers: dict, job: str) -> list[dict] | None:
    """A job's authored providers value as a list of blocks, or None when the
    job is absent. A bare dict is the legacy single-block shape and wraps into
    a one-element list; an array is the multi-model shape. The three
    ValueError texts are contractual (mirrored in references/file-formats.md
    and asserted verbatim by the tests)."""
    value = providers.get(job)
    if value is None:
        return None
    if isinstance(value, dict):
        return [value]
    if not isinstance(value, list):
        raise ValueError(
            f"providers.{job} must be a provider block (object) or an array of blocks")
    if not value:
        raise ValueError(f"providers.{job} must not be an empty array")
    for i, element in enumerate(value):
        if not isinstance(element, dict):
            raise ValueError(f"providers.{job}[{i}] must be an object")
    return value


def _with_defaults(job: str, element: dict) -> dict:
    """One provider block with PROVIDER_DEFAULTS[job] filling the keys the
    block does not set (authored keys win -- per-key override semantics)."""
    merged = dict(PROVIDER_DEFAULTS[job])
    merged.update(element)
    return merged


def _check_protocol(job: str, element: dict, index: int) -> None:
    """Refuse a block whose `protocol` is present but not a wire protocol this
    client speaks. Absent (and PROVIDER_DEFAULTS never set one) means the
    "openai" default, so existing configs load unchanged; anything present
    must be exact -- a typo'd protocol would otherwise load cleanly and only
    fail per call, far from the config that caused it (the base_url
    fail-fast posture). The ValueError text is contractual (mirrored in
    references/file-formats.md and asserted verbatim by the tests); the
    client-side dispatch LLMError remains the backstop for hand-built cfgs
    that never pass through here. A PRESENT null is refused like any other
    invalid value -- it survives the defaults fold and would otherwise die
    per call at the client dispatch, far from the config that caused it."""
    if "protocol" not in element:
        return
    if element["protocol"] in PROTOCOLS:
        return
    raise ValueError(
        f"providers.{job}[{index}] protocol must be \"openai\" or \"anthropic\"")


def _normalize_per_job_consensus(providers: dict, normalized: dict) -> None:
    """Validate and shape-normalize every authored `consensus_<job>` key into
    `normalized`, WITHOUT pre-filling its keys.

    Shape (dict -> one-element list, exactly one block) is normalized here for a
    reason beyond hygiene: the run_start event snapshots `provider_jobs` by
    filtering `isinstance(blocks, list)` (commands/support.py), so a bare-dict
    `consensus_translator` would silently drop out of the run ledger -- and the
    run ledger is where an operator reads which model arbitrated the translator.

    The keys are deliberately NOT filled. consensus_provider() layers the
    defaults at READ time instead, because the test suite -- and any in-process
    caller -- hands llm.consensus.chat a hand-built cfg that never passed through
    load_config. Resolving at read time keeps one cfg resolving identically
    however it was built; pre-filling here would make the two worlds disagree.

    Mutates `normalized`; returns nothing.
    """
    for key in providers:
        if not key.startswith(CONSENSUS_PREFIX):
            continue
        job = key[len(CONSENSUS_PREFIX):]
        if job not in CONSENSUS_JOBS:
            raise ValueError(
                f"providers.{key} names no job: expected "
                f"{CONSENSUS_PREFIX}<job> where <job> is one of "
                f"{', '.join(CONSENSUS_JOBS)}")
        blocks = _provider_blocks(providers, key)
        if blocks is None:
            continue
        if len(blocks) > 1:
            raise ValueError(
                f"providers.{key} must list exactly one model (got {len(blocks)})")
        _check_protocol(key, blocks[0], 0)
        normalized[key] = blocks


def _normalize_providers(providers: dict, require_base_url: bool = True) -> dict:
    """Guarantee every job in PROVIDER_JOBS exists as a LIST of provider
    blocks with every default key filled.

    providers.<job> is now an array of blocks -- the consensus fan-out
    (lib/llm/consensus.py) runs one model per block. A bare dict is the legacy
    single-block shape and normalizes to a one-element list, so
    pre-consensus config.json files load unchanged. A missing non-translator
    job inherits the translator's whole list (except `characters`, which
    inherits the GLOSSARY job's blocks, falling back to the translator only
    when glossary is unauthored too), but only its authored keys:
    each element merges onto PROVIDER_DEFAULTS[job], so a single-model
    project keeps every job on its model while each job's own sampling
    defaults (temperature et al.) still apply. The consensus job never
    inherits the array -- it synthesizes ONE final response, so when absent
    it inherits only the translator's FIRST block: that block's authored
    keys win (base_url/model/auth from the project's endpoint, and its
    temperature if it sets one), with the consensus defaults (temperature
    0.2) filling only what it leaves unset -- deliberately not an endpoint of
    its own, since layer 0 ships none. An explicitly authored consensus array
    with more than one block is rejected; inherited consensus is always
    exactly one block, so legacy configs can never trip that check.
    An authored `consensus_<job>` key (a per-job arbitrator -- see
    CONSENSUS_PREFIX) is shape-normalized by _normalize_per_job_consensus and
    left otherwise alone: it inherits nothing here, so an ABSENT key resolves
    to the global arbitrator at read time via consensus_provider. Unknown extra
    jobs pass through untouched.
    """
    translator = _provider_blocks(providers, "translator")
    normalized: dict[str, list[dict]] = {}
    for job in PROVIDER_JOBS:
        if job == "translator":
            authored = translator
        else:
            authored = _provider_blocks(providers, job)
            if authored is None:
                if job == "consensus":
                    authored = [translator[0]] if translator else None
                elif job in JOB_INHERITANCE:
                    authored = _provider_blocks(providers, JOB_INHERITANCE[job])
                    if authored is None:
                        authored = translator
                else:
                    authored = translator
        if authored is None:
            normalized[job] = [_with_defaults(job, {})]
            continue
        if job == "consensus" and len(authored) > 1:
            raise ValueError(
                f"providers.consensus must list exactly one model (got {len(authored)})")
        for i, element in enumerate(authored):
            _check_protocol(job, element, i)
        normalized[job] = [_with_defaults(job, element) for element in authored]
    _require_consensus_when_fanning_out(providers, normalized)
    _normalize_per_job_consensus(providers, normalized)
    if require_base_url:
        _require_base_url(normalized)
    for key, value in providers.items():
        if key not in normalized:
            normalized[key] = value
    return normalized


def _require_consensus_when_fanning_out(providers: dict,
                                        normalized: dict) -> None:
    """Refuse a config that fans out without authoring `providers.consensus`.

    A multi-block job merges its candidates through ONE arbitrator call, so the
    job that decides the final translation has to be chosen, not inferred. When
    `consensus` is unauthored the fallback is derived from
    `providers.translator[0]` (see the branch above), which quietly sends every
    merge -- to translator[0]'s endpoint, with its model, temperature,
    max_tokens, max_tokens_limit and extra_body -- and, in a translator array
    of two or more, that is a model judging the very candidates it is being
    handed. Inference must not decide where a paid merge call goes.

    Scoped to fan-out only. With every job at a single block nothing merges, so
    the fallback is never reached and the config loads unchanged -- a `consensus`
    key is required exactly when one is needed, and not before.

    Authorship is read from the RAW `providers`, never from `normalized`: the
    loop above materializes `consensus` for every config, so the normalized dict
    cannot distinguish "you wrote this" from "I filled this in for you". The
    fan-out set IS read from `normalized`: the message names every
    CONSENSUS_JOBS member THAT FANS OUT. Omitted jobs inherit the
    translator's whole array, except `characters`, which follows glossary's
    width -- so a two-block translator with a single-block glossary leaves
    characters single-block, and it is named only when glossary fans out.

    Mutates nothing; raises ValueError, which load_config already surfaces as
    `[FAIL] cannot read config.json: ...` (exit 2) -- so this both refuses the
    run and leaves the no-lockout repair path open: an overlay that ADDS
    `consensus` composes into a valid config, which is the only way the refusal
    is escapable without hand-editing the project.
    """
    if "consensus" in providers:
        return
    fanned = sorted(job for job in CONSENSUS_JOBS
                    if len(normalized.get(job) or ()) > 1)
    if not fanned:
        return
    raise ValueError(
        f"providers.consensus is required because {len(fanned)} job(s) fan out "
        f"to more than one model ({', '.join(fanned)}) and no consensus "
        f"provider is set. Add providers.consensus explicitly, or give those "
        f"jobs a single provider block.")


def _require_base_url(normalized: dict[str, list[dict]]) -> None:
    """Refuse a config whose resolved provider blocks leave an endpoint
    unresolved, naming the offending job and block.

    Layer 0 ships no `base_url` -- the private LAN address it used to ship was
    one machine's endpoint, and a config that omitted the key inherited it
    silently and failed at the first call instead of at load. Every block must
    therefore resolve a non-empty endpoint from layer 1 (config.local.json) or
    layer 2 (the project), and a config that resolves none is refused here with
    the job named, where the message can still be acted on.

    Blocks run through here are post-inheritance, so a job left unconfigured
    inherits the translator's endpoint and passes; only a config with no
    endpoint anywhere fails. A per-job `consensus_<job>` arbitrator is NOT
    checked here: those blocks are stored without defaults by design and are
    resolved at read time by consensus_provider, which layers them onto the
    already-validated global `consensus` block and so always inherits an
    endpoint.

    Raises ValueError, which load_config surfaces to the CLI as
    `[FAIL] cannot read config.json: ...` (exit 2)."""
    for job in PROVIDER_JOBS:
        for index, block in enumerate(normalized.get(job) or ()):
            if str(block.get("base_url") or "").strip():
                continue
            suffix = f"[{index}]" if len(normalized[job]) > 1 else ""
            raise ValueError(
                f"providers.{job}{suffix} resolves no base_url: set it in the "
                f"project's config.json or in the skill's {LOCAL_CONFIG_NAME}")


def _retry_number(name: str, value: object, minimum: float,
                  maximum: float | None = None) -> float:
    """One numeric retry knob, validated. bool is rejected explicitly: JSON
    true/false in a numeric key is always a mistake, and Python's bool is an
    int subclass, so `isinstance(True, int)` would otherwise let it through."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"retry.{name} must be a number (got {value!r})")
    if value < minimum:
        raise ValueError(f"retry.{name} must be >= {minimum} (got {value!r})")
    if maximum is not None and value > maximum:
        raise ValueError(f"retry.{name} must be <= {maximum} (got {value!r})")
    return value


def _check_retry(raw: object) -> None:
    """Validate an authored `retry` block (layer 1 or 2), naming the knob.

    Unknown keys are tolerated (forward compatibility, and the same posture as
    the other top-level keys), but every KNOWN key must have the documented
    type and range: a malformed retry policy would otherwise surface only as a
    strange wait or a silently ignored cap deep inside a provider call, after
    the run has already spent quota. Raises ValueError, which load_config
    surfaces as `[FAIL] cannot read config.json: ...` (exit 2).
    """
    if not isinstance(raw, dict):
        raise ValueError("retry must be a JSON object")
    if "max_attempts" in raw:
        attempts = _retry_number("max_attempts", raw["max_attempts"], 1, 10)
        if attempts != int(attempts):
            raise ValueError(f"retry.max_attempts must be an integer (got {raw['max_attempts']!r})")
    if "backoff_seconds" in raw:
        backoff = raw["backoff_seconds"]
        if not isinstance(backoff, list) or not backoff:
            raise ValueError("retry.backoff_seconds must be a non-empty array of seconds")
        for index, wait in enumerate(backoff):
            _retry_number(f"backoff_seconds[{index}]", wait, 0)
    if "max_wait_seconds" in raw:
        _retry_number("max_wait_seconds", raw["max_wait_seconds"], 0)
    if "jitter" in raw:
        _retry_number("jitter", raw["jitter"], 0, 1)
    if "respect_retry_after" in raw and not isinstance(raw["respect_retry_after"], bool):
        raise ValueError(
            f"retry.respect_retry_after must be true or false (got {raw['respect_retry_after']!r})")


def retry_policy(cfg: dict) -> dict:
    """The resolved per-call retry policy: DEFAULTS["retry"] overlaid with the
    composed `cfg["retry"]`, validated.

    A project (layer 2) or the machine overlay (layer 1) may author any subset
    of the knobs; absent knobs keep the layer-0 value, exactly like every
    other config key. Hand-built cfg dicts in tests (which never pass through
    load_config) get the defaults unless they author a `retry` block, so
    llm.core.chat's behavior with no config is the documented default and needs
    no special-casing.

    Semantics of the resolved keys:

    - max_attempts: total wire attempts for one model call (including the
      first). Exhaustion raises LLMExhausted after this many.
    - backoff_seconds: waits between attempts; the last value repeats when
      there are more failures than entries.
    - max_wait_seconds: the longest single in-run wait this process will
      honor. A provider hint above this aborts immediately with LLMExhausted
      (and the hint in the message) instead of sleeping; the orchestrator can
      resume later.
    - jitter: +/- fraction applied to a computed backoff when the provider
      gave no hint. A hint is authoritative and never jittered.
    - respect_retry_after: honor Retry-After / X-RateLimit-Reset headers.
    """
    authored = cfg.get("retry") if isinstance(cfg, dict) else None
    if authored is not None:
        _check_retry(authored)
    policy = dict(DEFAULTS["retry"])
    policy["backoff_seconds"] = list(policy["backoff_seconds"])
    if isinstance(authored, dict):
        policy.update(authored)
    return policy


def _layer_base() -> dict:
    """Layer 0 as a fresh dict: DEFAULTS, and nothing else.

    `providers` is deliberately absent rather than pre-seeded with
    PROVIDER_DEFAULTS. The two are applied at the same place by different
    rules: PROVIDER_DEFAULTS fills the keys one block leaves unset
    (_with_defaults), while the block a job gets when it is named in NO layer
    is the translator's own list -- an inheritance decision that only exists
    before normalization. Pre-seeding layer 0 would make every job present at
    merge time, and _normalize_providers could then never tell "this job was
    authored nowhere" from "this job was authored as a block", so an unconfigured
    job would resolve to bare sampling defaults instead of inheriting the
    project's endpoint."""
    return dict(DEFAULTS)


def resolve_config(user: dict, overlay: dict | None,
                   require_base_url: bool = True) -> dict:
    """Compose layers 0, an overlay and an IN-MEMORY project layer, and return
    the resolved config -- the body of load_config with the disk read lifted out.

    load_config is exactly this plus reading <project_dir>/config.json, so the
    two can never disagree about how the layers compose: cmd_init validates the
    config it is ABOUT to write through here, before a single file exists, and
    then writes the same bytes the validation resolved. `overlay` is the already
    parsed layer 1 (None for a machine that has none), never re-read here.

    `user` must be the project layer as a dict (a JSON object); anything else
    raises ValueError, as the on-disk read does. require_base_url=False skips
    _require_base_url ONLY, leaving every other guard (block shape, the
    fan-out consensus requirement) in force -- see load_config for who needs
    that and why.
    """
    if not isinstance(user, dict):
        raise ValueError("the project config layer must be a JSON object")
    cfg = merge_overlay(_layer_base(), overlay or {})
    cfg = merge_overlay(cfg, user)
    providers = cfg.get("providers")
    cfg["providers"] = _normalize_providers(
        providers if isinstance(providers, dict) else {}, require_base_url)
    # Validate and materialize the retry policy here, where every other config
    # guard runs: a malformed block must fail at load (exit 2) instead of
    # surfacing mid-run as an ignored cap or a strange sleep.
    cfg["retry"] = retry_policy(cfg)
    return cfg


def load_config(project_dir: Path, skill_root: Path | None = None,
                require_base_url: bool = True) -> dict:
    """Compose the project's config.json over config.local.json over DEFAULTS
    and guarantee cfg["providers"] contains every job in PROVIDER_JOBS.

    Three layers, lowest precedence first: DEFAULTS/PROVIDER_DEFAULTS (layer 0),
    the skill's config.local.json (layer 1) and this project's config.json
    (layer 2). Each layer is applied onto the one below it through
    merge_overlay, so a higher layer overwrites a lower one key-wise and the
    project's own keys always win. The composition happens here, at READ time:
    nothing below layer 2 is ever written to disk, which is what lets an edit
    to config.local.json change every project's behaviour immediately.

    skill_root is the skill package directory that holds config.local.json;
    pass None for a config that must not see layer 1 at all. Every CLI command
    passes SKILL_ROOT (migrations do not: a migration must never fold layer 1
    into a project file).

    require_base_url=False drops the endpoint requirement and nothing else.
    Its one caller is the migration path, where the requirement is the thing
    being repaired rather than a precondition for working: v016 strips the
    retired endpoint out of a project and may leave it with none, and an older
    project may legitimately keep its endpoint in layer 1 alone -- which
    materialize_config cannot see, because a migration reads layers 0 and 2
    only. Requiring an endpoint there would make `migrate` -- the documented way
    to repair exactly that state -- the one command that cannot run in it.

    Raises FileNotFoundError with a clear message if config.json is absent,
    and ValueError for a malformed file or (unless the caller opts out) a
    config that resolves no endpoint.
    """
    cfg_path = Path(project_dir) / "config.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(
            f"config.json not found in project directory '{project_dir}' (expected at {cfg_path})"
        )
    user = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    if not isinstance(user, dict):
        raise ValueError(f"{cfg_path} must contain a JSON object")
    overlay = load_local_config(skill_root) if skill_root is not None else None
    return resolve_config(user, overlay, require_base_url)


def save_config(project_dir: Path, cfg: dict) -> None:
    """Write cfg to <project_dir>/config.json as pretty UTF-8 JSON."""
    cfg_path = Path(project_dir) / "config.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")


def local_config_path(skill_root: Path) -> Path:
    """Where the skill looks for the optional overlay: config.local.json
    directly under the skill root (the novel-translator/ package dir)."""
    return Path(skill_root) / LOCAL_CONFIG_NAME


def load_local_config(skill_root: Path) -> dict | None:
    """Read the skill-level overlay, or None when it does not exist.

    An ABSENT file is the normal case (the overlay is optional) and returns
    None rather than raising, so callers treat it as a silent no-op. A file
    that exists but cannot be read or parsed raises ValueError: silently
    ignoring a malformed overlay would drop the user's endpoint and send the
    next translate at a different model, which is far worse than a clear
    failure. The `version` key is rejected here rather than silently dropped
    (see LOCAL_CONFIG_FORBIDDEN)."""
    path = local_config_path(skill_root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a JSON object")
    if "providers" in raw and not isinstance(raw["providers"], dict):
        raise ValueError(f"{path}: 'providers' must be a JSON object")
    forbidden = [key for key in LOCAL_CONFIG_FORBIDDEN if key in raw]
    if forbidden:
        raise ValueError(
            f"{path} must not contain {', '.join(forbidden)}: the project "
            "version stamp belongs to init/migrate")
    return raw


def merge_overlay(base: dict, overlay: dict) -> dict:
    """Deep-merge the overlay ONTO base, overlay values winning.

    Generalized from "project <- overlay" to one step of the layering chain,
    "layer N <- layer N-1", and applied once per adjacent pair: load_config
    runs base=layer 0, overlay=layer 1 and then base=that result, overlay=layer
    2. Each pair composes the same way, so a key a layer never mentions keeps
    the value the layer below resolved.

    Keys the overlay does not mention survive -- which is the whole point:
    source_lang/target_lang, the version stamp and every threshold the user
    set stay put while their endpoint, model and auth are replaced from the
    layer above.

    Lists are replaced wholesale, never merged element-wise. providers.<job>
    is an array of blocks (the consensus fan-out), and splicing two arrays
    index-by-index would produce a Frankenstein of both machines' models with
    no way to tell which block came from where; a higher layer naming a job as
    an ARRAY therefore takes the job over completely.

    The one deliberate exception is a providers job given as a single block
    object (the legacy shape, e.g. {"model": "x"}): that merges key-wise into
    EVERY block the base already has. Replacing the array outright here would
    drop the lower layer's base_url and auth for the job, and -- now that layer
    0 ships no endpoint of its own -- a partial overlay could leave the job
    with no endpoint at all. A partial overlay must never quietly un-point a
    working provider.

    That rule composes across three layers exactly as it does across two, and
    the result is intended rather than accidental: with layer 0's translator
    replaced by the local overlay's [A, B] and the project naming only
    {"model": "m"}, the composed translator is [{A, model}, {B, model}] -- the
    project's single block spread across BOTH of the overlay's blocks. It is
    what "a partial config changes the model everywhere" means, and it is the
    case tests/test_provider_arrays.py pins.
    """
    merged = _deep_merge(base, overlay)
    base_providers = base.get("providers") if isinstance(base, dict) else None
    over_providers = overlay.get("providers") if isinstance(overlay, dict) else None
    if isinstance(base_providers, dict) and isinstance(over_providers, dict):
        for job, over_block in over_providers.items():
            project_blocks = base_providers.get(job)
            if not isinstance(over_block, dict) or not isinstance(project_blocks, list):
                continue
            merged["providers"][job] = [_deep_merge(block, over_block)
                                        if isinstance(block, dict) else block
                                        for block in project_blocks]
    return merged


def inline_api_keys(overlay: dict) -> list[str]:
    """Dotted paths of every inline api_key in the overlay.

    An inline key is a credential written to disk in a file the skill git
    IGNORES, and the read-time layering keeps it there: `init` and
    `sync-config` both only WARN about one, and copy it nowhere, so it cannot
    reach a project repo at all. Callers still warn, because the key sits in
    plaintext on disk and `api_key_env` keeps it out of every file."""
    found: list[str] = []

    def walk(prefix: str, node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                child = f"{prefix}.{key}" if prefix else str(key)
                if key == "api_key" and value:
                    found.append(child)
                else:
                    walk(child, value)
        elif isinstance(node, list):
            for index, element in enumerate(node):
                walk(f"{prefix}[{index}]", element)

    walk("", overlay)
    return sorted(found)


def provider(cfg: dict, job: str) -> dict:
    """Return the job's FIRST provider block from a loaded config: the block
    single-model callers always used, and the one block the exactly-one
    consensus job resolves to."""
    return provider_list(cfg, job)[0]


def provider_list(cfg: dict, job: str) -> list:
    """Return the job's provider blocks (>= 1 after load_config
    normalization): one block per model -- what the consensus fan-out
    iterates.

    Dict-tolerant at read time: cfg["providers"][job] may still be a bare
    dict -- hand-built cfg dicts in tests never pass through load_config's
    normalizer, so a dict is wrapped into [dict] on the fly to keep them
    working."""
    blocks = cfg["providers"][job]
    return [blocks] if isinstance(blocks, dict) else blocks


def consensus_provider(cfg: dict, job: str) -> dict:
    """The single arbitrator that merges `job`'s fan-out candidates.

    Three layers, bottom-up, each filling only the keys the layer above left
    unset -- the same per-key semantics as _with_defaults:

        PROVIDER_DEFAULTS["consensus"]
        <- the resolved providers.consensus block (the global arbitrator)
        <- the authored providers.consensus_<job> block

    When `consensus_<job>` is absent the global block is returned UNCHANGED --
    the same dict object, not a copy -- which is what makes a project that
    authors no per-job arbitrator behave exactly as it did before this existed
    (tests/test_consensus.py case (b2) asserts that identity).

    Why the layer is the RESOLVED global and not PROVIDER_DEFAULTS: a user who
    writes {"model": "big-arbiter"} and nothing else must keep their working
    base_url and auth. Filling from the defaults instead would silently re-point
    the merge at an endpoint of the defaults' choosing -- layer 0 ships none,
    so the merge would aim wherever the global block points, which is exactly
    the failure merge_overlay exists to prevent ("a partial overlay must never
    quietly un-point a working provider").

    Resolved at READ time rather than in _normalize_providers, because the test
    suite and any in-process caller hand llm.consensus.chat a hand-built cfg that
    never passed through load_config; resolving here keeps one cfg resolving
    identically however it was built. That is also why the normalizer stores
    `consensus_<job>` WITHOUT pre-filled keys.

    The optional key is read through _provider_blocks rather than
    provider_list so a malformed value raises the same contractual ValueError
    the other provider keys raise, with this key's own name in the message,
    instead of failing later as an IndexError. A cfg with no `consensus` key at
    all raises KeyError from provider() exactly as before: load_config
    guarantees the key, so that is reachable only from a hand-built cfg, where
    falling back to the defaults would strip the global block's endpoint and
    aim the merge nowhere instead of failing loudly.
    """
    blocks = _provider_blocks(cfg["providers"], CONSENSUS_PREFIX + job)
    if not blocks:
        if job in ARBITRATOR_INHERITANCE:
            return consensus_provider(cfg, ARBITRATOR_INHERITANCE[job])
        return provider(cfg, "consensus")
    merged = dict(PROVIDER_DEFAULTS["consensus"])
    merged.update(provider(cfg, "consensus"))
    merged.update(blocks[0])
    return merged


def block_cap(block: dict) -> int:
    """The largest output this provider block can actually return.

    `max_tokens` is what the block ASKS for; `max_tokens_limit` -- when
    authored -- is what its provider will ACCEPT. The effective cap is the
    smaller, and it is the single source of truth for every reader: what
    llm.core.chat sends (including the consensus synthesis, whose floor is set
    elsewhere), and what pipeline packs a chapter into.

    The two keys exist because `max_tokens` alone cannot express both. A
    consensus block set to 65536 may be deliberately under-provisioned to
    merge much larger candidates (llm.consensus.chat raises it with max()), or it
    may be the provider's real rejection threshold (Z.AI refuses anything
    above 131072). Same number, opposite intent, and only the second may not
    be exceeded. Absent the limit this is exactly `max_tokens`, so no existing
    project changes.

    `max_tokens_limit` is NOT schema-validated -- same as `max_tokens`, per
    references/file-formats.md -- so a non-numeric value raises the same
    ValueError from int() that a non-numeric `max_tokens` does. Absence, null
    and 0 all mean "no declared limit" via the repo-wide `or` idiom.
    """
    cap = int(block.get("max_tokens") or DEFAULT_MAX_TOKENS)
    limit = block.get("max_tokens_limit")
    return min(cap, int(limit)) if limit else cap


def _as_number(key: str, value: object) -> int | float:
    """Shared numeric validation behind get_number(): int/float (bool
    excluded -- bool is an int subclass, and a JSON true/false in a numeric
    key is always a mistake) or a string that int() then float() can parse.
    The ValueError text is contractual (test_config_coerce.py asserts it
    verbatim)."""
    if isinstance(value, bool):
        raise ValueError(f"config key '{key}' must be a number (got {value!r})")
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
        try:
            return float(value)
        except ValueError:
            pass
    raise ValueError(f"config key '{key}' must be a number (got {value!r})")


def get_number(cfg: dict, key: str) -> int | float:
    """cfg[key] as a number, for the config keys the pipeline does
    arithmetic on. Accepts int/float (bool excluded) and numeric strings
    ("3" -> 3, "2.5" -> 2.5); anything else and a missing key raise
    ValueError naming the key, so a bad config.json maps to a clean CLI
    failure instead of a bare TypeError from int()/float(). No DEFAULTS
    fallback: callers reading a load_config() result always find the key."""
    if key not in cfg:
        raise ValueError(f"config key '{key}' is missing")
    return _as_number(key, cfg[key])
