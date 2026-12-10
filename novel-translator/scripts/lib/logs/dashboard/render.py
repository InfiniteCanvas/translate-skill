"""render(): the collected dict as one self-contained HTML page.

The stylesheet and the ledger script are read from assets/dashboard/ and
INLINED here, which is what keeps the page self-contained: an external <link>
or <script src> would make the artifact depend on a directory that travels
with it, and an archived or emailed report would render unstyled. No network
requests, and no model text outside the one JSON blob.
"""

from __future__ import annotations

import json
from typing import Any

from lib.logs.dashboard import collect


def _asset(name: str) -> str:
    """One shipped asset under assets/dashboard/, verbatim.

    report.css and report.js are real files rather than string literals in this
    module, so a linter or formatter can see them; render() inlines them back,
    so logs/report.html stays ONE self-contained portable page -- no <link> and
    no <script src>, and a single report can still be archived or emailed.

    Read with the default newline handling on purpose: a checkout that lands
    CRLF still yields the LF text the page has always carried.
    """
    return (collect.DASHBOARD_DIR / name).read_text(encoding="utf-8")


_STAGE_COLOURS = ("#5b7fb9", "#7b8fd4", "#6ba3b8", "#7fb89b",
                  "#a8c48a", "#c9a86b", "#b08aa0")


def _stamp(outcome: str | None, closed: bool) -> tuple[str, str]:
    """(css class, label) for one chapter's outcome."""
    if outcome is None and not closed:
        return "s-bad", "unclosed"
    if outcome is None:
        return "s-none", "unknown"
    if outcome in collect._OUTCOME_OK:
        return "s-ok", outcome
    if outcome in collect._OUTCOME_WARN:
        return "s-warn", outcome
    if outcome in collect._OUTCOME_BAD:
        return "s-bad", outcome
    return "s-none", outcome


def _stage_colours(stage_names: list[str]) -> dict[str, str]:
    return {name: _STAGE_COLOURS[i % len(_STAGE_COLOURS)]
            for i, name in enumerate(stage_names)}


def _figure(key: str, value: str, note: str = "") -> str:
    note_html = f'<p class="figure-n">{collect._esc(note)}</p>' if note else ""
    return (f'<div class="figure"><p class="figure-k">{collect._esc(key)}</p>'
            f'<p class="figure-v">{collect._esc(value)}</p>{note_html}</div>')


def _masthead(data: dict) -> str:
    meta = data.get("meta", {})
    chapters = data.get("chapters", [])
    title = meta.get("title") or "Translation log"
    lang = " -> ".join(x for x in (meta.get("source_lang"),
                                   meta.get("target_lang")) if x)
    eyebrow = "translation trace" + (f" / {lang}" if lang else "")
    sub_bits = []
    if meta.get("subtitle"):
        sub_bits.append(collect._esc(meta["subtitle"]))
    if chapters:
        sub_bits.append(collect._esc(f"{len(chapters)} chapter bucket(s)"))
    if data.get("unclosed"):
        sub_bits.append(collect._esc(f"{len(data['unclosed'])} unclosed run(s)"))
    figures = [
        _figure("runs", str(len(data.get("runs", [])))),
        _figure("chapters", str(len(chapters))),
        _figure("model calls", collect._fmt_count(data.get("total_calls")),
                data.get("call_source", "")),
        _figure("tokens", collect._fmt_count(data.get("total_tokens")),
                data.get("token_source", "")),
        _figure("wall clock", collect._fmt_duration(data.get("elapsed_total")),
                "sum of latest run per chapter"),
    ]
    return (f'<header class="mast"><p class="mast-eyebrow">{collect._esc(eyebrow)}</p>'
            f'<h1 class="mast-title">{collect._esc(title)}</h1>'
            f'<p class="mast-sub">{" &middot; ".join(sub_bits)}</p>'
            f'<div class="mast-figures">{"".join(figures)}</div></header>')


