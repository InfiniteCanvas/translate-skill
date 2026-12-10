"""ChapterRun: one chapter's staged run as an object. prepare() computes
the setup attributes verbatim from the pipeline's old inline setup; the
cross-stage locals the loop and the stage bodies share ride as attributes
initialized at their exact source points (loop head, post-TRANSLATE,
pre-FAITH), and the old logging/context closures become methods. The stage
bodies live in stages.py; the loop control flow stays in chapter.py.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from lib import characters, config, project
from lib.errors import PipelineError
from lib.glossary import store as glossary
from lib.logs import logger
from lib.notes import tn
from lib.story import recap as story, styles
from lib.pipeline import events, patching, templates, util
from lib.pipeline import state as state_mod


class ChapterRun:
    """The shared state of one _run_chapter invocation: constructor arguments,
    prepare()'s setup attributes, the cross-stage attributes the loop and
    stages read and write, and the verbatim closure methods."""

    def __init__(self, project_dir: Path, file: str, cfg: dict, force: bool,
                 paths: dict, manifest: list[dict], entry: dict, tag: str,
                 verify_on_faith: bool = True) -> None:
        self.project_dir = project_dir
        self.file = file
        self.cfg = cfg
        self.force = force
        self.paths = paths
        self.manifest = manifest
        self.entry = entry
        self.tag = tag
        self.verify_on_faith = verify_on_faith

    def prepare(self) -> str | None:
        """Compute the setup attributes verbatim; return "needs-review"
        when the source chapter has no content (the caller returns the
        4-tuple), else None. STAGES/_STAGE_IDX resolve on chapter via a
        function-local import to keep the package cycle-free."""
        from lib.pipeline import chapter
        self.stem = Path(self.file).stem
        self.stages_run: list[str] = []
        self.attempts_run = 0

        if self.force:
            for artifact in (f"{self.stem}.state.json", f"{self.stem}.md", f"{self.stem}.lines.json"):
                (self.paths["draft"] / artifact).unlink(missing_ok=True)
            (self.paths["translated"] / self.file).unlink(missing_ok=True)
            (tn.notes_path(self.project_dir, self.file)).unlink(missing_ok=True)
            (tn.dropped_path(self.project_dir, self.file)).unlink(missing_ok=True)
            print(f"{self.tag} [init] force: removed previous draft and translated artifacts")

        self.state = state_mod.load_state(self.paths["draft"], self.file)
        if self.state is None:
            self.state = {
                "stage": "TRANSLATE",
                "attempt": 0,
                "feedback": [],
                "title": None,
                "lines": None,
                "chunks": None,
                "notes": None,
                "rejected": None,
                "term_declines": [],
                "glossary_fixed": [],
                "updated_at": "",
                "pipeline": state_mod.STATE_VERSION,
            }
        self.state.setdefault("stage", "TRANSLATE")
        self.state.setdefault("attempt", 0)
        self.state.setdefault("feedback", [])
        self.state.setdefault("title", None)
        self.state.setdefault("lines", None)
        self.state.setdefault("chunks", None)
        self.state.setdefault("notes", None)
        self.state.setdefault("rejected", None)
        self.state.setdefault("term_declines", [])
        self.state.setdefault("glossary_fixed", [])
        if not util._is_count(self.state.get("patch_attempts")):
            self.state["patch_attempts"] = 0

        if self.state["stage"] not in chapter.STAGES:
            self.state["stage"] = "TRANSLATE"
        if self.state.get("pipeline") != state_mod.STATE_VERSION:
            if self.state["stage"] in ("GLOSSARY_EXPAND", "FAITH"):
                self.state["stage"] = "FAITH"
            self.state["pipeline"] = state_mod.STATE_VERSION
        rescued_mark: Any = None
        rescued = False
        if self.state["stage"] == "PATCH" and not patching._valid_patch_job(self.state.get("patch")):
            stale_job = self.state.pop("patch", None)
            rescued_mark = (stale_job.get("feedback_mark")
                            if isinstance(stale_job, dict) else None)
            if not util._is_count(rescued_mark):
                rescued_mark = self.state.get("patch_feedback_mark")
            rescued = True
            self.state["stage"] = "FAITH"
        if chapter._STAGE_IDX[self.state["stage"]] > chapter._STAGE_IDX["TRANSLATE"] and (
            self.state["lines"] is None or self.state["title"] is None
        ):
            self.state["stage"] = "TRANSLATE"
        if self.state["stage"] == "TRANSLATE":
            self.state.pop("patch", None)
            self.state.pop("patch_feedback_mark", None)
            self.state["patch_attempts"] = 0
        elif rescued:
            self.state.pop("patch_feedback_mark", None)
            if util._is_count(rescued_mark) and rescued_mark <= len(self.state["feedback"]):
                del self.state["feedback"][rescued_mark:]
        if chapter._STAGE_IDX[self.state["stage"]] > chapter._STAGE_IDX["TRANSLATE"]:
            print(f"{self.tag} [init] resuming at stage {self.state['stage']} (attempt {self.state['attempt']})")
        else:
            self.state["lines"] = None
            if not (isinstance(self.state.get("chunks"), list) and self.state["chunks"]):
                self.state["title"] = None

        project.set_status(self.manifest, self.file, "in-progress")
        project.save_manifest(self.project_dir, self.manifest)

        source_path = self.paths["source"] / self.file
        if not source_path.is_file():
            raise PipelineError(f"source chapter missing: {source_path}")
        self.fm, body = project.read_chapter(source_path)
        self.source_lines = body.split("\n")
        self.source_lines, dropped_title = project.drop_leading_chapter_title(self.source_lines, self.fm)
        if dropped_title:
            print(f"{self.tag} [init] leading chapter-title line handled via the title field")
        if not any(line.strip() for line in self.source_lines):
            print(f"{self.tag} [warn] {self.file}: source chapter has no content - marked needs-review")
            project.set_status(self.manifest, self.file, "needs-review")
            project.save_manifest(self.project_dir, self.manifest)
            return "needs-review"
        self.body_for_counts = "\n".join(self.source_lines)
        self.chapter_order = int(self.entry.get("order", 0))
        events._log_chapter_start(self.project_dir, self.file, self.entry, self.force, self.state, len(self.source_lines))

        self.templates_dir = self.paths["templates"]
        self.tpl_translation = templates._load_template(self.templates_dir, "translation.md")
        self.tpl_glossary_expand = templates._load_template(self.templates_dir, "glossary_expand.md")
        self.tpl_glossary_merge = templates._load_template(self.templates_dir, "glossary_merge.md")
        self.tpl_glossary_cleanup = templates._load_template(self.templates_dir, "glossary_cleanup.md")
        self.tpl_faithfulness = templates._load_template(self.templates_dir, "faithfulness.md")
        self.faith_anchored = '"issues": [' in self.tpl_faithfulness
        self.tpl_tn_generate = templates._load_template(self.templates_dir, "tn_generate.md")

        self.max_attempts = int(util._cfg_value(self.cfg, "max_attempts"))
        self.g = glossary.load(self.project_dir)
        try:
            self.characters_enabled = bool(util._cfg_value(self.cfg, "characters_enabled"))
        except Exception:
            self.characters_enabled = bool(config.DEFAULTS["characters_enabled"])
        self.char_data, self.char_reason = (characters.read(self.project_dir) if self.characters_enabled
                                  else (characters.empty(), None))

        self.novel_info = project.load_novel_info(self.project_dir)
        self.style_summary, _style_tier = styles.resolve_style(self.project_dir, self.novel_info)
        self.style_profile = self.novel_info.get("style_profile")
        self.style_profile = self.style_profile if isinstance(self.style_profile, dict) else {}
        self.novel_background = str(
            self.novel_info.get("background") or self.style_profile.get("background") or ""
        ).strip()

        self.prev_recap = story.ensure_recap(self.project_dir, self.cfg, self.manifest, self.file, self.tag)
        self.recap_section = story.story_part(self.prev_recap)
        self.neighbor_section = templates.build_neighbor_section(self.paths, self.manifest, self.file, self.cfg)

    def advance(self, next_stage: str) -> None:
        self.state["stage"] = next_stage
        state_mod.save_state(self.paths["draft"], self.file, self.state)

    def patch_round(self) -> int:
        """The pass within the current full attempt: 0 for its first pass,
        k after its k-th applied patch."""
        try:
            return int(self.state.get("patch_attempts", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def stage_enter(self, stage: str, detail: str = "") -> float:
        """Record a stage transition and start its clock. Returns the start
        time for stage_exit.

        Called just inside the stage's resume guard, so a resumed chapter
        enters only the stages it actually reaches and emits no TRANSLATE
        event. Every stage that runs also announces itself on stdout: the
        orchestrator's progress board advances the per-chapter seal chain
        from these lines, so a stage that stays silent can never be shown.
        `detail` is appended to that line verbatim (PATCH names its budget
        and target lines there).
        """
        if stage not in self.stages_run:
            self.stages_run.append(stage)
        attempt = int(self.state.get("attempt", 0) or 0) + 1
        print(f"{self.tag} [init] {stage} (attempt {attempt}){detail}")
        started = time.monotonic()
        logger.log_event(self.project_dir, {
            "event": "stage", "chapter": self.file, "stage": stage, "phase": "begin",
            "attempt": attempt, "round": self.patch_round()})
        return started

    def stage_exit(self, stage: str, started: float) -> None:
        """Close a stage transition. Reached only when the stage's body ran
        to completion -- a stage that raises out of the pipeline deliberately
        (PipelineError) leaves no end event, because it did not end, and the
        crash is recorded by chapter_end and the index close line."""
        logger.log_event(self.project_dir, {
            "event": "stage", "chapter": self.file, "stage": stage, "phase": "end",
            "attempt": int(self.state.get("attempt", 0) or 0) + 1,
            "round": self.patch_round(),
            "elapsed_s": round(time.monotonic() - started, 2)})

    def log_gate(self, stage: str, verdict: str, reasons: list[str]) -> None:
        """A gate verdict with the COMPLETE reason list -- attempt_failed
        truncates feedback to the last three, so without this the earlier
        reasons exist nowhere in the log."""
        logger.log_event(self.project_dir, {
            "event": "gate", "chapter": self.file, "stage": stage,
            "verdict": verdict, "reasons": list(reasons),
            "round": self.patch_round()})

    def log_escalation(self, reason: str, detail: str = "") -> None:
        """One patch_escalated event, and its console line, for the full
        attempt that entered PATCH and is leaving the targeted path -- for
        the full-chapter retry, or, on `whipsaw`, for the needs-review stop.
        `reason` is one of patching.PATCH_ESCALATION_REASONS."""
        logger.log_event(self.project_dir, {
            "event": "patch_escalated", "chapter": self.file,
            "attempt": int(self.state["attempt"]) + 1, "reason": reason,
            **({"detail": detail} if detail else {})})
        outcome = ("chapter stops for review" if reason == "whipsaw"
                   else "full retranslation")
        print(f"{self.tag} [warn] patch escalated ({reason}) - {outcome}")

    def log_result(self, kind: str, **fields: Any) -> None:
        """The pipeline's reading of ONE model output: the verdict it
        accepted, the terms it proposed, the notes it kept. Tier 2, and
        unconditional -- this is what you want when model logging is off."""
        logger.log_event(self.project_dir, {"event": "result", "chapter": self.file,
                                       "kind": kind, **fields})

    def log_chunk(self, k: int, total: int, lo: int, hi: int, max_tokens: int,
                  attempt: int, outcome: str, problem: str = "") -> None:
        """Per-chunk bounds and outcome, so a multi-part chapter's packing
        and each part's corrective retry are readable without diffing
        prompts."""
        logger.log_event(self.project_dir, {
            "event": "chunk", "chapter": self.file, "index": k + 1, "total": total,
            "lo": lo + 1, "hi": hi, "max_tokens": max_tokens,
            "attempt": attempt, "outcome": outcome,
            **({"problem": problem} if problem else {}),
        })

    def log_feedback(self, stage: str) -> None:
        """The COMPLETE accumulated feedback history for this attempt, not
        the last three entries attempt_failed carries."""
        logger.log_event(self.project_dir, {
            "event": "feedback", "chapter": self.file, "stage": stage,
            "reasons": list(self.state["feedback"])})

    def balance_signals_section(self) -> str:
        """Render kept balance drift signals for the FAITH reviewer; empty
        when the counter found nothing worth flagging."""
        if not self.balance_signals:
            return ""
        return (
            "[Term Consistency Signals]\n"
            "Heuristic flags from the glossary balance script — the canonical "
            "rendering below was not found in the translation:\n"
            + "\n".join(f"- {item}" for item in self.balance_signals)
        )

    def build_ctx(self, translation_lines: list[str], feedback: str = "",
                  extra: dict[str, str] | None = None) -> dict[str, str]:
        ctx: dict[str, str] = {
            "source_lang": templates._lang_name(self.cfg.get("source_lang", "")),
            "target_lang": templates._lang_name(self.cfg.get("target_lang", "")),
            "chapter_title": str(self.fm.get("chapter_title", "")),
            "chapter_file": self.file,
            "line_count": str(len(self.source_lines)),
            "source_lines": json.dumps(self.source_lines, ensure_ascii=False),
            "translation_lines": json.dumps(translation_lines, ensure_ascii=False),
            "glossary": self.glossary_str,
            "feedback_section": feedback,
            "balance_signals_section": "",
            "speech_section": "",
            "style": self.style_summary,
            "background_section": templates.background_section(self.novel_background, self.recap_section),
        }
        if extra:
            ctx.update(extra)
        return ctx
