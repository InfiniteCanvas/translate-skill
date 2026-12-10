"""Deterministic token-budget chunk packing and the translator output-cap
arithmetic: packing cap, wire cap, the escalated corrective-retry cap, and
the patch call's sizing.
"""

from __future__ import annotations

from lib import config
from lib.glossary import balance
from lib.pipeline import patching, util



def _line_output_cost(line: str) -> int:
    """Per-line TRANSLATE output cost: CJK chars x1.0, other chars /4, plus
    the numbered-JSON wrapper (~10 tokens per line). The chunk packer sums
    these; the +256 per-chunk overhead is added once per chunk.

    Conservative on purpose: English renderings run ~0.7 tokens per CJK
    char, so 1.0 keeps the cost above reality. Shares balance.CJK_RE with
    the balance checks so the chunker and the counters speak the same CJK
    class.
    """
    cjk = len(balance.CJK_RE.findall(line))
    return int(cjk * 1.0 + (len(line) - cjk) / 4) + 10


_TOKEN_CAP_WARNED = False


MIN_TRANSLATOR_MAX_TOKENS = 8192



def _escalated_cap(pack_cap: int, provider_max: int, wire_cap: int) -> int:
    """Escalated cap for a truncating chunk's corrective retry.

    Three inputs, because the pipeline now keeps two caps apart:
    `pack_cap` sizes chunks, `wire_cap` is the ceiling handed to chat._chat (which
    llm.core.chat lowers per block), and `provider_max` is the tightest block's
    own limit.

    The retry must never go BELOW the first attempt's cap -- retrying a
    truncated chunk at a smaller cap guarantees the same truncation and burns
    the attempt. The guard is keyed on `wire_cap`, the value the first attempt
    actually sent, NOT on `pack_cap`: when the ceiling binds (top level above
    the tightest block) those two differ, and keying on pack_cap turns a ~1.5x
    escalation into a halving. `provider_max` still bounds how far the
    escalation can reach on its own.

    Note that when provider_max <= wire_cap the escalation is a no-op: there is
    nothing above the ceiling to escalate into, which is correct -- the chunk
    already fits what every block can return.
    """
    return max(wire_cap, min(int(round(pack_cap * 1.5)), provider_max))



def _note_token_cap(provider_max: int, wire_cap: int, pack_cap: int) -> None:
    """Note once per run that the translator ceiling is bound by a block.

    A translator `max_tokens` below `translate_max_output_tokens` is no longer
    a misconfiguration: the block's own limit simply wins, and chunks are
    packed to fit it. But the user set the top-level number deliberately, so
    say once that it is not the number actually in force, and what is.
    """
    global _TOKEN_CAP_WARNED
    if _TOKEN_CAP_WARNED or provider_max >= wire_cap:
        return
    _TOKEN_CAP_WARNED = True
    print(f"[info] config: translation output cap is "
          f"{provider_max}, not translate_max_output_tokens ({wire_cap}) - "
          f"the tightest providers.translator block caps it there; chapters "
          f"pack to {pack_cap}")



def _check_translator_caps(blocks: list, wire_cap: int) -> None:
    """Warn once per run about two translator caps that cost output quality.

    1. A block below MIN_TRANSLATOR_MAX_TOKENS cannot be packed into at all
       -- _pack_chunks would fragment the chapter into one line per chunk and
       then reject lines outright. That is a hard error, not a tuning choice.

    2. A REASONING block that the ceiling lowers below its own declared
       max_tokens may stop converging. `reasoning_effort` draws from the same
       budget as the answer, so capping a `high`/`max` model too low can burn
       the whole cap thinking and return finish_reason=length with no content.
       This is measured, not hypothetical: Flash-Preview at `max` under a
       64k cap ran ~19m51s and returned nothing.

    Two numbers per block, deliberately. `declared` is what the block ASKS for
    and is the reference check 2 compares against -- the warning is about a
    reasoning model losing the room it declared. `cap` (config.block_cap) is
    what it will actually get once any max_tokens_limit binds, and it is what
    decides check 1: a chapter can only be packed into what the provider
    really returns.
    """
    low: list[str] = []
    squeezed: list[str] = []
    for b in blocks:
        declared = int(b.get("max_tokens") or config.DEFAULT_MAX_TOKENS)
        cap = config.block_cap(b)
        label = str(b.get("model") or b.get("base_url") or "?")
        if cap < MIN_TRANSLATOR_MAX_TOKENS:
            low.append(f"{label} @ {cap}")
        effort = (b.get("extra_body") or {}).get("reasoning_effort")
        effective = min(wire_cap, cap)
        if effort in ("high", "xhigh", "max") and effective < declared:
            squeezed.append(f"{label} ({effort}) @ {effective} of {declared}")
    if low:
        print(f"[warn] config: providers.translator output cap below "
              f"{MIN_TRANSLATOR_MAX_TOKENS} - chapters cannot be packed into "
              f"them: {', '.join(low)}")
    if squeezed:
        print(f"[warn] config: the output cap squeezes a reasoning translator "
              f"below its own max_tokens (via translate_max_output_tokens or "
              f"max_tokens_limit), which can stop it converging (reasoning "
              f"draws from the same budget as the answer): "
              f"{', '.join(squeezed)}")