def _ledger(data: dict) -> str:
    """THE page. One proportional bar per chapter: stacked by stage, tinted by
    outcome, so the column of bars reads as a batch timeline at a glance."""
    chapters = data.get("chapters", [])
    if not chapters:
        return ('<p class="empty">No chapter buckets under '
                '<code>logs/chapters/</code> yet.</p>')
    scale = data.get("elapsed_max")
    names: list[str] = []
    for chapter in chapters:
        for span in chapter["stage_spans"]:
            if span["stage"] not in names:
                names.append(span["stage"])
    colours = _stage_colours(names)

    rows: list[str] = []
    for chapter in chapters:
        cls, label = _stamp(chapter.get("outcome"),
                            chapter.get("closed", False))
        stem = chapter["stem"]
        earlier = len(chapter.get("runs") or []) - 1
        prior = (f'<span class="stamp s-none" title="earlier runs, newest '
                 f'first">+{earlier} earlier</span>') if earlier > 0 else ""
        elapsed = chapter.get("elapsed_s")
        segments: list[str] = []
        accounted = 0.0
        for span in chapter["stage_spans"]:
            seconds = collect._num(span.get("elapsed_s"))
            if seconds is None or not scale:
                continue
            width = min(100.0, seconds / scale * 100.0)
            accounted += seconds
            segments.append(
                f'<i class="bar-seg" style="width:{width:.3f}%;'
                f'background:{colours.get(span["stage"], "#667089")}" '
                f'title="{collect._esc(span["stage"])}"></i>')
        if not segments and isinstance(elapsed, (int, float)) and scale:
            width = min(100.0, elapsed / scale * 100.0)
            segments.append(f'<i class="bar-remainder" style="width:{width:.3f}%"></i>')
            accounted = float(elapsed)
        elif segments and isinstance(elapsed, (int, float)):
            rest = max(0.0, float(elapsed) - accounted)
            if scale and rest > 0:
                segments.append('<i class="bar-remainder" '
                                f'style="width:{min(100.0, rest / scale * 100.0):.3f}%"></i>')
        bar = "".join(segments) or '<i class="bar-empty"></i>'

        tip = _tip_text(chapter)
        flags = []
        if not chapter.get("in_manifest"):
            flags.append("not in manifest")
        if not chapter.get("run_file"):
            flags.append("run file pruned")
        if chapter.get("degraded"):
            flags.append(f"{len(chapter['degraded'])} degraded")
        tip_line = tip + ("\n" + ", ".join(flags) if flags else "")

        rows.append(
            f'<details class="lrow" data-outcome="{collect._esc(label)}">'
            f'<summary>'
            f'<span class="lid"><span class="lid-n">{collect._esc(stem)}</span>'
            f'<span class="stamp {cls}">{collect._esc(label)}</span>{prior}</span>'
            f'<span class="tipwrap"><span class="bar">{bar}</span>'
            f'<span class="tip">{collect._esc(tip_line)}</span></span>'
            f'<span class="lfig"><span class="lfig-v">'
            f'{collect._esc(collect._fmt_duration(elapsed))}</span>'
            f'<span class="lfig-k">wall</span></span>'
            f'<span class="lfig"><span class="lfig-v">'
            f'{collect._esc(collect._fmt_count(chapter.get("calls")))}</span>'
            f'<span class="lfig-k">calls</span></span>'
            f'<span class="lfig"><span class="lfig-v">'
            f'{collect._esc(collect._fmt_count(_chapter_tokens(chapter)))}</span>'
            f'<span class="lfig-k">tokens</span></span>'
            f'</summary>'
            f'{_ledger_body(chapter)}</details>')
    legend = ""
    if names:
        legend = ('<div class="legend">'
                  + "".join(f'<span class="legend-i">'
                            f'<i style="background:{colours[name]}"></i>'
                            f'{collect._esc(name)}</span>' for name in names)
                  + '<span class="legend-i"><i class="rem"></i>unclaimed</span>'
                  '</div>')
    return (f'<div class="ledger">{"".join(rows)}</div>'
            f'{legend}{_chips(data)}')


def _chapter_tokens(chapter: dict) -> int | None:
    total = chapter.get("tokens")
    if not isinstance(total, dict) or not total:
        return None
    used = [v for v in total.values() if isinstance(v, int)]
    return sum(used) if used else None


def _tip_text(chapter: dict) -> str:
    lines = [f"{chapter['stem']}"]
    if not chapter["stage_spans"]:
        lines.append("stage detail unavailable (no tier-1 run retained)")
    else:
        for span in chapter["stage_spans"]:
            mark = "" if span["ended"] else "  (did not end)"
            lines.append(f"  {span['stage']:<16}"
                         f"{collect._fmt_duration(span['elapsed_s'])}{mark}")
    return "\n".join(lines)


def _ledger_body(chapter: dict) -> str:
    parts: list[str] = []
    runs = chapter.get("runs") or []
    if runs:
        rows = "".join(
            f'<li><b>{collect._esc(r["started"] or r["run_id"])}</b>'
            f'<span>{collect._esc(r["command"] or "-")} &middot; '
            f'{collect._esc(_stamp(r.get("outcome"), r["closed"])[1])} &middot; '
            f'{collect._esc(collect._fmt_duration(r.get("elapsed_s")))} &middot; '
            f'{collect._esc(collect._fmt_count(r.get("calls")))} calls &middot; '
            f'{collect._esc(collect._fmt_count(_run_tokens(r)))} tok'
            f'{"" if r["closed"] else " &middot; DID NOT CLOSE"}</span></li>'
            for r in reversed(runs))
        parts.append(f'<h4>Runs ({len(runs)})</h4><ul class="kv">{rows}</ul>')

    gates = chapter.get("gates") or []
    if gates:
        rows = "".join(
            f'<li><b>{collect._esc(g.get("stage") or "-")}</b>'
            f'<span>{collect._esc(g.get("verdict") or "-")}'
            + (" &middot; " + collect._esc("; ".join(g["reasons"])) if g["reasons"] else "")
            + "</span></li>" for g in gates)
        parts.append(f'<h4>Gate verdicts ({len(gates)})</h4>'
                     f'<ul class="kv">{rows}</ul>')

    degraded = chapter.get("degraded") or []
    if degraded:
        rows = "".join(
            f'<li><b>{collect._esc(d.get("where") or "-")}</b>'
            f'<span>{collect._esc(d.get("reason") or "")}</span></li>'
            for d in degraded)
        parts.append(f'<h4>Degradations ({len(degraded)})</h4>'
                     f'<ul class="kv">{rows}</ul>')

    calls = chapter.get("calls_detail") or []
    if calls:
        rows = "".join(
            f'<li><b>{collect._esc(c.get("job") or "-")}</b>'
            f'<span>{collect._esc(c.get("model") or "-")}'
            f'{" / " + collect._esc(c["candidate"]) if c.get("candidate") else ""} &middot; '
            f'{collect._esc(collect._fmt_count(c["prompt_tok"]))}+{collect._esc(collect._fmt_count(c["completion_tok"]))}'
            f' tok &middot; {collect._esc(collect._fmt_duration(c.get("elapsed_s")))}'
            f'{" &middot; ERROR" if c.get("error") else ""}</span></li>'
            for c in calls)
        parts.append(f'<h4>Model calls ({len(calls)})</h4>'
                     f'<ul class="kv">{rows}</ul>')
    else:
        parts.append('<h4>Model calls</h4><ul class="kv"><li><b>calls</b>'
                     '<span>not recorded &mdash; no per-call log retained for '
                     'this chapter (log_llm off when it ran, or its retention '
                     'window has since emptied every bucket)</span></li></ul>')

    epub = chapter.get("epub")
    if epub:
        state = "ok" if epub.get("ok") else "failed"
        extra = f' ({epub["builds"]} builds)' if epub.get("builds", 1) > 1 else ""
        parts.append(
            f'<h4>EPUB</h4><ul class="kv"><li><b>{collect._esc(state)}{extra}</b>'
            f'<span>{collect._esc(epub.get("ts") or "")}'
            f'{" &middot; " + collect._esc(epub["detail"]) if epub.get("detail") else ""}'
            f'</span></li></ul>')
    return f'<div class="lbody">{"".join(parts)}</div>'