def _pack_chunks(source_lines: list[str], pack_cap: int, escalated: int,
                 wire_cap: int) -> list[tuple[int, int, int]]:
    """Greedy per-line token-budget packing of the chapter into chunks.

    Chunks are sized by _line_output_cost (the per-line output cost),
    against budget = floor(0.8 * pack_cap) -- the 0.8 headroom absorbs
    estimate error -- minus the 256 per-chunk overhead: a chunk closes when
    the next line would overflow that room, and always takes >= 1 line (no
    empty chunks). `pack_cap` is min(translate_max_output_tokens, the
    tightest translator block's max_tokens), so a chunk is sized to what
    EVERY block in the array can return.

    A single line whose cost exceeds the whole budget cannot share a chunk
    with anything (guaranteed truncation), so it is isolated as a singleton
    called directly at the escalated cap.

    `pack_cap` and `wire_cap` are deliberately separate arguments: `pack_cap`
    is the SIZING budget, while the third tuple element -- the cap actually
    sent -- comes from `wire_cap`, the shared ceiling that llm.core.chat then
    lowers per block. Collapsing them into one number is what let a chapter
    be packed for 256k and sent to a provider that can only return 128k.

    Deterministic given (source_lines, pack_cap, escalated, wire_cap): the
    same source and config always reproduce identical bounds, which the
    feedback slicing (templates._feedback_section's [lo, hi)) and crash resume rely on.

    Returns [(lo, hi, first_call_max_tokens), ...] with half-open line
    bounds. Raises ValueError naming the offending line when one line's
    estimated output cannot fit even the escalated cap (the caller turns it
    into normal TRANSLATE attempt feedback -- no LLM call is burned).
    """
    budget = pack_cap * 4 // 5
    room = budget - 256
    plan: list[tuple[int, int, int]] = []
    lo = 0
    cost = 0
    for i, line in enumerate(source_lines):
        c = _line_output_cost(line)
        if c + 256 > escalated:
            raise ValueError(
                f"source line {i + 1} alone exceeds the output budget "
                f"(estimated {c} tokens > {escalated} cap); "
                "split or shorten the line manually"
            )
        if i > lo and cost + c > room:
            plan.append((lo, i, escalated if cost > budget else wire_cap))
            lo = i
            cost = c
        else:
            cost += c
    if lo < len(source_lines):
        plan.append((lo, len(source_lines),
                     escalated if cost > budget else wire_cap))
    return plan



def _response_cut(resp: str) -> bool:
    """Does an unparseable response look truncated (opened JSON, never
    closed it)? Drives the escalating corrective retry: a cut response gets
    one retry at a bumped max_tokens, while other shape problems retry at
    the same cap."""
    s = resp.strip()
    return bool(s) and s[-1] not in "}]"



def _cited_lines(reason: str, limit: int) -> list[int] | None:
    """Every line number a reason cites via "Line N" / "Lines N, M" /
    "Lines N-M" / "Lines N to M" (also "through" / "thru"), in order; []
    when it cites none.

    A number is at most six digits; a longer digit run is read as its first
    six, which no issue line matches, so the reason stays unanchored. A
    range is expanded, so every line inside it counts as cited. None when a
    range runs backwards or spans more than `limit` lines (hi - lo >=
    limit): such a citation cannot be anchored to a few issues and is
    treated as systemic."""
    cited: list[int] = []
    for match in patching._LINE_CITE_RE.finditer(reason):
        for part in patching._CITE_PART_RE.finditer(match.group(1)):
            lo = int(part.group(1))
            hi = int(part.group(2)) if part.group(2) else lo
            if hi < lo or hi - lo >= limit:
                return None
            cited.extend(range(lo, hi + 1))
    return cited



def _translator_pack_cap(cfg: dict) -> int:
    """The output cap TRANSLATE packs a chapter into: the lower of
    translate_max_output_tokens and the tightest providers.translator block."""
    max_out = int(util._cfg_value(cfg, "translate_max_output_tokens"))
    blocks = config.provider_list(cfg, "translator")
    return min(max_out, min(config.block_cap(b) for b in blocks))



def _patch_output_estimate(src_lines: list[str], targets: list[int]) -> int:
    """Estimated output cost of re-translating `targets`: the TRANSLATE
    per-line estimator over the target source lines, plus the one-chunk
    overhead the packer adds. Used only for the eligibility check against
    the translator's pack cap."""
    return sum(_line_output_cost(src_lines[t - 1]) for t in targets) + 256



def _patch_max_tokens(cfg: dict) -> int:
    """The PATCH call's max_tokens: the cap TRANSLATE sends for a single-part
    chapter -- the wire cap, translate_max_output_tokens, which llm.core.chat
    then lowers per block. Never sized down from the targets' estimate."""
    return int(util._cfg_value(cfg, "translate_max_output_tokens"))



def _patching_disabled(cfg: dict) -> bool:
    """Is targeted patching switched off (any of patch_max_fraction /
    patch_max_lines / patch_max_attempts <= 0)?"""
    return (float(util._cfg_value(cfg, "patch_max_fraction")) <= 0
            or int(util._cfg_value(cfg, "patch_max_lines")) <= 0
            or int(util._cfg_value(cfg, "patch_max_attempts")) <= 0)