def _run_tokens(run: dict) -> int | None:
    tokens = run.get("tokens")
    if not isinstance(tokens, dict) or not tokens:
        return None
    used = [v for v in tokens.values() if isinstance(v, int)]
    return sum(used) if used else None


def _chips(data: dict) -> str:
    counts: dict[str, int] = {}
    for chapter in data.get("chapters", []):
        label = _stamp(chapter.get("outcome"),
                       chapter.get("closed", False))[1]
        counts[label] = counts.get(label, 0) + 1
    if len(counts) < 2:
        return ""
    buttons = ['<button class="chip" type="button" data-filter="all" '
               'aria-pressed="true">all</button>']
    for label in sorted(counts):
        buttons.append(
            f'<button class="chip" type="button" '
            f'data-filter="{collect._esc(label)}" aria-pressed="false">'
            f'{collect._esc(label)} ({counts[label]})</button>')
    return ('<div class="chips" role="group" aria-label="Filter chapters by '
            f'outcome">{"".join(buttons)}</div>')


def _token_table(data: dict) -> str:
    jobs = data.get("tokens_by_job") or {}
    if not jobs:
        return ('<p class="empty">No tokens recorded. The orchestration tier '
                'holds per-call usage; when retention has removed it, per-job '
                'totals come from each chapter&#39;s index close line.</p>')
    top = max(jobs.values()) or 1
    rows = []
    for job, used in sorted(jobs.items(), key=lambda kv: -kv[1]):
        pct = used / top * 100
        rows.append(
            f'<tr><td>{collect._esc(job)}</td>'
            f'<td class="bar-cell"><span class="mbar">'
            f'<i style="width:{pct:.2f}%"></i></span></td>'
            f'<td class="v">{collect._esc(collect._fmt_count(used))}</td></tr>')
    return ('<table class="tbl"><thead><tr><th>job</th><th>share</th>'
            f'<th style="text-align:right">tokens</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def _model_table(data: dict) -> str:
    models = data.get("tokens_by_model") or {}
    if not models:
        return ('<p class="empty">No per-model breakdown available &mdash; it '
                'is derived from the orchestration tier&#39;s per-call rows, '
                'which retention may have removed.</p>')
    rows = []
    for model in sorted(models):
        by_job = models[model]
        total = sum(by_job.values())
        detail = ", ".join(f"{j} {collect._fmt_count(v)}"
                           for j, v in sorted(by_job.items(), key=lambda kv: -kv[1]))
        rows.append(f'<tr><td>{collect._esc(model)}</td><td>{collect._esc(detail)}</td>'
                    f'<td class="v">{collect._esc(collect._fmt_count(total))}</td></tr>')
    return ('<table class="tbl"><thead><tr><th>model</th><th>by job</th>'
            f'<th style="text-align:right">tokens</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def _patch_summary(patches: Any) -> str:
    """`Targeted patches: A applied, R resolved, E escalated (hit-rate X%)`,
    or "" when no count is above zero. The hit-rate is resolved / (resolved
    + escalated) -- the share of patched full attempts that passed FAITH
    without a full retranslation -- rounded to a whole percent, and "n/a"
    while no patched attempt has finished either way."""
    if not isinstance(patches, dict):
        return ""
    counts = {}
    for key in ("applied", "resolved", "escalated"):
        value = patches.get(key)
        counts[key] = value if isinstance(value, int) and not isinstance(
            value, bool) else 0
    if not any(v > 0 for v in counts.values()):
        return ""
    finished = counts["resolved"] + counts["escalated"]
    rate = (f"{counts['resolved'] / finished * 100:.0f}%" if finished > 0
            else "n/a")
    return (f"Targeted patches: {counts['applied']} applied, "
            f"{counts['resolved']} resolved, {counts['escalated']} escalated "
            f"(hit-rate {rate})")


def _health(data: dict) -> str:
    outcomes = data.get("outcomes") or {}
    unclosed = data.get("unclosed") or []
    parts: list[str] = []
    chapterless = data.get("chapterless_tokens")
    if chapterless:
        parts.append(
            '<p class="sec-note" style="margin:0 0 1rem">Spend outside any '
            f'chapter: <strong style="color:var(--ink)">'
            f'{collect._esc(collect._fmt_count(chapterless))}</strong> tokens from invocations '
            'that record no chapter index line (profile, review, tn '
            're-check). Measured as the orchestration tier&#39;s run_end total '
            'minus the chapter close lines.</p>')
    elif chapterless is None and data.get("chapters"):
        parts.append(
            '<p class="sec-note" style="margin:0 0 1rem">Spend outside any '
            'chapter is <strong style="color:var(--ink)">unknown</strong>: it '
            'is recorded only in the orchestration tier, which is not '
            'retained here.</p>')
    if unclosed:
        rows = "".join(f'<li><b>{collect._esc(u.split(" / ")[-1])}</b>'
                       f'<span>{collect._esc(u.split(" / ")[0])}</span></li>'
                       for u in unclosed)
        parts.append(
            '<h4 style="font-family:var(--mono);font-size:.75rem;'
            'letter-spacing:.12em;text-transform:uppercase;color:var(--cinnabar);'
            'margin:0 0 .5rem">'
            f'Unclosed runs ({len(unclosed)}) &mdash; these invocations died '
            'mid-flight</h4>'
            f'<ul class="kv">{rows}</ul>')
    patch_line = _patch_summary(data.get("patches"))
    if patch_line:
        parts.append('<p class="sec-note" style="margin:0 0 1rem">'
                     f'{collect._esc(patch_line)}</p>')
    if outcomes:
        rows = "".join(
            f'<tr><td>{collect._esc(k)}</td>'
            f'<td class="v">{collect._esc(collect._fmt_count(v))}</td></tr>'
            for k, v in sorted(outcomes.items(), key=lambda kv: -kv[1]))
        parts.append('<table class="tbl"><thead><tr><th>outcome</th>'
                     '<th style="text-align:right">chapters</th></tr></thead>'
                     f'<tbody>{"".join(rows)}</tbody></table>')
    if not parts:
        parts.append('<p class="empty">Nothing recorded yet.</p>')
    return "".join(parts)


def _runs_table(data: dict) -> str:
    runs = data.get("runs") or []
    if not runs:
        return ('<p class="empty">No run lifecycle recorded &mdash; the '
                'project bucket has no <code>index.jsonl</code> open lines.</p>')
    rows = []
    for run in runs:
        cls, label = _stamp(run.get("outcome"), run["closed"])
        rows.append(
            f'<tr><td>{collect._esc(run["started"] or "-")}</td>'
            f'<td>{collect._esc(run.get("command") or "-")}</td>'
            f'<td class="stamp {cls}">{collect._esc(label)}</td>'
            f'<td>{collect._esc(run["run_id"])}</td></tr>')
    return ('<table class="tbl"><thead><tr><th>started</th><th>command</th>'
            '<th>outcome</th><th>run id</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def _encode_blob(records: list[dict]) -> str:
    """JSON for the <script type="application/json"> body store.

    ⚠ DO NOT html.escape this. <script> is a *rawtext* element: the HTML parser
    never decodes character references inside it, so textContent hands
    &quot; back LITERALLY and JSON.parse fails at position 1. Every response
    body contains a quote, so that breaks 116/116 records -- the whole section.

    The only character that can terminate a script element is '<', and \\u003c
    is a valid JSON string escape, so replacing it is lossless: a body holding
    a literal close tag round-trips back to that exact string. Verified in
    Chrome against both encodings (probe-artifacts/blob-escape-browser-test3.html).

    Note that Python's html.unescape is NOT a faithful stand-in for what the
    browser does here -- simulating with it passes green for the broken
    encoding, which is exactly how this bug survives review.
    """
    return json.dumps(records, ensure_ascii=False,
                      default=str).replace("<", "\\u003c")


def key_task(call: dict) -> Any:
    """The ARBITRATED task a call belongs to.

    A candidate call carries its own task in ``job``; a consensus call carries
    the task it arbitrates in ``consensus_for`` and reports ``job="consensus"``.
    Grouping on ``job`` alone therefore splits one fan-out in two, and the
    consensus column silently drops out of the side-by-side matrix. A consensus
    call with no ``consensus_for`` is not part of any group but its own.
    """
    return call.get("consensus_for") or call.get("job")


def _ledger_blob(data: dict) -> list[dict]:
    """The per-call records the browser needs to render a body on click.

    ``parsed`` ships instead of ``body`` when the body parsed -- it is what the
    shape renderers actually read, and shipping both would double ~0.4 MB for
    nothing. The raw ``body`` is kept only when parsing FAILED, which is the one
    case that needs it.

    ``source_lines`` is identical across every sibling of one fan-out group --
    the same source array is recovered from each candidate's prompt -- so it is
    stored ONCE per group and the browser reads it off the first sibling.
    Measured, that alone was ~2.6 MB of the 7 MB page.

    The group key is the ARBITRATED task, ``consensus_for or job``. Keying on
    ``job`` alone would put a translator's candidates under "translator" and its
    consensus under "consensus", so the consensus column would silently drop out
    of the side-by-side matrix it belongs in.
    """
    out: list[dict] = []
    seen_source: set[tuple[str, str]] = set()
    for call in data.get("calls") or []:
        record = {
            "i": call["call_id"],
            "chapter": call["chapter"],
            "job": call.get("job"),
            "model": call.get("model"),
            "candidate": call.get("candidate"),
            "candidates": call.get("candidates"),
            "consensus_for": call.get("consensus_for"),
            "task": call.get("consensus_for") or call.get("job"),
            "shape": call.get("shape"),
            "paired": call.get("paired"),
            "params": call.get("params"),
            "prompt": call.get("prompt"),
        }
        key = (str(call["chapter"]), str(key_task(call)))
        if call.get("source_lines") and key not in seen_source:
            seen_source.add(key)
            record["source_lines"] = call["source_lines"]
        elif call.get("source_lines"):
            record["source_ref"] = True
        if call.get("parsed") is not None:
            record["parsed"] = call["parsed"]
        else:
            record["body"] = call.get("body")
        out.append(record)
    return out


def _call_ledger(data: dict) -> str:
    """Every call of every chapter's latest run, as a searchable index.

    The index is always complete and always uncapped -- ~200 B per row, so the
    whole table is tens of KB regardless of how large the bodies are. Bodies
    are NOT in these rows: they live in the JSON blob and are built on click,
    which is why the page stays responsive at any log volume.
    """
    calls = data.get("calls") or []
    parts: list[str] = []
    fallback = [c["stem"] for c in data.get("chapters") or []
                if c.get("call_source") == "newest-file (index run has no body)"]
    if fallback:
        parts.append(
            f'<p class="sec-note">{len(fallback)} chapter(s) have no body for '
            'their latest run in <code>index.jsonl</code>, so the ledger below '
            'falls back to the newest run file on disk for them: '
            f'{collect._esc(", ".join(fallback[:8]))}.</p>')

    if not calls:
        tier1_rows = sum(len(c.get("calls_detail") or [])
                         for c in data.get("chapters") or [])
        if tier1_rows:
            parts.append(
                f'<p class="empty">{tier1_rows} call(s) exist but only as '
                'orchestration-tier summaries &mdash; those carry no prompt or '
                'response body, so there is nothing to expand here. Per-call '
                'usage is still listed on each chapter row above.</p>')
        else:
            parts.append(
                '<p class="empty">No per-call records retained. Chapters built '
                'while <code>log_llm</code> was off keep only their '
                '<code>index.jsonl</code> totals, which appear above.</p>')
        return "".join(parts)

    rows: list[str] = []
    for idx, call in enumerate(calls):
        job = str(call.get("job") or "?")
        model = str(call.get("model") or "?")
        tag = ""
        if isinstance(call.get("candidate"), int):
            tag = f'{call["candidate"]}/{call.get("candidates")}'
        elif call.get("consensus_for"):
            tag = f'consensus → {call["consensus_for"]}'
        reasoning = call.get("reasoning_tok")
        reasoning_cell = (f'{collect._esc(collect._fmt_count(reasoning))}'
                          if isinstance(reasoning, int)
                          else '<span class="na">&mdash;</span>')
        total = int(call["prompt_tok"]) + int(call["completion_tok"])
        flags = []
        if not call["paired"]:
            flags.append("unpaired")
        if call.get("error"):
            flags.append("error")
        flag_html = "".join(
            f'<span class="flag flag-bad">{collect._esc(f)}</span>' for f in flags)
        shape = str(call.get("shape") or "text")
        endpoint = str(call.get("url") or "")
        for suffix in ("/chat/completions", "/completions"):
            if endpoint.endswith(suffix):
                endpoint = endpoint[:-len(suffix)]
                break
        rows.append(
            f'<tr class="callrow" data-idx="{idx}" data-job="{collect._esc(job)}" '
            f'data-shape="{collect._esc(shape)}" data-chapter="{collect._esc(call["chapter"])}" '
            f'data-model="{collect._esc(model)}" data-endpoint="{collect._esc(endpoint)}" '
            f'data-cid="{collect._esc(call["call_id"])}" '
            f'tabindex="0">'
            f'<td><button class="callid" type="button" data-open="{idx}" '
            f'aria-expanded="false" '
            f'aria-label="Toggle details for call {call["call_id"]}">'
            f'{collect._esc(call["call_id"])}</button>{flag_html}</td>'
            f'<td>{collect._esc(call["chapter"])}</td>'
            f'<td>{collect._esc(job)}<span class="sub">{collect._esc(tag)}</span></td>'
            f'<td>{collect._esc(model)}</td>'
            f'<td class="ep">{collect._esc(endpoint)}</td>'
            f'<td class="v">{collect._esc(shape)}</td>'
            f'<td class="v">{collect._esc(collect._fmt_count(total))}</td>'
            f'<td class="v">{reasoning_cell}</td>'
            f'<td class="v">{collect._esc(collect._fmt_duration(call.get("elapsed_s")))}</td>'
            f'</tr>')
        rows.append(f'<tr id="rowhost{idx}" class="bodyhost" hidden>'
                    f'<td colspan="9"></td></tr>')

    parts.append(
        '<div class="ledger-bar"><input id="callq" type="search" '
        'placeholder="filter by chapter, job, model, endpoint or call id" '
        'aria-label="Filter calls">'
        f'<span class="count">{len(calls)} calls</span>'
        '<button class="chip" type="button" id="expandall" '
        'aria-pressed="false">show all bodies</button></div>')
    parts.append(
        '<table class="tbl ledger"><thead><tr><th>call id</th><th>chapter</th>'
        '<th>job</th><th>model</th><th>endpoint</th><th>shape</th>'
        '<th style="text-align:right">tokens</th>'
        '<th style="text-align:right">reasoning</th>'
        '<th style="text-align:right">elapsed</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>')
    parts.append(_unpaired_events(data))
    return "".join(parts)


def _unpaired_events(data: dict) -> str:
    """result / chunk rows -- real events, but not calls (no call_id)."""
    events = data.get("unpaired_events") or []
    if not events:
        return ""
    rows = []
    for event in events:
        detail = event.get("detail") or {}
        summary = ", ".join(f"{collect._esc(k)} {collect._esc(collect._fmt_count(v))}"
                            if isinstance(v, (int, float))
                            else f"{collect._esc(k)} {collect._esc(str(v))[:60]}"
                            for k, v in sorted(detail.items())
                            if v not in (None, [], {}))
        rows.append(
            f'<tr><td>{collect._esc(event.get("stem") or "-")}</td>'
            f'<td>{collect._esc(str(event.get("kind") or event.get("event")))}</td>'
            f'<td>{collect._esc((event.get("ts") or "-")[:19])}</td>'
            f'<td class="det">{summary or "&mdash;"}</td></tr>')
    return (f'<h3 class="sub-h">Stage events ({len(events)}) &mdash; recorded '
            'without a call id, so they are not part of the call ledger</h3>'
            '<table class="tbl"><thead><tr><th>chapter</th><th>kind</th>'
            '<th>when</th><th>detail</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def _section(title: str, note: str, body: str) -> str:
    return (f'<section class="sec"><div class="sec-h"><h2 class="sec-t">'
            f'{collect._esc(title)}</h2><p class="sec-note">{collect._esc(note)}</p></div>'
            f'<div class="sec-body">{body}</div></section>')


def render(data: dict) -> str:
    """The finished page. No network requests, and no model text outside the
    one JSON blob.

    The stylesheet and the ledger script are read from assets/dashboard/ and
    INLINED here, which is what keeps the page self-contained: an external
    <link> or <script src> would make the artifact depend on a directory that
    travels with it, and an archived or emailed report would render unstyled.

    The blob IS embedded model data, deliberately: on-demand rendering needs it,
    and a local fetch() would need a server. It is emitted as the f-string
    EXPRESSION ``{_bodies_blob}`` -- never pasted into the template text --
    because every body contains { and }, and a ValueError here would be caught
    by write_dashboard's blanket except and silently produce no page at all.
    The browser only ever reads it through JSON.parse, and the encoder
    neutralises the single character that could break out of a script element.
    """
    gaps = data.get("gaps") or []
    gap_html = ("<ul class=\"gaps\">" + "".join(
        f"<li>{collect._esc(g)}</li>" for g in gaps) + "</ul>") if gaps else ""
    css = _asset("report.css")
    ledger_js = _asset("report.js")
    _bodies_blob = _encode_blob(_ledger_blob(data))
    ledger_note = (
        "One bar per chapter, scaled to the slowest. Segments are pipeline "
        "stages; the pale remainder is time inside the chapter that no stage "
        "claims. Open a row for its runs, gates, calls and epub state."
        if data.get("has_tier1") else
        "One bar per chapter, scaled to the slowest. Segmenting a bar by "
        "stage needs the orchestration tier, and none is retained here, so "
        "each bar is total wall-clock only -- the per-call, token and epub "
        "detail all survive. Open a row for its runs.")
    return f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex">
<title>{collect._esc(data.get("meta", {}).get("title") or "Translation log")}</title>
<style>{css}</style>
</head><body><div class="wrap">
{_masthead(data)}
{gap_html}
{_section("Chapter ledger", ledger_note, _ledger(data))}
{_section("Where the tokens went", "Rolled up from per-call usage rows; the "
           "source is named under the masthead total.", _token_table(data))}
{_section("Model roster", "Which model served which job, and how much of the "
           "token spend each carried.", _model_table(data))}
{_section("Health", "Outcome distribution and the crash signal.", _health(data))}
{_section("Invocations", "Run lifecycle from the project bucket's index.",
           _runs_table(data))}
{_section("Call ledger",
           "Every model call of every chapter's latest run. Bodies are parsed "
           "on click; nothing is capped and nothing is sampled.", _call_ledger(data))}
<div id="callbodies"></div>
<footer>
Generated {collect._esc(data.get("meta", {}).get("generated_at", ""))} from
<code>logs/</code> &mdash; a derived view, safe to delete; regenerate with
<code>translate logs --html</code>.
</footer>
</div>
<script type="application/json" id="dl-bodies">{_bodies_blob}</script>
<script>{ledger_js}</script>
<script>
document.querySelectorAll('.chip[data-filter]').forEach(function(b){{
  b.addEventListener('click',function(){{
    var want=b.getAttribute('data-filter');
    document.querySelectorAll('.chip[data-filter]').forEach(function(o){{
      o.setAttribute('aria-pressed',String(o===b));
    }});
    // Unqualified on purpose. A chapter row is a <details>, so a tag-qualified
    // selector matches NOTHING: the filter then silently does nothing while
    // still flipping aria-pressed, which reads as "the button is broken"
    // rather than "the selector is wrong". Test 22 pins this.
    document.querySelectorAll('.lrow').forEach(function(r){{
      r.hidden = want!=='all' && r.getAttribute('data-outcome')!==want;
    }});
  }});
}});
</script>
</body></html>
"""
