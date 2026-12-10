"""Tests for the migrate command and the migrations/ script chain.

Covers v001's behavior end to end against fixture templates (missing ->
copied, identical -> untouched, differing -> interactive consent: confirm
yes refreshes byte-equal to the shipped copy, confirm no keeps the user's
file, --force refreshes without ever prompting, --dry-run reports the
pending y/N choice and writes nothing; confirm=None auto-keeps with a
non-interactive warning; DEFAULTS materialized on disk while user values
survive; version stamped to the chain head; a second run is a byte-level
no-op), the maintenance pass on already-current projects (a confirmed
refresh keeps the head version and leaves config.json untouched, a declined one keeps the
user's template, --force finally acts without a version bump -- the
reported trap), the chain walker with fake steps (ascending application
order, version stamped after EACH step so a crash mid-chain resumes at the
failed step, a step's exception propagates instead of being swallowed,
the resolved confirm callable is handed to every step, an already-current
project runs no chain steps, a project newer than the chain is a CliError,
dry-run stays read-only), the y/N prompt parser itself (y/yes, n/no,
Enter as default No, the garbage re-ask loop, EOF -> No), the
missing-project CliError, v002's direct add-only materialize (user-set
values -- including ones already sitting under the new key names -- survive
verbatim, a file missing exactly the new keys gets them reported and
defaulted, a second identical run reports [] and writes nothing), and the
real package's chain() == [v001 ... vNNN] with current_version() == NNN, the
chain head (case 13k pins 18, the v018 head; v003's own behavior tests live in
tests/test_git.py; only the chain shape is pinned here, plus v004's
direct add-only materialize of min_term_occurrences mirroring the v002
cases, and v005's direct templates-only sync -- config.json never
touched; v006 is templates-only like v005, so only its chain shape and
exact DESCRIPTION are pinned; v007's recap-job materialize plus the
three-template sync has its own direct case AND a chain-walked v6-era
end-to-end case; v008's provider-array/consensus normalization plus the
consensus.md ship has its own direct case, and the case-1 full-chain
walk now ends at version 8 with array-shaped providers; v017's
delete-unmodified-leftovers contract has its own direct case in case 19,
because the chain-head check alone proves only that the step is discovered),
plus direct
sync_templates BOM cases: a dest whose only
difference from the shipped copy is a leading BOM is NOT drift (no prompt,
no report line, bytes untouched), while a genuinely drifted BOM'd dest
still refreshes to the shipped bytes after an accepted prompt, plus the
case a migration must never brick itself on: a project whose provider
blocks resolve no endpoint -- the state v016 itself writes, and the shape
an overlay-only project is in from the start -- still migrates to the
head, while an unparseable config.json is still refused.

cmd_migrate reads commands.support.TEMPLATES_SRC_DIR, migrations.chain, and (all
as module-global lookups at call time) commands.support._confirm_template_refresh,
so each is monkeypatched by attribute swap with orig/restore in
try/finally. Interactivity MUST be pinned explicitly: cmd_migrate decides
whether to consult the prompt at all with `sys.stdin.isatty()`, so
patched_confirm swaps BOTH the module global AND sys.stdin. Swapping only
the global leaves `confirm` bound to None under a piped stdin (CI, an agent
shell, any redirect), where sync_templates never prompts -- which made six
checks pass on a developer's terminal and fail everywhere else. The suite
is therefore now launch-independent. Cases whose cmd_migrate run must NOT
prompt use refuse_confirm, which raises if asked; pinning the TTY makes
those assertions stricter, not weaker. Direct sync_templates cases pass
`confirm=` explicitly and never depend on stdin. All fixtures live in
TemporaryDirectory sandboxes; repo assets are never touched. Since v003,
any real (non-dry-run) chain walk also turns the fixture into a git
repository and commits after the last step, so byte snapshots exclude the
.git/ directory: vcs.commit's clean-tree probe runs read-only git
plumbing that may touch .git internals without any project file changing.

Self-contained PASS/FAIL script (no pytest). scripts/translate.py and the
lib modules import pyyaml, requests, ebooklib and pillow, so run via uv
(deps declared inline below):

    uv run tests/test_migrate.py
"""

# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.31", "pyyaml>=6.0", "ebooklib>=0.18", "pillow>=10.0", "openai>=1.60", "anthropic>=1.0"]
# ///
import argparse
import builtins
import contextlib
import hashlib
import inspect
import io
import json
import sys
import tempfile
import types
from collections.abc import Callable
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "novel-translator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import config
import migrations
from migrations import v002, v004, v005, v006, v007, v008, v010, v011, v012, v013, v014, v015, v016, v017, v018, v019, v020, v021
from lib.commands import init as init_mod, support as support_mod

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


def run_migrate(ns: argparse.Namespace, project_dir: Path):
    """commands.init.cmd_migrate with stdout captured; returns (code, output,
    exc) -- code is None when the call raised (the caller asserts on exc)."""
    buf = io.StringIO()
    code: int | None = None
    exc: Exception | None = None
    try:
        with contextlib.redirect_stdout(buf):
            code = init_mod.cmd_migrate(ns, project_dir)
    except Exception as caught:
        exc = caught
    return code, buf.getvalue(), exc


def snapshot(root: Path) -> dict[str, bytes]:
    """Byte-exact contents of every file under root, keyed by relative path
    (proves a no-op run wrote nothing -- stronger than mtime on Windows).
    The .git/ directory is excluded: since v003 a chain-walked fixture is a
    git repository, and the read-only git plumbing vcs.commit runs for its
    clean-tree probe may touch .git internals without any project file
    changing. .gitignore stays in -- nothing in this suite rewrites it."""
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.relative_to(root).parts[0] != ".git"
    }


def refuse_confirm(question: str) -> bool:
    """Fake prompt for spots where the code under test must NOT ask: fails
    the check loudly instead of blocking on real console input."""
    raise AssertionError(f"confirm must not be called here (asked: {question!r})")


@contextlib.contextmanager
def patched_confirm(fake: Callable[[str], bool]):
    """Make one cmd_migrate run use `fake` as its template prompt, and pin the
    interactivity that decides whether the prompt is consulted AT ALL.

    Two swaps, both required. cmd_migrate resolves the prompt as a module
    global:

        confirm = support._confirm_template_refresh if sys.stdin.isatty() else None

    so swapping the global alone is not enough -- with a piped stdin (CI, an
    agent shell, any redirect) `confirm` binds to None and sync_templates
    takes its non-interactive branch, never calling the fake. That made six
    checks pass on a developer's terminal and fail everywhere else: the
    same suite was green or red purely on how it was launched. Pinning
    sys.stdin.isatty() alongside the global makes each case deterministic and
    matches the "never depend on whether this process happens to have a TTY"
    rule the file has always claimed.

    Mandatory everywhere a cmd_migrate run can reach a differing template.
    A `refuse_confirm` case is made STRICTER by the TTY pin, not weaker: the
    fake raises if asked, so asserting "must not prompt" still holds and now
    holds regardless of the runner. Every restore is in finally."""
    orig_fn = support_mod._confirm_template_refresh
    orig_stdin = sys.stdin
    support_mod._confirm_template_refresh = fake
    sys.stdin = types.SimpleNamespace(isatty=lambda: True)
    try:
        yield
    finally:
        support_mod._confirm_template_refresh = orig_fn
        sys.stdin = orig_stdin


FIXTURE_CFG = {
    "source_lang": "zh",
    "target_lang": "en",
    "tn_gap_chapters": 5,
    "providers": {"translator": {"base_url": "http://mine:9999/v1", "model": "m1"}},
}


def case_1_v001() -> None:
    """v001 against fixture templates: copy missing, keep identical, refresh
    differing only with consent (interactive y/N, --force, never on
    --dry-run); materialize DEFAULTS preserving user values; stamp the
    chain-head version; second run no-op; the already-current maintenance
    pass (trap fixed)."""
    HEAD = migrations.current_version()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        for name, body in (("a.md", "alpha\n"), ("b.md", "bravo\n"), ("c.md", "charlie\n")):
            (src / name).write_text(body, encoding="utf-8", newline="\n")

        def make_project(name: str) -> Path:
            proj = root / name
            (proj / "templates").mkdir(parents=True)
            (proj / "templates" / "a.md").write_text("alpha\n", encoding="utf-8", newline="\n")
            (proj / "templates" / "b.md").write_text("user-edited b\n", encoding="utf-8", newline="\n")
            (proj / "config.json").write_text(
                json.dumps(FIXTURE_CFG, indent=2) + "\n", encoding="utf-8"
            )
            return proj

        def make_current(name: str) -> tuple[Path, bytes]:
            """Fixture already at the chain head with a drifted b.md: takes
            the early already-current branch, exercising the maintenance
            pass."""
            cur = make_project(name)
            cfg = json.loads((cur / "config.json").read_text(encoding="utf-8"))
            cfg["version"] = HEAD
            raw = (json.dumps(cfg, indent=2) + "\n").encode("utf-8")
            (cur / "config.json").write_bytes(raw)
            return cur, raw

        ns = argparse.Namespace(dry_run=False, force=False)
        orig_tpl = support_mod.TEMPLATES_SRC_DIR
        support_mod.TEMPLATES_SRC_DIR = src
        try:
            proj = make_project("main")
            with patched_confirm(lambda question: False):
                code, out, exc = run_migrate(ns, proj)
            check("1a v001: first run exits 0 without error",
                  code == 0 and exc is None, f"code={code} exc={exc!r}")
            check("1b v001: missing c.md copied",
                  (proj / "templates" / "c.md").read_text(encoding="utf-8") == "charlie\n"
                  and "[ok] templates + c.md (new)" in out, f"out={out}")
            check("1c v001: identical a.md untouched",
                  (proj / "templates" / "a.md").read_text(encoding="utf-8") == "alpha\n")
            check("1d v001: differing b.md kept when the prompt is declined",
                  (proj / "templates" / "b.md").read_text(encoding="utf-8") == "user-edited b\n")
            check("1e v001: declined refresh reported as kept (your version)",
                  "[ok] templates ~ b.md kept (your version)" in out, f"out={out}")
            disk = json.loads((proj / "config.json").read_text(encoding="utf-8"))
            leftover = [k for k, v in disk.items()
                        if k in config.DEFAULTS and v == config.DEFAULTS[k]]
            check("1f v001->v016: migrating to the head leaves no DEFAULTS key "
                  "at its default value (v016 strips what the older steps "
                  "materialized; an authored value is never touched)",
                  not leftover, f"still_materialized={leftover}")
            check("1g v001: user value tn_gap_chapters preserved",
                  disk.get("tn_gap_chapters") == 5, f"tn_gap_chapters={disk.get('tn_gap_chapters')}")
            check("1h v001: user provider endpoint preserved",
                  disk["providers"]["translator"][0]["base_url"] == "http://mine:9999/v1"
                  and disk["providers"]["translator"][0]["model"] == "m1")
            check("1i v001: every provider job filled except characters, which "
                  "v021 drops so the job inherits glossary instead of freezing it",
                  sorted(disk["providers"])
                  == sorted(j for j in config.PROVIDER_JOBS if j != "characters"),
                  f"jobs={sorted(disk['providers'])}")
            check("1j chain: version stamped to the chain head",
                  disk.get("version") == HEAD,
                  f"version={disk.get('version')!r} head={HEAD}")
            check("1j2 chain: full walk leaves array-shaped providers with consensus "
                  "(characters absent by v021's design)",
                  all(isinstance(disk["providers"][job], list)
                      for job in config.PROVIDER_JOBS if job != "characters")
                  and len(disk["providers"]["consensus"]) == 1
                  and disk["providers"]["consensus"][0]["base_url"] == "http://mine:9999/v1",
                  f"consensus={disk['providers'].get('consensus')!r}")

            before = snapshot(proj)
            with patched_confirm(lambda question: False):
                code2, out2, exc2 = run_migrate(ns, proj)
            check("1k chain: second run is a no-op already at the head version",
                  code2 == 0 and exc2 is None
                  and f"already at version {HEAD}" in out2
                  and "kept (your version)" in out2,
                  f"code={code2} out={out2}")
            check("1l v001: second run wrote nothing (byte snapshot equal)",
                  snapshot(proj) == before)

            asked: list[str] = []

            def yes_confirm(question: str) -> bool:
                asked.append(question)
                return True

            yes = make_project("yes")
            with patched_confirm(yes_confirm):
                code_y, out_y, exc_y = run_migrate(ns, yes)
            check("1s v001: accepted prompt overwrites b.md byte-equal to the shipped copy",
                  code_y == 0 and exc_y is None
                  and (yes / "templates" / "b.md").read_bytes() == (src / "b.md").read_bytes()
                  and "[ok] templates ~ b.md refreshed" in out_y
                  and len(asked) == 1 and "b.md" in asked[0],
                  f"code={code_y} exc={exc_y!r} asked={asked!r} out={out_y}")

            force = make_project("force")
            with patched_confirm(refuse_confirm):
                code3, out3, exc3 = run_migrate(
                    argparse.Namespace(dry_run=False, force=True), force)
            check("1m v001: --force run exits 0 without ever prompting",
                  code3 == 0 and exc3 is None, f"code={code3} exc={exc3!r}")
            check("1n v001: --force overwrites b.md byte-equal to the shipped copy",
                  (force / "templates" / "b.md").read_bytes() == (src / "b.md").read_bytes()
                  and "[ok] templates ~ b.md refreshed (--force)" in out3, f"out={out3}")

            dry = make_project("dry")
            before_dry = snapshot(dry)
            with patched_confirm(refuse_confirm):
                code4, out4, exc4 = run_migrate(
                    argparse.Namespace(dry_run=True, force=False), dry)
            check("1o v001: --dry-run reports the would-be changes",
                  code4 == 0 and exc4 is None and "c.md (new)" in out4
                  and "config: materialized" in out4, f"code={code4} out={out4}")
            check("1o2 v001: --dry-run output is dry-run-marked",
                  "[dry-run] [ok] templates + c.md" in out4
                  and f"would migrate project: version 0 -> {HEAD}" in out4
                  and "applying" not in out4, f"out={out4}")
            check("1o3 v001: --dry-run reports the differing template as a pending y/N choice",
                  "[dry-run] [warn] templates ~ b.md differs from shipped "
                  "(y/N choice in a real run)" in out4
                  and "kept (your version)" not in out4, f"out={out4}")

            dryf = make_project("dryf")
            before_dryf = snapshot(dryf)
            codef, outf, excf = run_migrate(
                argparse.Namespace(dry_run=True, force=True), dryf)
            check("1o4 v001: --dry-run --force says force would overwrite",
                  codef == 0 and excf is None
                  and "[dry-run] [warn] templates ~ b.md differs from shipped "
                  "(--force would overwrite it)" in outf
                  and snapshot(dryf) == before_dryf, f"code={codef} out={outf}")
            dry_disk = json.loads((dry / "config.json").read_text(encoding="utf-8"))
            check("1p v001: --dry-run copies nothing and stamps nothing",
                  snapshot(dry) == before_dry and "version" not in dry_disk,
                  f"version={dry_disk.get('version')!r}")

            bare = root / "bare"
            bare.mkdir()
            (bare / "config.json").write_text(
                json.dumps(FIXTURE_CFG, indent=2) + "\n", encoding="utf-8"
            )
            with patched_confirm(refuse_confirm):
                run_migrate(argparse.Namespace(dry_run=True, force=False), bare)
            check("1q v001: --dry-run leaves a nonexistent templates/ uncreated",
                  not (bare / "templates").exists())
            with patched_confirm(refuse_confirm):
                code5, out5, exc5 = run_migrate(
                    argparse.Namespace(dry_run=False, force=False), bare)
            check("1r v001: real run creates templates/ and copies into it",
                  code5 == 0 and exc5 is None
                  and sorted(p.name for p in (bare / "templates").iterdir())
                  == ["a.md", "b.md", "c.md"],
                  f"code={code5} exc={exc5!r}")

            cur_yes, cfg_yes = make_current("cur-yes")
            with patched_confirm(lambda question: True):
                code6, out6, exc6 = run_migrate(ns, cur_yes)
            check("1t current: accepted prompt refreshes a drifted template",
                  code6 == 0 and exc6 is None
                  and f"already at version {HEAD}" in out6
                  and (cur_yes / "templates" / "b.md").read_bytes() == (src / "b.md").read_bytes()
                  and "[ok] templates ~ b.md refreshed" in out6, f"out={out6}")
            check("1t2 current: refresh is maintenance - version stays at the head, config untouched",
                  json.loads((cur_yes / "config.json").read_text(encoding="utf-8")).get("version") == HEAD
                  and (cur_yes / "config.json").read_bytes() == cfg_yes,
                  "config.json was modified by the maintenance pass")

            cur_no, _cfg_no = make_current("cur-no")
            with patched_confirm(lambda question: False):
                code7, out7, exc7 = run_migrate(ns, cur_no)
            check("1u current: declined prompt keeps the user's template",
                  code7 == 0 and exc7 is None
                  and f"already at version {HEAD}" in out7
                  and (cur_no / "templates" / "b.md").read_text(encoding="utf-8") == "user-edited b\n"
                  and "[ok] templates ~ b.md kept (your version)" in out7, f"out={out7}")

            cur_force, _cfg_f = make_current("cur-force")
            with patched_confirm(refuse_confirm):
                code8, out8, exc8 = run_migrate(
                    argparse.Namespace(dry_run=False, force=True), cur_force)
            check("1v current: --force refreshes without prompting (trap fixed)",
                  code8 == 0 and exc8 is None
                  and f"already at version {HEAD}" in out8
                  and (cur_force / "templates" / "b.md").read_bytes() == (src / "b.md").read_bytes()
                  and "[ok] templates ~ b.md refreshed (--force)" in out8, f"out={out8}")

            none_proj, _cfg_n = make_current("cur-none")
            lines = migrations.common.sync_templates(
                none_proj, src, dry_run=False, force=False, confirm=None)
            check("1w sync: confirm=None auto-keeps with the non-interactive hint",
                  (none_proj / "templates" / "b.md").read_text(encoding="utf-8") == "user-edited b\n"
                  and lines == [
                      "[warn] templates ~ b.md differs from shipped - kept yours "
                      "(non-interactive; --force to overwrite)",
                      "[ok] templates + c.md (new)",
                  ],
                  f"lines={lines}")
        finally:
            support_mod.TEMPLATES_SRC_DIR = orig_tpl


def case_2_walker() -> None:
    """The chain walker with fake steps: ascending order, per-step version
    stamping, crash propagation, confirm pass-through, already-current,
    newer-than-chain, dry-run.

    cmd_migrate must require nothing on the namespace beyond dry_run/force
    (the real parser adds --project, but the command itself cannot depend on
    it), and a step's arbitrary exception must propagate: main() maps
    CliError to exit 2, but swallowing a step crash would fake a migration
    that never completed. The already-current branch now runs the template
    maintenance pass (covered in case 1); with the real TEMPLATES_SRC_DIR
    that only ever copies MISSING shipped templates, which never prompt."""
    def make_step(version: int, fail: bool = False):
        def migrate(project_dir, templates_src, dry_run=False, force=False, confirm=None):
            if not dry_run:
                with (project_dir / "marker.txt").open("a", encoding="utf-8") as fh:
                    fh.write(f"v{version} ")
            if fail:
                raise RuntimeError(f"boom v{version}")
            return [f"[ok] fake step v{version}"]
        return types.SimpleNamespace(
            VERSION=version, DESCRIPTION=f"fake v{version}", migrate=migrate)

    def make_project(td: str, version: int | None = None) -> Path:
        root = Path(td)
        cfg = {"source_lang": "zh", "target_lang": "en", "providers": {}}
        if version is not None:
            cfg["version"] = version
        (root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return root

    def with_chain(steps, ns, root):
        orig = migrations.chain
        migrations.chain = lambda: list(steps)
        try:
            return run_migrate(ns, root)
        finally:
            migrations.chain = orig

    ns = argparse.Namespace(dry_run=False, force=False)

    with tempfile.TemporaryDirectory() as td:
        root = make_project(td)
        code, out, exc = with_chain([make_step(2), make_step(3)], ns, root)
        disk = json.loads((root / "config.json").read_text(encoding="utf-8"))
        check("2a walker: both fake steps applied, exit 0",
              code == 0 and exc is None, f"code={code} exc={exc!r}")
        check("2b walker: steps run in ascending version order",
              (root / "marker.txt").read_text(encoding="utf-8") == "v2 v3 ")
        check("2c walker: version stamped to the last applied step",
              disk.get("version") == 3, f"version={disk.get('version')!r}")

    with tempfile.TemporaryDirectory() as td:
        root = make_project(td)
        code, out, exc = with_chain([make_step(2), make_step(3, fail=True)], ns, root)
        disk = json.loads((root / "config.json").read_text(encoding="utf-8"))
        check("2d walker: a failing step's exception propagates (not swallowed)",
              isinstance(exc, RuntimeError) and "boom v3" in str(exc), f"exc={exc!r}")
        check("2e walker: crash mid-chain leaves version at the last COMPLETED step",
              disk.get("version") == 2, f"version={disk.get('version')!r}")

    with tempfile.TemporaryDirectory() as td:
        root = make_project(td, version=3)
        code, out, exc = with_chain([make_step(2), make_step(3)], ns, root)
        check("2f walker: already-current project runs no chain steps",
              code == 0 and exc is None and not (root / "marker.txt").exists()
              and "already at version 3" in out, f"code={code} out={out}")

    with tempfile.TemporaryDirectory() as td:
        root = make_project(td, version=4)
        code, out, exc = with_chain([make_step(2), make_step(3)], ns, root)
        check("2g walker: project newer than the chain -> CliError",
              isinstance(exc, support_mod.CliError) and "newer" in str(exc), f"exc={exc!r}")

    with tempfile.TemporaryDirectory() as td:
        root = make_project(td)
        code, out, exc = with_chain(
            [make_step(2), make_step(3)], argparse.Namespace(dry_run=True, force=False), root)
        disk = json.loads((root / "config.json").read_text(encoding="utf-8"))
        check("2h walker: dry-run stays read-only (steps ran, nothing written)",
              code == 0 and exc is None and "would apply v002" in out
              and "[dry-run] [ok] fake step v2" in out
              and not (root / "marker.txt").exists() and "version" not in disk,
              f"code={code} out={out} disk={disk}")

    with tempfile.TemporaryDirectory() as td:
        root = make_project(td)
        received: list = []

        def probe(project_dir, templates_src, dry_run=False, force=False, confirm=None):
            received.append(confirm)
            return []

        step = types.SimpleNamespace(VERSION=2, DESCRIPTION="probe", migrate=probe)

        def sentinel(question: str) -> bool:
            return False

        orig_fn = support_mod._confirm_template_refresh
        orig_stdin = sys.stdin
        support_mod._confirm_template_refresh = sentinel
        sys.stdin = types.SimpleNamespace(isatty=lambda: True)
        try:
            with_chain([step], ns, root)
        finally:
            support_mod._confirm_template_refresh = orig_fn
            sys.stdin = orig_stdin
        check("2i walker: the resolved confirm callable is passed to each step",
              received == [sentinel], f"received={received!r}")


def case_3_not_a_project() -> None:
    """migrate on a directory without config.json -> CliError (exit 2)."""
    with tempfile.TemporaryDirectory() as td:
        code, out, exc = run_migrate(
            argparse.Namespace(dry_run=False, force=False), Path(td))
        check("3a no project: CliError raised",
              isinstance(exc, support_mod.CliError), f"exc={exc!r}")
        check("3b no project: message points at init",
              exc is not None and "init" in str(exc), f"exc={exc}")


def case_4_real_chain() -> None:
    """The real migrations package: exactly v001..vNNN with VERSIONs 1..NNN
    (the assertions below derive the head from migrations.current_version(), so
    adding a step does not stale this docstring). v003's behavior is covered in
    tests/test_git.py, v004's in case 7, v005's in case 8, v007's in case 9,
    v008's in case 11, v010's in case 12; only the chain shape is pinned here."""
    steps = migrations.chain()
    check("4a real chain: every step v001..vNNN, VERSIONs 1..NNN",
          len(steps) == migrations.current_version()
          and [s.VERSION for s in steps] == list(range(1, len(steps) + 1))
          and [s.__name__[-4:] for s in steps]
          == [f"v{i:03d}" for i in range(1, len(steps) + 1)],
          f"steps={[getattr(s, '__name__', s) for s in steps]}")
    check("4b real chain: every step exposes DESCRIPTION and callable migrate",
          len(steps) >= 8
          and all(isinstance(s.DESCRIPTION, str) for s in steps)
          and all(callable(s.migrate) for s in steps))
    check("4c real chain: v003's DESCRIPTION string is exact",
          steps[2].DESCRIPTION == "git history: materialize git_commits default, "
          "init the project repo",
          f"DESCRIPTION={steps[2].DESCRIPTION!r}")
    check("4c2 real chain: v004's DESCRIPTION string is exact",
          steps[3].DESCRIPTION == "add min_term_occurrences "
          "(novel-wide significance gate for glossary expansion)",
          f"DESCRIPTION={steps[3].DESCRIPTION!r}")
    check("4c3 real chain: v005's DESCRIPTION string is exact",
          steps[4].DESCRIPTION == "restrict glossary terms to named entities, "
          "named actions, and name-bound titles",
          f"DESCRIPTION={steps[4].DESCRIPTION!r}")
    check("4c4 real chain: v006's DESCRIPTION string is exact",
          steps[5].DESCRIPTION == "transliterated measurement units: "
          "conversion-note guidance and the guide-only unit category",
          f"DESCRIPTION={steps[5].DESCRIPTION!r}")
    check("4c5 real chain: v007's DESCRIPTION string is exact",
          steps[6].DESCRIPTION == "materialize the recap provider job; "
          "ship recap.md and notes_review.md; refresh tn_generate.md",
          f"DESCRIPTION={steps[6].DESCRIPTION!r}")
    check("4c6 real chain: v008's DESCRIPTION string is exact",
          steps[7].DESCRIPTION == "provider arrays + the consensus job "
          "(multi-model consensus); ship consensus.md",
          f"DESCRIPTION={steps[7].DESCRIPTION!r}")
    check("4d real chain: current_version() == head VERSION",
          migrations.current_version() == steps[-1].VERSION)


def case_5_confirm_prompt() -> None:
    """Direct unit checks of the y/N parser in
    commands.support._confirm_template_refresh: y/yes -> True; n/no/Enter -> False
    (default keep); garbage re-asks until understood; EOF counts as No.
    builtins.input is swapped with orig/restore in try/finally, so no real
    console is ever touched."""
    def ask(question: str, responses: list[str]):
        """Call the prompt with builtins.input popping canned responses (an
        exhausted queue raises EOFError, like a closed stdin). Returns
        (answer, prompts, printed) so callers can assert on the re-ask
        loop's feedback too."""
        prompts: list[str] = []
        queue = iter(responses)
        buf = io.StringIO()

        def fake_input(prompt: str = "") -> str:
            prompts.append(prompt)
            try:
                return next(queue)
            except StopIteration:
                raise EOFError from None

        orig = builtins.input
        builtins.input = fake_input
        try:
            with contextlib.redirect_stdout(buf):
                answer = support_mod._confirm_template_refresh(question)
        finally:
            builtins.input = orig
        return answer, prompts, buf.getvalue()

    answer, prompts, _printed = ask("refresh b.md?", ["y"])
    check("5a prompt: 'y' answers yes, question suffixed with [y/N]",
          answer is True and prompts == ["refresh b.md? [y/N] "],
          f"answer={answer!r} prompts={prompts!r}")
    answer, _prompts, _printed = ask("refresh b.md?", ["no"])
    check("5b prompt: 'no' answers no", answer is False, f"answer={answer!r}")
    answer, _prompts, _printed = ask("refresh b.md?", [""])
    check("5c prompt: bare Enter answers no (default keep)",
          answer is False, f"answer={answer!r}")
    answer, prompts, printed = ask("refresh b.md?", ["banana", "y"])
    check("5d prompt: garbage re-asks until y/yes",
          answer is True and len(prompts) == 2 and "please answer y or n" in printed,
          f"answer={answer!r} prompts={prompts!r} printed={printed!r}")
    answer, _prompts, _printed = ask("refresh b.md?", [])
    check("5e prompt: EOF on stdin answers no",
          answer is False, f"answer={answer!r}")


def case_6_v002() -> None:
    """v002.migrate called directly (no cmd_migrate, no version stamping):
    materializing the two new review defaults into a v1-era config.json is
    strictly add-only -- user-set values, including ones already sitting
    under the new key names, survive verbatim; a file missing exactly those
    keys gets the "[ok] config: materialized 2 new key(s)" report and the
    defaults; every DEFAULTS key ends up on disk; a second identical call
    reports [] and leaves the file bytes untouched."""
    def make_v1_project(root: Path, name: str, user_sets_new_keys: bool) -> Path:
        """A file as v001 left it: every DEFAULTS key of that era present
        (only review_batch_size / review_report_path are new in v002), a
        user-tuned max_attempts, a minimal translator provider block, and
        version stamped to 1."""
        proj = root / name
        proj.mkdir()
        cfg = {k: v for k, v in config.DEFAULTS.items()
               if k not in ("review_batch_size", "review_report_path")}
        cfg.update({
            "source_lang": "zh",
            "target_lang": "en",
            "max_attempts": 9,
            "version": 1,
            "providers": {"translator": {"base_url": "http://mine:9999/v1",
                                         "model": "m1"}},
        })
        if user_sets_new_keys:
            cfg["review_batch_size"] = 100
            cfg["review_report_path"] = "custom-report.md"
        (proj / "config.json").write_text(
            json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()

        proj = make_v1_project(root, "user-wins", user_sets_new_keys=True)
        lines = v002.migrate(proj, src)
        check("6a v002: nothing new to add -> provider-normalize report only",
              lines == ["[ok] config: provider blocks normalized (no new top-level keys)"],
              f"lines={lines!r}")
        disk = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("6b v002: user-set review_batch_size / review_report_path survive verbatim",
              disk.get("review_batch_size") == 100
              and disk.get("review_report_path") == "custom-report.md",
              f"review_batch_size={disk.get('review_batch_size')!r} "
              f"review_report_path={disk.get('review_report_path')!r}")
        check("6c v002: other user-set default survives (max_attempts == 9)",
              disk.get("max_attempts") == 9, f"max_attempts={disk.get('max_attempts')!r}")
        missing = [k for k in config.DEFAULTS if k not in disk]
        check("6d v002: every config.DEFAULTS key present on disk afterwards",
              not missing, f"missing={missing}")
        check("6e v002: the step itself never moves the version stamp",
              disk.get("version") == 1, f"version={disk.get('version')!r}")

        fresh = make_v1_project(root, "fresh", user_sets_new_keys=False)
        lines_f = v002.migrate(fresh, src)
        check("6f v002: materializes exactly 2 new key(s), named in the report",
              lines_f == ["[ok] config: materialized 2 new key(s): "
                          "review_batch_size, review_report_path"],
              f"lines={lines_f!r}")
        disk_f = json.loads((fresh / "config.json").read_text(encoding="utf-8"))
        check("6g v002: new defaults land (40 / review-report.md)",
              disk_f.get("review_batch_size") == 40
              and disk_f.get("review_report_path") == "review-report.md",
              f"review_batch_size={disk_f.get('review_batch_size')!r} "
              f"review_report_path={disk_f.get('review_report_path')!r}")

        before = snapshot(proj)
        again = v002.migrate(proj, src)
        check("6h v002: second identical call returns []",
              again == [], f"lines={again!r}")
        check("6i v002: second call wrote nothing (byte snapshot equal)",
              snapshot(proj) == before)


def case_7_v004() -> None:
    """v004.migrate called directly (no cmd_migrate, no version stamping),
    mirroring the v002 cases: materializing the novel-wide significance
    gate default into a v3-era config.json is strictly add-only -- a
    user-set min_term_occurrences survives verbatim, a file missing
    exactly that key gets the "[ok] config: materialized 1 new key(s)"
    report naming it, the step also syncs templates like v003 did, every
    DEFAULTS key ends up on disk, the step itself never moves the version
    stamp, and a second identical call reports [] and writes nothing."""
    def make_v3_project(root: Path, name: str, user_sets_new_key: bool) -> Path:
        """A file as v003 left it: every DEFAULTS key of that era present
        (only min_term_occurrences is new in v004), a user-tuned
        max_attempts, a minimal translator provider block, and version
        stamped to 3."""
        proj = root / name
        proj.mkdir()
        cfg = {k: v for k, v in config.DEFAULTS.items()
               if k != "min_term_occurrences"}
        cfg.update({
            "source_lang": "zh",
            "target_lang": "en",
            "max_attempts": 9,
            "version": 3,
            "providers": {"translator": {"base_url": "http://mine:9999/v1",
                                         "model": "m1"}},
        })
        if user_sets_new_key:
            cfg["min_term_occurrences"] = 7
        (proj / "config.json").write_text(
            json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        (src / "extra.md").write_text("extra template\n", encoding="utf-8",
                                      newline="\n")

        proj = make_v3_project(root, "user-wins", user_sets_new_key=True)
        lines = v004.migrate(proj, src)
        check("7a v004: user value -> no materialize line (provider-normalize report)",
              lines == ["[ok] config: provider blocks normalized "
                        "(no new top-level keys)",
                        "[ok] templates + extra.md (new)"], f"lines={lines!r}")
        disk = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("7b v004: user-set min_term_occurrences 7 survives verbatim",
              disk.get("min_term_occurrences") == 7,
              f"min_term_occurrences={disk.get('min_term_occurrences')!r}")
        check("7c v004: other user-set default survives (max_attempts == 9)",
              disk.get("max_attempts") == 9, f"max_attempts={disk.get('max_attempts')!r}")

        fresh = make_v3_project(root, "fresh", user_sets_new_key=False)
        lines_f = v004.migrate(fresh, src)
        check("7d v004: materializes exactly 1 new key, named in the report",
              lines_f == ["[ok] config: materialized 1 new key(s): "
                          "min_term_occurrences",
                          "[ok] templates + extra.md (new)"],
              f"lines={lines_f!r}")
        disk_f = json.loads((fresh / "config.json").read_text(encoding="utf-8"))
        check("7e v004: the new default lands on disk",
              disk_f.get("min_term_occurrences")
              == config.DEFAULTS["min_term_occurrences"] == 3,
              f"min_term_occurrences={disk_f.get('min_term_occurrences')!r}")
        missing = [k for k in config.DEFAULTS if k not in disk_f]
        check("7f v004: every config.DEFAULTS key present on disk afterwards",
              not missing, f"missing={missing}")
        check("7g v004: the step itself never moves the version stamp",
              disk_f.get("version") == 3, f"version={disk_f.get('version')!r}")

        before = snapshot(fresh)
        again = v004.migrate(fresh, src)
        check("7h v004: second identical call returns []",
              again == [], f"lines={again!r}")
        check("7i v004: second call wrote nothing (byte snapshot equal)",
              snapshot(fresh) == before)


def case_8_v005() -> None:
    """v005.migrate called directly (no cmd_migrate, no version stamping):
    the templates-only step. A project whose config.json is already the
    current merged form is never materialized (bytes unchanged, no
    "[ok] config" line, version stamp untouched), and neither is a sparse
    pre-merge file -- config.json is not v005's business at all. A template
    missing from the project is copied ("[ok] templates + <name> (new)"),
    one drifted from the shipped copy is refreshed with --force and kept
    (with the non-interactive warning) when confirm=None, and a second run
    over the refreshed result reports [] and writes nothing (idempotent)."""
    def make_current_project(root: Path, name: str) -> Path:
        """A project as any v004-era init/migration left it: config.json
        already in the current merged form (every DEFAULTS key plus full
        provider blocks, user-tuned max_attempts surviving the merge) with
        the version stamped to 4, and a templates/ dir holding one
        identical and one user-edited copy."""
        proj = root / name
        proj.mkdir()
        (proj / "config.json").write_text(
            json.dumps({
                "source_lang": "zh",
                "target_lang": "en",
                "max_attempts": 9,
                "version": 4,
                "providers": {"translator": {"base_url": "http://mine:9999/v1",
                                             "model": "m1"}},
            }, indent=2) + "\n", encoding="utf-8")
        config.save_config(proj, config.load_config(proj))
        tdir = proj / "templates"
        tdir.mkdir()
        (tdir / "same.md").write_text("identical\n", encoding="utf-8",
                                      newline="\n")
        (tdir / "drift.md").write_text("user-edited drift\n", encoding="utf-8",
                                       newline="\n")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        (src / "drift.md").write_text("shipped drift\n", encoding="utf-8",
                                      newline="\n")
        (src / "same.md").write_text("identical\n", encoding="utf-8",
                                     newline="\n")
        (src / "fresh.md").write_text("newly shipped\n", encoding="utf-8",
                                      newline="\n")

        proj = make_current_project(root, "main")
        cfg_bytes = (proj / "config.json").read_bytes()
        lines = v005.migrate(proj, src)
        check("8a v005: report is templates-only, config.json never touched",
              lines == ["[warn] templates ~ drift.md differs from shipped - "
                        "kept yours (non-interactive; --force to overwrite)",
                        "[ok] templates + fresh.md (new)"], f"lines={lines!r}")
        check("8b v005: config.json bytes unchanged (never materialized)",
              (proj / "config.json").read_bytes() == cfg_bytes)
        disk = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("8c v005: version stamp untouched",
              disk.get("version") == 4, f"version={disk.get('version')!r}")
        check("8d v005: drifted template kept, missing one copied",
              (proj / "templates" / "drift.md").read_text(encoding="utf-8")
              == "user-edited drift\n"
              and (proj / "templates" / "fresh.md").read_text(encoding="utf-8")
              == "newly shipped\n")

        lines_f = v005.migrate(proj, src, force=True)
        check("8e v005: --force refreshes the drifted template",
              lines_f == ["[ok] templates ~ drift.md refreshed (--force)"]
              and (proj / "templates" / "drift.md").read_bytes()
              == (src / "drift.md").read_bytes(), f"lines={lines_f!r}")
        check("8f v005: --force still never touches config.json",
              (proj / "config.json").read_bytes() == cfg_bytes)

        before = snapshot(proj)
        again = v005.migrate(proj, src)
        check("8g v005: second identical call returns []",
              again == [], f"lines={again!r}")
        check("8h v005: second call wrote nothing (byte snapshot equal)",
              snapshot(proj) == before)

        sparse = root / "sparse"
        sparse.mkdir()
        (sparse / "config.json").write_text(
            json.dumps({"source_lang": "zh", "target_lang": "en",
                        "providers": {}}, indent=2) + "\n", encoding="utf-8")
        sparse_bytes = (sparse / "config.json").read_bytes()
        lines_s = v005.migrate(sparse, src)
        check("8i v005: a sparse pre-merge config stays untouched",
              lines_s == ["[ok] templates + drift.md (new)",
                          "[ok] templates + fresh.md (new)",
                          "[ok] templates + same.md (new)"]
              and (sparse / "config.json").read_bytes() == sparse_bytes,
              f"lines={lines_s!r}")


def case_9_v007() -> None:
    """v007 called directly AND chain-walked end to end.

    Direct (no cmd_migrate, no version stamping): a v6-era config.json
    (every DEFAULTS key -- v007 adds none -- full provider blocks for every
    v6-era job, user-tuned max_attempts, version 6) gains the recap
    provider block through materialize_config's provider normalization
    (report: "provider blocks normalized", no materialize-count line since
    no top-level key is new; the omitted recap job inherits the project's
    translator block per the documented rule, so its custom endpoint
    survives). The three template changes land: recap.md and
    notes_review.md copied as "(new)", a drifted tn_generate.md refreshed
    with --force and kept with the non-interactive warning at confirm=None.
    The step never moves the version stamp, and a second identical call
    over the fully-synced result reports [] and writes nothing.

    Chain-walked (cmd_migrate): a v6-era project applies v007 then v008
    (the version gate skips v001-v006), stamps 8, and syncs the drifted
    tn_generate.md byte-equal to the shipped copy after one accepted
    prompt; --dry-run reports the same would-be changes ("version 6 -> 8")
    while writing nothing."""
    def make_v6_project(root: Path, name: str) -> Path:
        """A project as v006 left it: every DEFAULTS key (v007 adds none),
        full provider blocks for every v6-era job EXCEPT recap (the one
        v007 materializes -- an omitted job inherits the translator block),
        a user-tuned max_attempts, version stamped to 6, and a templates/
        dir holding the v6-era tn_generate.md (drifted after v007's
        rewrite) but neither recap.md nor notes_review.md."""
        proj = root / name
        proj.mkdir()
        cfg = dict(config.DEFAULTS)
        cfg.update({
            "source_lang": "zh",
            "target_lang": "en",
            "max_attempts": 9,
            "version": 6,
            "providers": {
                job: {**config.PROVIDER_DEFAULTS[job],
                      "base_url": "http://mine:9999/v1", "model": "m1"}
                for job in config.PROVIDER_JOBS if job != "recap"
            },
        })
        (proj / "config.json").write_text(
            json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        tdir = proj / "templates"
        tdir.mkdir()
        (tdir / "tn_generate.md").write_text(
            "v6-era tn prompt\n", encoding="utf-8", newline="\n")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        (src / "recap.md").write_text("v7 recap prompt\n", encoding="utf-8",
                                      newline="\n")
        (src / "notes_review.md").write_text("v7 notes review prompt\n",
                                             encoding="utf-8", newline="\n")
        (src / "tn_generate.md").write_text("v7 tn prompt\n", encoding="utf-8",
                                            newline="\n")

        proj = make_v6_project(root, "direct")
        lines = v007.migrate(proj, src)
        check("9a v007: recap job materialized, both templates added, drift kept",
              lines == ["[ok] config: provider blocks normalized (no new top-level keys)",
                        "[ok] templates + notes_review.md (new)",
                        "[ok] templates + recap.md (new)",
                        "[warn] templates ~ tn_generate.md differs from shipped - "
                        "kept yours (non-interactive; --force to overwrite)"],
              f"lines={lines!r}")
        disk = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("9b v007: every provider job present afterwards, recap included",
              sorted(disk["providers"]) == sorted(config.PROVIDER_JOBS),
              f"jobs={sorted(disk['providers'])}")
        check("9c v007: materialized recap job inherits the translator block",
              disk["providers"]["recap"][0]["base_url"] == "http://mine:9999/v1"
              and disk["providers"]["recap"][0]["model"] == "m1"
              and disk["providers"]["recap"][0]["temperature"] == 0.7,
              f"recap={disk['providers'].get('recap')!r}")
        check("9d v007: user-set max_attempts survives the materialize",
              disk.get("max_attempts") == 9, f"max_attempts={disk.get('max_attempts')!r}")
        check("9e v007: the step itself never moves the version stamp",
              disk.get("version") == 6, f"version={disk.get('version')!r}")
        check("9f v007: new templates copied, drifted copy kept at confirm=None",
              (proj / "templates" / "recap.md").read_text(encoding="utf-8") == "v7 recap prompt\n"
              and (proj / "templates" / "notes_review.md").read_text(encoding="utf-8")
              == "v7 notes review prompt\n"
              and (proj / "templates" / "tn_generate.md").read_text(encoding="utf-8")
              == "v6-era tn prompt\n")

        cfg_bytes = (proj / "config.json").read_bytes()
        lines_f = v007.migrate(proj, src, force=True)
        check("9g v007: --force refreshes the drifted tn_generate.md",
              lines_f == ["[ok] templates ~ tn_generate.md refreshed (--force)"]
              and (proj / "templates" / "tn_generate.md").read_bytes()
              == (src / "tn_generate.md").read_bytes(), f"lines={lines_f!r}")
        check("9h v007: --force leaves the already-merged config alone",
              (proj / "config.json").read_bytes() == cfg_bytes)

        before = snapshot(proj)
        again = v007.migrate(proj, src)
        check("9i v007: second identical call returns []",
              again == [], f"lines={again!r}")
        check("9j v007: second call wrote nothing (byte snapshot equal)",
              snapshot(proj) == before)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        for name, body in (("recap.md", "v7 recap prompt\n"),
                           ("notes_review.md", "v7 notes review prompt\n"),
                           ("tn_generate.md", "v7 tn prompt\n")):
            (src / name).write_text(body, encoding="utf-8", newline="\n")

        ns = argparse.Namespace(dry_run=False, force=False)
        orig_tpl = support_mod.TEMPLATES_SRC_DIR
        support_mod.TEMPLATES_SRC_DIR = src
        try:
            asked: list[str] = []

            def yes_confirm(question: str) -> bool:
                asked.append(question)
                return True

            full = make_v6_project(root, "full")
            with patched_confirm(yes_confirm):
                code, out, exc = run_migrate(ns, full)
            disk = json.loads((full / "config.json").read_text(encoding="utf-8"))
            head = migrations.current_version()
            expected_steps = head - 6
            check(f"9k v007: chain-walked v6 project applies v007..v{head:03d}, exit 0",
                  code == 0 and exc is None and "applying v007" in out
                  and f"applying v{head:03d}" in out and "applying v006" not in out
                  and len([ln for ln in out.splitlines() if ln.startswith("[migrate]")]) == expected_steps,
                  f"code={code} exc={exc!r} out={out}")
            check(f"9l v007: version stamped to {head} with the recap job materialized "
                  "(characters absent by v021's design)",
                  disk.get("version") == head
                  and sorted(disk["providers"])
                  == sorted(j for j in config.PROVIDER_JOBS if j != "characters"),
                  f"version={disk.get('version')!r}")
            check("9m v007: drifted tn_generate.md refreshed byte-equal after one prompt",
                  (full / "templates" / "tn_generate.md").read_bytes()
                  == (src / "tn_generate.md").read_bytes()
                  and (full / "templates" / "recap.md").read_text(encoding="utf-8")
                  == "v7 recap prompt\n"
                  and (full / "templates" / "notes_review.md").read_text(encoding="utf-8")
                  == "v7 notes review prompt\n"
                  and len(asked) == 1 and "tn_generate.md" in asked[0],
                  f"asked={asked!r}")

            dry = make_v6_project(root, "dry")
            before_dry = snapshot(dry)
            with patched_confirm(refuse_confirm):
                code_d, out_d, exc_d = run_migrate(
                    argparse.Namespace(dry_run=True, force=False), dry)
            dry_disk = json.loads((dry / "config.json").read_text(encoding="utf-8"))
            check("9n v007: --dry-run reports the recap materialize and both templates",
                  code_d == 0 and exc_d is None
                  and "[dry-run] [ok] config: provider blocks normalized" in out_d
                  and "[dry-run] [ok] templates + recap.md (new)" in out_d
                  and "[dry-run] [ok] templates + notes_review.md (new)" in out_d
                  and f"would migrate project: version 6 -> {head}" in out_d,
                  f"code={code_d} exc={exc_d!r} out={out_d}")
            check("9o v007: --dry-run writes nothing (byte snapshot, version, templates)",
                  snapshot(dry) == before_dry and dry_disk.get("version") == 6
                  and not (dry / "templates" / "recap.md").exists(),
                  f"version={dry_disk.get('version')!r}")
        finally:
            support_mod.TEMPLATES_SRC_DIR = orig_tpl


def case_10_sync_bom() -> None:
    """Direct sync_templates calls (the case-1w precedent): the drift
    comparison is BOM-blind on both sides. A dest whose only difference
    from the shipped copy is a leading EF BB BF is identical -- no prompt
    fires (refuse_confirm would raise the check loudly), no report line,
    bytes unchanged, BOM preserved. A BOM'd dest that ALSO drifted textually
    still prompts and refreshes to the shipped bytes (BOM stripped)."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        (src / "a.md").write_text("alpha\n", encoding="utf-8", newline="\n")

        quiet = root / "quiet"
        (quiet / "templates").mkdir(parents=True)
        bom_alpha = b"\xef\xbb\xbf" + b"alpha\n"
        (quiet / "templates" / "a.md").write_bytes(bom_alpha)
        lines = migrations.common.sync_templates(
            quiet, src, dry_run=False, force=False, confirm=refuse_confirm)
        check("10a sync: BOM-only dest difference is not drift (no prompt, no line)",
              lines == []
              and (quiet / "templates" / "a.md").read_bytes() == bom_alpha,
              f"lines={lines!r}")

        drift = root / "drift"
        (drift / "templates").mkdir(parents=True)
        (drift / "templates" / "a.md").write_bytes(b"\xef\xbb\xbf" + b"user drift\n")
        asked: list[str] = []

        def yes_confirm(question: str) -> bool:
            asked.append(question)
            return True

        lines_d = migrations.common.sync_templates(
            drift, src, dry_run=False, force=False, confirm=yes_confirm)
        check("10b sync: BOM'd drifted dest refreshes to the shipped bytes",
              lines_d == ["[ok] templates ~ a.md refreshed"]
              and (drift / "templates" / "a.md").read_bytes()
              == (src / "a.md").read_bytes()
              and len(asked) == 1 and "a.md" in asked[0],
              f"lines={lines_d!r} asked={asked!r}")


def case_11_v008() -> None:
    """v008 called directly: the provider-array + consensus normalization
    and the consensus.md ship, modeled on case_9's v007 coverage.

    A v7-era project (dict-shaped provider blocks, some jobs omitted,
    version 7) is normalized into the array form through materialize_config
    (report: "provider blocks normalized", no materialize-count line since
    no top-level key is new): every providers.<job> on disk becomes a list,
    user values survive verbatim inside their blocks, the omitted
    glossary/recap/profile jobs inherit the translator's list element-wise
    at their own defaults, and the omitted consensus job materializes as
    exactly one block inheriting the user translator base_url at the
    consensus temperature 0.2. consensus.md is shipped as "(new)". The step
    never moves the version stamp; a second identical call over the
    normalized result reports [] and writes nothing (idempotent); a
    --dry-run variant leaves the on-disk config dict-shaped and untouched.
    (The full v001->vNNN chain walk -- a version-0 project ending array-shaped --
    is pinned in case 1, check 1j2.)"""
    def make_v7_project(root: Path, name: str) -> Path:
        """A project as v007 left it: every DEFAULTS key (v008 adds none),
        minimal user-authored DICT-shaped provider blocks (base_url + model
        only -- sampling knobs unauthored, so the v008 inheritance semantics
        show: omitted jobs get their OWN defaults, not the translator's)
        for translator/reviewer/annotator only (glossary/recap/profile
        omitted -> inherit the translator's list; the consensus job did not
        exist in the v7 era), a user-tuned max_attempts, version stamped to
        7, and a templates/ dir without consensus.md."""
        proj = root / name
        proj.mkdir()
        cfg = dict(config.DEFAULTS)
        cfg.update({
            "source_lang": "zh",
            "target_lang": "en",
            "max_attempts": 9,
            "version": 7,
            "providers": {
                job: {"base_url": "http://mine:9999/v1", "model": "m1"}
                for job in ("translator", "reviewer", "annotator")
            },
        })
        (proj / "config.json").write_text(
            json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        tdir = proj / "templates"
        tdir.mkdir()
        (tdir / "translation.md").write_text("v7 translation prompt\n",
                                             encoding="utf-8", newline="\n")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        (src / "consensus.md").write_text("v8 consensus prompt\n",
                                          encoding="utf-8", newline="\n")
        (src / "translation.md").write_text("v7 translation prompt\n",
                                            encoding="utf-8", newline="\n")

        proj = make_v7_project(root, "direct")
        lines = v008.migrate(proj, src)
        check("11a v008: provider blocks normalized + consensus.md shipped",
              lines == ["[ok] config: provider blocks normalized (no new top-level keys)",
                        "[ok] templates + consensus.md (new)"],
              f"lines={lines!r}")
        disk = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("11b v008: every providers.<job> on disk is a list of blocks",
              all(isinstance(value, list) and value
                  and all(isinstance(el, dict) for el in value)
                  for value in disk["providers"].values()),
              f"providers={ {k: type(v).__name__ for k, v in disk['providers'].items()} }")
        check("11c v008: user values preserved inside the wrapped blocks",
              disk["providers"]["translator"][0]["base_url"] == "http://mine:9999/v1"
              and disk["providers"]["translator"][0]["model"] == "m1"
              and disk.get("max_attempts") == 9,
              f"translator={disk['providers']['translator']!r}")
        check("11d v008: consensus job present as exactly one block at temperature 0.2",
              len(disk["providers"]["consensus"]) == 1
              and disk["providers"]["consensus"][0]["base_url"] == "http://mine:9999/v1"
              and disk["providers"]["consensus"][0]["temperature"] == 0.2,
              f"consensus={disk['providers'].get('consensus')!r}")
        check("11e v008: omitted jobs inherit the list at their OWN sampling defaults",
              disk["providers"]["glossary"][0]["base_url"] == "http://mine:9999/v1"
              and disk["providers"]["glossary"][0]["model"] == "m1"
              and disk["providers"]["glossary"][0]["temperature"] == 0.2
              and disk["providers"]["recap"][0]["temperature"] == 0.2,
              f"glossary={disk['providers'].get('glossary')!r}")
        check("11f v008: consensus.md copied into templates/",
              (proj / "templates" / "consensus.md").read_text(encoding="utf-8")
              == "v8 consensus prompt\n")
        check("11g v008: the step itself never moves the version stamp",
              disk.get("version") == 7, f"version={disk.get('version')!r}")

        before = snapshot(proj)
        again = v008.migrate(proj, src)
        check("11h v008: second identical call returns []",
              again == [], f"lines={again!r}")
        check("11i v008: second call wrote nothing (byte snapshot equal)",
              snapshot(proj) == before)

        dry = make_v7_project(root, "dry")
        before_dry = snapshot(dry)
        lines_d = v008.migrate(dry, src, dry_run=True)
        dry_disk = json.loads((dry / "config.json").read_text(encoding="utf-8"))
        check("11j v008: --dry-run reports the normalization and the new template",
              lines_d == ["[ok] config: provider blocks normalized (no new top-level keys)",
                          "[ok] templates + consensus.md (new)"],
              f"lines={lines_d!r}")
        check("11k v008: --dry-run leaves the dict-shaped config untouched",
              snapshot(dry) == before_dry
              and isinstance(dry_disk["providers"]["translator"], dict)
              and "consensus" not in dry_disk["providers"]
              and not (dry / "templates" / "consensus.md").exists(),
              f"translator={dry_disk['providers']['translator']!r}")


def case_12_v010() -> None:
    """v010 called directly: the 4-digit canonical rename.

    A v9-era project is migrated. The rename is not just source/: every
    artifact keyed on the file name moves with it -- chapters.json's `file`,
    story_state.json's recap keys, and the draft/translated/notes sidecars --
    so no chapter is orphaned. Extra chapters (a retired letter suffix) are
    NEVER renamed: their canonical name would belong to a real chapter, so
    they are listed in a [warn] that points the operator at their agent.
    --dry-run touches nothing, a second run reports [].
    """
    def make_v9_project(root: Path, name: str) -> Path:
        """A v9-era project in the OLD title-case naming.

        Crucially the renames here differ ONLY IN CASE (Chapter_001.md ->
        CHAPTER_0001.md), which is the hard path on a case-insensitive
        filesystem: the destination already exists as the very file being
        renamed, so a naive rename() raises and a naive exists() collision
        check would report a phantom clash and skip itself. source/ also holds
        one short-padded chapter, one already-canonical chapter, and a retired
        EXTRA chapter; the first has a full artifact set to carry across."""
        proj = root / name
        (proj / "source").mkdir(parents=True)
        (proj / "draft").mkdir()
        (proj / "translated").mkdir()
        (proj / "notes").mkdir()
        for chapter in ("Chapter_001.md", "Chapter_002.md", "CHAPTER_0003.md",
                        "Chapter_0042a.md"):
            (proj / "source" / chapter).write_text("body\n", encoding="utf-8")
        (proj / "draft" / "Chapter_001.state.json").write_text("{}", encoding="utf-8")
        (proj / "draft" / "Chapter_001.md").write_text("draft\n", encoding="utf-8")
        (proj / "draft" / "Chapter_001.lines.json").write_text("[]", encoding="utf-8")
        (proj / "translated" / "Chapter_001.md").write_text("out\n", encoding="utf-8")
        (proj / "notes" / "Chapter_001.json").write_text("[]", encoding="utf-8")
        (proj / "notes" / "Chapter_001.dropped.json").write_text("[]", encoding="utf-8")
        (proj / "chapters.json").write_text(json.dumps([
            {"file": "Chapter_001.md", "number": 1, "suffix": "",
             "order": 0, "status": "translated", "title": "One"},
            {"file": "Chapter_002.md", "number": 2, "suffix": "",
             "order": 1, "status": "pending", "title": "Two"},
            {"file": "CHAPTER_0003.md", "number": 3, "suffix": "",
             "order": 2, "status": "pending", "title": "Three"},
            {"file": "Chapter_0042a.md", "number": 42, "suffix": "a",
             "order": 3, "status": "pending", "title": "Extra"},
        ], indent=2) + "\n", encoding="utf-8")
        (proj / "story_state.json").write_text(json.dumps({
            "chapters": {"Chapter_001": {"recap": "one"},
                         "Chapter_002": {"recap": "two"}}
        }, indent=2) + "\n", encoding="utf-8")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        proj = make_v9_project(root, "p")
        lines = v010.migrate(proj, src)

        names = sorted(p.name for p in (proj / "source").iterdir())
        check("12a v010: short-padded chapter renamed to 4 digits",
              "CHAPTER_0001.md" in names and "CHAPTER_001.md" not in names,
              f"source={names!r}")
        check("12b v010: already-canonical chapter untouched",
              "CHAPTER_0002.md" in names, f"source={names!r}")
        check("12c v010: extra chapter left exactly as it was",
              "Chapter_0042a.md" in names, f"source={names!r}")

        check("12d v010: the case-only rename is reported",
              any("renamed 2 source file" in ln for ln in lines),
              f"lines={lines!r}")
        check("12e v010: the extra chapter is warned about by name",
              any("Chapter_0042a.md" in ln and ln.startswith("[warn]")
                  for ln in lines), f"lines={lines!r}")
        check("12f v010: the warning says to hand it to an agent",
              any("agent" in ln and "CHAPTER_NNNN" in ln for ln in lines),
              f"lines={lines!r}")
        check("12g v010: no config keys materialized (not a config step)",
              not any("materialized" in ln for ln in lines), f"lines={lines!r}")

        manifest = json.loads((proj / "chapters.json").read_text(encoding="utf-8"))
        files = [e["file"] for e in manifest]
        check("12h v010: chapters.json re-pointed at the new name",
              "CHAPTER_0001.md" in files and "CHAPTER_001.md" not in files,
              f"files={files!r}")
        check("12i v010: chapters.json keeps titles and statuses",
              any(e["file"] == "CHAPTER_0001.md" and e["title"] == "One"
                  and e["status"] == "translated" for e in manifest),
              f"manifest={manifest!r}")
        check("12j v010: the untouched entries keep their names",
              "CHAPTER_0003.md" in files and "Chapter_0042a.md" in files,
              f"files={files!r}")

        state = json.loads((proj / "story_state.json").read_text(encoding="utf-8"))
        check("12k v010: story_state recap re-keyed, none lost",
              set(state["chapters"]) == {"CHAPTER_0001", "CHAPTER_0002"},
              f"chapters={sorted(state['chapters'])!r}")
        check("12l v010: the re-keyed recap keeps its content",
              state["chapters"]["CHAPTER_0001"]["recap"] == "one",
              f"recap={state['chapters'].get('CHAPTER_0001')!r}")

        check("12m v010: translated/ carried across",
              (proj / "translated" / "CHAPTER_0001.md").exists()
              and not (proj / "translated" / "CHAPTER_001.md").exists())
        check("12n v010: all three draft artifacts carried across",
              all((proj / "draft" / f"CHAPTER_0001{ext}").exists()
                  for ext in (".state.json", ".md", ".lines.json")))
        check("12o v010: both notes sidecars carried across",
              (proj / "notes" / "CHAPTER_0001.json").exists()
              and (proj / "notes" / "CHAPTER_0001.dropped.json").exists())
        check("12p v010: the artifact count is reported",
              any("carried" in ln for ln in lines), f"lines={lines!r}")

        after = snapshot(proj)
        again = v010.migrate(proj, src)
        check("12q v010: idempotent (second run writes nothing)",
              snapshot(proj) == after, "files changed on the second run")
        check("12r v010: second run renames nothing but still defers the extra",
              not any("renamed" in ln for ln in again)
              and any("Chapter_0042a.md" in ln for ln in again),
              f"lines={again!r}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        proj = make_v9_project(root, "p")
        before = snapshot(proj)
        dry = v010.migrate(proj, src, dry_run=True)
        check("12s v010: --dry-run writes nothing",
              snapshot(proj) == before, "a file changed during --dry-run")
        check("12t v010: --dry-run still reports what it would do",
              any("would rename" in ln for ln in dry), f"lines={dry!r}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        proj = make_v9_project(root, "p")
        (proj / "source" / "CHAPTER_0001.md").write_text("keep me\n", encoding="utf-8")
        (proj / "source" / "Chapter_1.md").write_text("short padded\n", encoding="utf-8")
        clash = v010.migrate(proj, src)
        check("12u v010: a target collision never clobbers",
              (proj / "source" / "CHAPTER_0001.md").read_text(encoding="utf-8") == "keep me\n"
              and (proj / "source" / "Chapter_1.md").read_text(encoding="utf-8") == "short padded\n",
              "one of the two colliding chapters was overwritten")
        check("12v v010: the collision is warned about",
              any("already exists" in ln for ln in clash), f"lines={clash!r}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()
        empty = root / "empty"
        empty.mkdir()
        check("12w v010: a project with no source/ is a quiet no-op",
              v010.migrate(empty, src) == [],
              f"lines={v010.migrate(empty, src)!r}")


def case_13_v011() -> None:
    """v011: the two-tier log layout.

    The three NEW keys (log_orchestration, log_prompt_bodies,
    log_chapter_keep_runs) are folded in by materialize_config, and
    log_llm_keep_runs is rewritten 5 -> 10 -- but ONLY when the raw file
    still holds exactly 5, v009's "untouched default" rule. A project that
    chose another number keeps it.

    The fixture writes the literal 5 on purpose: folding config.DEFAULTS
    after v011 yields 10, so a fixture built from DEFAULTS would never
    exercise the rewrite branch at all.

    The rewrite is on the RAW file, and happens BEFORE materialize_config,
    because load_config deep-merges the NEW default (10) UNDER the file's own
    contents -- a still-on-disk 5 would win over it and the bump would
    silently vanish.
    """
    def make(root: Path, name: str, keep_runs) -> Path:
        proj = root / name
        proj.mkdir(parents=True)
        (proj / "config.json").write_text(json.dumps({
            "version": 10,
            "providers": {"translator": [{"base_url": "http://x",
                                          "model": "m"}]},
            "log_llm": True,
            "log_llm_keep_runs": keep_runs,
        }, indent=2) + "\n", encoding="utf-8")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()

        proj = make(root, "on-default", 5)
        lines = v011.migrate(proj, src)
        after = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("13a v011: the 5 -> 10 rewrite is reported",
              any("log_llm_keep_runs 5 -> 10" in line for line in lines),
              f"{lines}")
        check("13b v011: the three new keys were added",
              after["log_orchestration"] is True
              and after["log_prompt_bodies"] is True
              and after["log_chapter_keep_runs"] == 3,
              f"{ {k: after[k] for k in ('log_orchestration', 'log_prompt_bodies', 'log_chapter_keep_runs') if k in after} }")
        check("13c v011: log_llm_keep_runs is now 10",
              after["log_llm_keep_runs"] == 10, f"{after['log_llm_keep_runs']}")
        check("13d v011: the keys it did not touch are untouched",
              after["log_llm"] is True and after["version"] == 10,
              f"{after}")
        check("13e v011: idempotent -- the second call reports nothing",
              v011.migrate(proj, src) == [],
              f"{v011.migrate(proj, src)!r}")

        proj2 = make(root, "chosen", 25)
        v011.migrate(proj2, src)
        after2 = json.loads((proj2 / "config.json").read_text(encoding="utf-8"))
        check("13f v011: a value other than 5 is left alone",
              after2["log_llm_keep_runs"] == 25, f"{after2['log_llm_keep_runs']}")
        check("13g v011: but the new keys are still added",
              after2["log_chapter_keep_runs"] == 3, "")

        proj3 = make(root, "dry", 5)
        dry = v011.migrate(proj3, src, dry_run=True)
        check("13h v011: --dry-run reports the rewrite without writing",
              any("log_llm_keep_runs 5 -> 10" in line for line in dry)
              and json.loads(
                  (proj3 / "config.json").read_text(encoding="utf-8")
              )["log_llm_keep_runs"] == 5, f"{dry}")

        check("13i v011: VERSION matches the filename", v011.VERSION == 11, "")
        check("13j v011: DESCRIPTION is one line",
              isinstance(v011.DESCRIPTION, str)
              and "\n" not in v011.DESCRIPTION, "")

        check("13k v021 is the chain head",
              migrations.chain()[-1].VERSION == 21
              and migrations.current_version() == 21,
              f"chain_head={migrations.chain()[-1].VERSION} "
              f"current={migrations.current_version()}")

        check("13l v012: VERSION matches the filename", v012.VERSION == 12, "")
        check("13m v012: DESCRIPTION is one line",
              isinstance(v012.DESCRIPTION, str)
              and "\n" not in v012.DESCRIPTION, "")

        check("13n v013: VERSION matches the filename", v013.VERSION == 13, "")
        check("13o v013: DESCRIPTION is one line",
              isinstance(v013.DESCRIPTION, str)
              and "\n" not in v013.DESCRIPTION, "")
        check("13p v014: VERSION matches the filename", v014.VERSION == 14, "")
        check("13q v014: DESCRIPTION is one line",
              isinstance(v014.DESCRIPTION, str)
              and "\n" not in v014.DESCRIPTION, "")
        check("13r v015: VERSION matches the filename", v015.VERSION == 15, "")
        check("13s v015: DESCRIPTION is one line",
              isinstance(v015.DESCRIPTION, str)
              and "\n" not in v015.DESCRIPTION, "")
        check("13t v016: VERSION matches the filename", v016.VERSION == 16, "")
        check("13u v016: DESCRIPTION is one line",
              isinstance(v016.DESCRIPTION, str)
              and "\n" not in v016.DESCRIPTION, "")
        check("13w v019: VERSION matches the filename", v019.VERSION == 19, "")
        check("13x v019: DESCRIPTION is one line",
              isinstance(v019.DESCRIPTION, str)
              and "\n" not in v019.DESCRIPTION, "")
        check("13y v020: VERSION matches the filename", v020.VERSION == 20, "")
        check("13z v020: DESCRIPTION is one line",
              isinstance(v020.DESCRIPTION, str)
              and "\n" not in v020.DESCRIPTION, "")
        check("13aa v021: VERSION matches the filename", v021.VERSION == 21, "")
        check("13ab v021: DESCRIPTION is one line",
              isinstance(v021.DESCRIPTION, str)
              and "\n" not in v021.DESCRIPTION, "")
        check("13ac v021: DESCRIPTION names the config rewrite it performs",
              "providers.characters" in v021.DESCRIPTION, "")
        check("13v v016: the four steps whose DESCRIPTION claims "
              "materialization still call materialize_config directly",
              all("materialize_config" in inspect.getsource(step)
                  for step in (v002, v004, v007, v008)),
              "a step delegated to a helper that no longer materializes")


def case_14_v012() -> None:
    """v012 is REPORT-ONLY. It reads the raw config and explains the new
    ceiling semantics; it never rewrites a value.

    That is the deliberate departure from v009. v009 could rewrite because it
    knew the exact old default (16384 / 8192) and anything else was a user
    choice. A resolution-rule change has no such sentinel: the pair is not
    wrong, it just no longer MEANS the same thing, and either side is a
    legitimate configuration. Rewriting a user's chosen numbers because their
    relationship changed would be the silent edit v009's own docstring warns
    against. So v012 reports and leaves the file byte-identical.
    """
    import json as _json

    def make(root: Path, name: str, top: int, caps: list[int]) -> Path:
        proj = root / name
        proj.mkdir(parents=True)
        (proj / "config.json").write_text(_json.dumps({
            "translate_max_output_tokens": top,
            "providers": {"translator": [
                {"base_url": "http://fake:1/v1", "model": f"m{i}",
                 "max_tokens": c} for i, c in enumerate(caps)]},
            "version": 11,
        }, indent=2) + "\n", encoding="utf-8")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()

        proj = make(root, "mismatch", 256000, [128000, 256000])
        before = (proj / "config.json").read_text(encoding="utf-8")
        out = v012.migrate(proj, src)
        after = (proj / "config.json").read_text(encoding="utf-8")
        report = "\n".join(out)
        check("14a v012: a ceiling above the tightest block is reported",
              any("exceeds the tightest" in line for line in out), f"out={out}")
        check("14b v012: the report names BOTH numbers and what changed",
              "256000" in report and "128000" in report
              and "pack to 128000" in report, f"report={report}")
        check("14c v012: the report says what the user can do about it",
              "Raise that block's max_tokens" in report
              and "Nothing was rewritten" in report, f"report={report}")
        check("14d v012: config.json is byte-identical (report-only)",
              before == after, "config.json was rewritten")
        check("14e v012: idempotent -- a second run reports the same thing",
              v012.migrate(proj, src) == out, f"{v012.migrate(proj, src)!r}")

        proj_ok = make(root, "agree", 65536, [65536])
        out_ok = v012.migrate(proj_ok, src)
        check("14f v012: an agreeing pair reports [ok] and rewrites nothing",
              any(line.startswith("[ok]") for line in out_ok)
              and json.loads((proj_ok / "config.json")
                             .read_text(encoding="utf-8"))["version"] == 11,
              f"out={out_ok}")

        proj_low = make(root, "low", 65536, [100])
        out_low = v012.migrate(proj_low, src)
        check("14g v012: an unpackable block reports the packing floor, not the ceiling",
              any("cannot be packed" in line for line in out_low)
              and "exceeds the tightest" not in "\n".join(out_low),
              f"out={out_low}")

        proj_legacy = root / "legacy"
        proj_legacy.mkdir()
        (proj_legacy / "config.json").write_text(_json.dumps({
            "translate_max_output_tokens": 256000,
            "providers": {"translator": {"base_url": "http://fake:1/v1",
                                         "model": "m0", "max_tokens": 128000}},
            "version": 11,
        }, indent=2) + "\n", encoding="utf-8")
        out_legacy = v012.migrate(proj_legacy, src)
        check("14h v012: a legacy single-dict translator block is tolerated",
              any("exceeds the tightest" in line for line in out_legacy),
              f"out={out_legacy}")


def case_15_v013() -> None:
    """v013 is REPORT-ONLY, like v012: it names the number the consensus
    synthesis will send and leaves config.json byte-identical.

    The condition is on the SYNTHESIS CAP (max(task cap, block cap)) exceeding
    the consensus block's declared max_tokens -- NOT on
    translate_max_output_tokens merely being above providers.consensus
    .max_tokens. That inversion was an earlier draft's bug: since v012 a block
    below the ceiling is explicitly SUPPORTED (file-formats.md), so the naive
    comparison would warn on healthy projects and stay silent on the real one.

    Pinned here: the report fires on the broken shape, stays quiet on a
    supported one, defers to an existing max_tokens_limit, never rewrites, and
    is idempotent.
    """
    import json as _json

    def make(root: Path, name: str, *, ceiling: int, consensus_max: int,
             limit: int | None = None, blocks: int = 2) -> Path:
        proj = root / name
        proj.mkdir(parents=True)
        translator = [{"base_url": "http://fake:1/v1", "model": f"m{i}",
                       "max_tokens": 128000} for i in range(blocks)]
        cblock: dict = {"base_url": "http://fake:2/v1", "model": "c0",
                        "max_tokens": consensus_max}
        if limit is not None:
            cblock["max_tokens_limit"] = limit
        (proj / "config.json").write_text(_json.dumps({
            "translate_max_output_tokens": ceiling,
            "providers": {"translator": translator, "consensus": [cblock]},
            "version": 12,
        }, indent=2) + "\n", encoding="utf-8")
        return proj

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()

        proj = make(root, "over", ceiling=256000, consensus_max=128000)
        before = (proj / "config.json").read_text(encoding="utf-8")
        out = v013.migrate(proj, src)
        report = "\n".join(out)
        check("15a v013: a synthesis above the consensus block is reported",
              any("max_tokens_limit" in line for line in out)
              and any(line.startswith("[info]") for line in out), f"out={out}")
        check("15b v013: the report names the SENT cap and the declared cap",
              "256000" in report and "128000" in report, f"report={report}")
        check("15c v013: the report says the shape is supported, not broken",
              "supported" in report and "Nothing was rewritten" in report,
              f"report={report}")
        check("15d v013: config.json is byte-identical (report-only)",
              before == (proj / "config.json").read_text(encoding="utf-8"),
              "config.json was rewritten")
        check("15e v013: idempotent -- a second run reports the same thing",
              v013.migrate(proj, src) == out, f"{v013.migrate(proj, src)!r}")

        proj_ok = make(root, "ok", ceiling=65536, consensus_max=128000)
        out_ok = v013.migrate(proj_ok, src)
        check("15f v013: a synthesis at or below the block reports [ok]",
              any(line.startswith("[ok]") for line in out_ok)
              and not any(line.startswith("[warn]") for line in out_ok),
              f"out={out_ok}")

        proj_set = make(root, "set", ceiling=256000, consensus_max=128000,
                        limit=131072)
        out_set = v013.migrate(proj_set, src)
        check("15g v013: an existing max_tokens_limit is respected, not re-asked",
              any(line.startswith("[ok]") and "131072" in line
                  for line in out_set)
              and not any("add" in line for line in out_set), f"out={out_set}")

        proj_single = make(root, "single", ceiling=256000,
                           consensus_max=128000, blocks=1)
        out_single = v013.migrate(proj_single, src)
        check("15h v013: a single-block translator is not reported",
              any(line.startswith("[ok]") for line in out_single)
              and not any(line.startswith("[info]") for line in out_single),
              f"out={out_single}")

        proj_absent = root / "absent"
        proj_absent.mkdir()
        (proj_absent / "config.json").write_text(_json.dumps({
            "translate_max_output_tokens": 256000,
            "providers": {"translator": [
                {"base_url": "http://fake:1/v1", "model": "m0",
                 "max_tokens": 128000},
                {"base_url": "http://fake:1/v1", "model": "m1",
                 "max_tokens": 128000}]},
            "version": 12,
        }, indent=2) + "\n", encoding="utf-8")
        out_absent = v013.migrate(proj_absent, src)
        check("15i v013: an absent consensus block is tolerated quietly",
              out_absent == [], f"out={out_absent}")

        proj_bad = root / "bad"
        proj_bad.mkdir()
        (proj_bad / "config.json").write_text("{not json", encoding="utf-8")
        out_bad = v013.migrate(proj_bad, src)
        check("15j v013: an unreadable config.json reports a skip, not a raise",
              any(line.startswith("[warn]") and "not readable" in line
                  for line in out_bad), f"out={out_bad}")


def case_16_v014() -> None:
    """v14 is REPORT-ONLY, like v012/v013: it announces that a provider failure
    is now fatal, and reports the one thing that would newly stop a run at its
    first call -- a provider block with no usable credential.

    Nothing is rewritten, and the severity split is deliberate: a block naming
    no credential source at all is a `[FAIL]` (it cannot become valid without
    editing the file), while an `api_key_env` that is merely unset in THIS shell
    is a `[warn]` (very common, and often correct for the shell the operator
    will actually use). A migration must not refuse to run because of a shell's
    environment.
    """
    import json as _json
    import os as _os

    def make(root: Path, name: str, block: dict) -> Path:
        proj = root / name
        proj.mkdir(parents=True)
        (proj / "config.json").write_text(_json.dumps({
            "providers": {"translator": [block]}, "version": 13,
        }, indent=2) + "\n", encoding="utf-8")
        return proj

    env = "NOVEL_TRANSLATOR_TEST_KEY"
    prev = _os.environ.pop(env, None)
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "ship"
            src.mkdir()

            proj_ok = make(root, "inline", {"base_url": "http://a/v1",
                                            "model": "m0", "api_key": "sk-x"})
            out_ok = v014.migrate(proj_ok, src)
            check("16a v014: a resolvable credential reports [ok]",
                  any(line.startswith("[ok]") for line in out_ok), f"out={out_ok}")
            check("16b v014: nothing is rewritten (report-only)",
                  _json.loads((proj_ok / "config.json").read_text(
                      encoding="utf-8"))["version"] == 13, "config.json was rewritten")
            check("16c v014: idempotent",
                  v014.migrate(proj_ok, src) == out_ok, "second run differs")

            proj_env = make(root, "env", {"base_url": "http://a/v1",
                                          "model": "m0", "api_key_env": env})
            out_env = v014.migrate(proj_env, src)
            check("16d v014: an unset api_key_env is a [warn], not a [FAIL]",
                  any(line.startswith("[warn]") and env in line
                      for line in out_env)
                  and not any(line.startswith("[FAIL]") for line in out_env),
                  f"out={out_env}")

            _os.environ[env] = "sk-live"
            out_set = v014.migrate(proj_env, src)
            check("16e v014: the same block reports [ok] once the env var is set",
                  any(line.startswith("[ok]") for line in out_set),
                  f"out={out_set}")
            _os.environ.pop(env, None)

            proj_bad = make(root, "none", {"base_url": "http://a/v1",
                                           "model": "m0"})
            out_bad = v014.migrate(proj_bad, src)
            check("16f v014: no credential at all is a [FAIL] naming the block",
                  any(line.startswith("[FAIL]") and "providers.translator[0]"
                      and "api_key_env" in line for line in out_bad),
                  f"out={out_bad}")

            proj_inherit = make(root, "inherit", {"base_url": "http://a/v1",
                                                  "model": "m0"})
            out_inherit = v014.migrate(proj_inherit, src)
            check("16g v014: an inherited job is not reported as keyless",
                  not any("providers.glossary" in line for line in out_inherit),
                  f"out={out_inherit}")

            proj_legacy = root / "legacy"
            proj_legacy.mkdir()
            (proj_legacy / "config.json").write_text(_json.dumps({
                "providers": {"translator": {"base_url": "http://a/v1",
                                             "model": "m0", "api_key": "sk-x"}},
                "version": 13,
            }, indent=2) + "\n", encoding="utf-8")
            out_legacy = v014.migrate(proj_legacy, src)
            check("16h v014: a legacy single-dict provider block is tolerated",
                  any(line.startswith("[ok]") for line in out_legacy),
                  f"out={out_legacy}")
    finally:
        _os.environ.pop(env, None)
        if prev is not None:
            _os.environ[env] = prev


def case_17_v015() -> None:
    """v15 is REPORT-ONLY, like v012/v013/v014.

    It exists because the MEANING of `providers` changed: a fan-out job can now
    name its own arbitrator (`providers.consensus_<job>`), with an absent key
    resolving to the global one exactly as before.

    Two properties are worth pinning, because either regression is silent:

    1. Nothing is rewritten. There is no old-default sentinel -- no value on
       disk was wrong that is right now -- and the migration cannot know which
       model anyone wants to merge with, which is the whole decision v015
       enables.
    2. The report names the arbitrator each fan-out job will ACTUALLY merge
       through. That means honouring the inheritance an omitted job really
       gets: an unspelled `glossary` inherits the translator's WHOLE array, so
       it fans out too even though the file never names it. v013 could not need
       this because it only ever looked at the translator.
    """
    import json as _json

    def make(root: Path, name: str, providers: dict, **extra) -> Path:
        proj = root / name
        proj.mkdir(parents=True)
        (proj / "config.json").write_text(_json.dumps(
            {"providers": providers, "version": 14, **extra},
            indent=2) + "\n", encoding="utf-8")
        return proj

    two = [{"base_url": "http://a/v1", "model": "m1"},
           {"base_url": "http://b/v1", "model": "m2"}]

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "ship"
        src.mkdir()

        proj = make(root, "global", {"translator": two,
                                     "consensus": {"base_url": "http://a/v1",
                                                   "model": "global-arb"}})
        before = (proj / "config.json").read_text(encoding="utf-8")
        out = v015.migrate(proj, src)
        report = "\n".join(out)
        check("17a v015: the report names providers.consensus as the arbitrator",
              "providers.consensus" in report, f"out={out}")
        check("17a2 v015: with an explicit arbitrator the report is advisory "
              "(never a [FAIL])",
              not any(line.startswith("[FAIL]") for line in out), f"out={out}")
        check("17b v015: it advertises the per-job key as the way to change it",
              "consensus_<job>" in report, f"out={out}")
        check("17c v015: config.json is byte-identical (report-only)",
              before == (proj / "config.json").read_text(encoding="utf-8"),
              "config.json was rewritten")
        check("17d v015: idempotent -- a second run reports the same thing",
              v015.migrate(proj, src) == out, f"second run differs: {out!r}")

        check("17e v015: an unnamed job that inherits the translator's array is "
              "reported as fanning out (it really does merge) -- every "
              "CONSENSUS_JOBS member here",
              "glossary" in report
              and f"{len(config.CONSENSUS_JOBS)} fan-out job(s)" in report,
              f"report={report}")

        proj_ded = make(root, "dedicated", {
            "translator": two,
            "annotator": two,
            "consensus": {"base_url": "http://a/v1", "model": "global-arb"},
            "consensus_translator": {"base_url": "http://c/v1",
                                     "model": "translator-arb"},
        })
        out_ded = v015.migrate(proj_ded, src)
        ded = "\n".join(out_ded)
        check("17f v015: a dedicated arbitrator is named with its own key",
              "providers.consensus_translator" in ded, f"out={out_ded}")
        check("17g v015: the jobs still on the global are listed separately",
              "annotator" in ded and "providers.consensus" in ded, f"out={out_ded}")
        check("17h v015: still report-only",
              _json.loads((proj_ded / "config.json").read_text(
                  encoding="utf-8"))["providers"]["consensus_translator"]
              == {"base_url": "http://c/v1", "model": "translator-arb"},
              "config.json was rewritten")

        proj_single = make(root, "single", {
            "translator": [{"base_url": "http://a/v1", "model": "m1"}]})
        out_single = v015.migrate(proj_single, src)
        check("17i v015: a single-block translator reports no merge and no "
              "arbitrator to choose",
              any(line.startswith("[ok]") and "no job fans out" in line
                  for line in out_single)
              and not any(line.startswith("[warn]") for line in out_single),
              f"out={out_single}")

        proj_cap = make(root, "cap", {
            "translator": two,
            "consensus": {"base_url": "http://a/v1", "model": "g",
                          "max_tokens": 256000},
            "consensus_translator": {"base_url": "http://c/v1",
                                     "model": "translator-arb",
                                     "max_tokens": 128000},
        }, translate_max_output_tokens=256000)
        out_cap = v015.migrate(proj_cap, src)
        cap = "\n".join(out_cap)
        check("17j v015: the cap check is aimed at providers.consensus_translator, "
              "not the global block it no longer uses",
              "providers.consensus_translator" in cap and "128000" in cap,
              f"out={out_cap}")
        check("17k v015: the global block, which is unused for the translator, "
              "is not the one reported",
              not any("providers.consensus will be sent" in line
                      for line in out_cap), f"out={out_cap}")

        proj_blocked = make(root, "blocked", {"translator": two})
        before_blocked = (proj_blocked / "config.json").read_text(encoding="utf-8")
        out_blocked = v015.migrate(proj_blocked, src)
        blocked = "\n".join(out_blocked)
        check("17n v015: a fan-out with no consensus is reported as a [FAIL]",
              any(line.startswith("[FAIL]") for line in out_blocked)
              and "providers.consensus is not set" in blocked,
              f"out={out_blocked}")
        check("17o v015: the [FAIL] names every job that fans out, including the "
              "ones the file never mentions (they inherit the array)",
              all(j in blocked for j in ("translator", "glossary", "reviewer",
                                         "annotator", "recap", "profile")),
              f"report={blocked}")
        check("17p v015: the [FAIL] gives both remedies and predicts the refusal",
              "add providers.consensus" in blocked.lower()
              and "single provider block" in blocked
              and "refuses to start" in blocked, f"report={blocked}")
        check("17q v015: it does NOT invent a consensus block (that would write "
              "the forbidden inference to disk)",
              before_blocked == (proj_blocked / "config.json").read_text(
                  encoding="utf-8")
              and "consensus" not in _json.loads(
                  (proj_blocked / "config.json").read_text(
                      encoding="utf-8"))["providers"],
              "config.json was rewritten")

        proj_ok_block = make(root, "okblock", {
            "translator": [{"base_url": "http://a/v1", "model": "m0"}]})
        out_ok_block = v015.migrate(proj_ok_block, src)
        check("17r v015: a single-block job with no consensus is not a [FAIL] "
              "(consensus only blocks when it is needed)",
              not any(line.startswith("[FAIL]") for line in out_ok_block)
              and any(line.startswith("[ok]") for line in out_ok_block),
              f"out={out_ok_block}")

        proj_legacy = make(root, "legacy",
                           {"translator": {"base_url": "http://a/v1",
                                           "model": "m0"},
                            "consensus_translator": {"base_url": "http://c/v1",
                                                     "model": "t-arb"}})
        out_legacy = v015.migrate(proj_legacy, src)
        check("17l v015: a legacy single-dict block is tolerated (it cannot fan "
              "out, so there is no merge to report)",
              any(line.startswith("[ok]") for line in out_legacy),
              f"out={out_legacy}")

        proj_bad = root / "bad"
        proj_bad.mkdir()
        (proj_bad / "config.json").write_text("{not json", encoding="utf-8")
        out_bad = v015.migrate(proj_bad, src)
        check("17m v015: an unreadable config.json reports a skip, not a raise",
              any(line.startswith("[warn]") and "not readable" in line
                  for line in out_bad), f"out={out_bad}")


@contextlib.contextmanager
def patched_skill(skill_root: Path):
    """Point the module globals cmd_migrate resolves layer 1 and the shipped
    templates through at a fixture, so a case can run on a machine shape the
    real skill root does not have -- notably one with NO config.local.json.
    Both are read as module globals at call time; both are restored in
    finally."""
    orig_root = support_mod.SKILL_ROOT
    orig_tpl = support_mod.TEMPLATES_SRC_DIR
    support_mod.SKILL_ROOT = skill_root
    support_mod.TEMPLATES_SRC_DIR = skill_root / "assets" / "templates"
    try:
        yield
    finally:
        support_mod.SKILL_ROOT = orig_root
        support_mod.TEMPLATES_SRC_DIR = orig_tpl


def _fixture_skill(root: Path, overlay: dict | None) -> Path:
    skill = root / "skill"
    (skill / "assets" / "templates").mkdir(parents=True)
    (skill / "assets" / "templates" / "translation.md").write_text(
        "shipped translation\n", encoding="utf-8", newline="\n")
    if overlay is not None:
        (skill / config.LOCAL_CONFIG_NAME).write_text(
            json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
    return skill


def case_18_migrate_never_requires_the_endpoint_it_repairs() -> None:
    """`migrate` must run in exactly the state a migration leaves behind.

    v016 strips the retired default endpoint out of a project, and a project
    whose endpoint lives only in the machine overlay resolves it in a layer a
    migration deliberately never reads. Both leave a config.json whose blocks
    carry no base_url -- and the pre-flight read used to refuse exactly that
    with `providers.translator resolves no base_url` and exit 2, making the
    documented repair unreachable in the state it exists to fix. Two fixtures,
    one per way in:
      * v016 with `[{}]` blocks and NO overlay (what v016 writes),
      * v005 with a project block and the endpoint only in the overlay (the
        shape the layering is for, whose materialize steps read layers 0+2).
    """
    HEAD = migrations.current_version()
    ns = argparse.Namespace(dry_run=False, force=False)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        skill = _fixture_skill(root, None)
        proj = root / "stripped"
        (proj / "templates").mkdir(parents=True)
        (proj / "config.json").write_text(json.dumps({
            "source_lang": "zh", "target_lang": "en", "version": HEAD,
            "providers": {job: [{}] for job in config.PROVIDER_JOBS},
        }, indent=2) + "\n", encoding="utf-8")

        with patched_skill(skill), patched_confirm(refuse_confirm):
            code, out, exc = run_migrate(ns, proj)
        check("18a v016 [{}]-blocks, no overlay: migrate exits 0",
              code == 0 and exc is None, f"code={code} exc={exc!r} out={out}")
        check("18b the maintenance pass still ran",
              "[ok] templates + translation.md (new)" in out, f"out={out}")
        check("18c no endpoint failure on the way in",
              "resolves no base_url" not in out, f"out={out}")
        after = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("18d the version stamp is left alone",
              after["version"] == HEAD, f"version={after['version']}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        skill = _fixture_skill(root, {"providers": {"translator": [
            {"base_url": "http://overlay:9999/v1", "model": "m-overlay"}]}})
        proj = root / "overlayonly"
        (proj / "templates").mkdir(parents=True)
        (proj / "config.json").write_text(json.dumps({
            "source_lang": "zh", "target_lang": "en", "version": 5,
            "providers": {"translator": {"model": "m-project"}},
        }, indent=2) + "\n", encoding="utf-8")

        with patched_skill(skill), patched_confirm(refuse_confirm):
            code, out, exc = run_migrate(ns, proj)
        check("18e v005 with an overlay-only endpoint: the chain runs to the "
              "head", code == 0 and exc is None,
              f"code={code} exc={exc!r} out={out}")
        after = json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("18f stamped at the chain head", after["version"] == HEAD,
              f"version={after['version']}")
        check("18g the materialize step reported instead of raising",
              "applying v007" in out, f"out={out}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        skill = _fixture_skill(root, None)
        proj = root / "broken"
        proj.mkdir()
        (proj / "config.json").write_text("{ not json", encoding="utf-8")
        with patched_skill(skill), patched_confirm(refuse_confirm):
            code, out, exc = run_migrate(ns, proj)
        check("18h control: an UNPARSEABLE config.json is still refused",
              exc is not None and "cannot read config.json" in str(exc),
              f"exc={exc!r}")


def case_19_v017() -> None:
    """v017.migrate called directly (no cmd_migrate, no version stamping): the
    delete-unmodified-leftovers contract, which no existing case reached.

    Case 13's chain-head assertion proves v017 is DISCOVERED, not what it does
    once found, and this is the one step whose job is to delete: a step that
    removed every project template, or one that removed nothing, both passed the
    gate. The classifier is byte identity against assets/templates/.history.json,
    so the fixture hashes real bodies into its own history rather than reading
    the shipped file -- what is under test is the matching, not the asset.
    A project file whose bytes match ANY recorded revision is deleted and
    reported; a file the history does not know is kept and silent; --dry-run
    reports the same lines and deletes nothing; a missing, malformed or
    non-dict .history.json classifies nothing and keeps every file; a second run
    reports nothing; --force, documented as accepted and unused, changes nothing.
    """
    def digest(body: str) -> str:
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    SHIPPED_NOW = "shipped translation\n"
    SHIPPED_OLDER = "shipped tn_generate, second revision\n"
    MINE = "my own wording\n"
    MINE_RECAP = "my recap wording\n"

    HISTORY = {
        "translation.md": [digest(SHIPPED_NOW)],
        "tn_generate.md": [digest("shipped tn_generate, first revision\n"),
                           digest(SHIPPED_OLDER)],
        "recap.md": [digest("shipped recap\n")],
    }
    DELETED = ("[ok] templates - {} (unmodified shipped copy; "
               "the skill's template is used from now on)")
    EXPECTED_LINES = [DELETED.format("tn_generate.md"), DELETED.format("translation.md")]
    PRESERVED = {"recap.md": MINE_RECAP, "my_notes.md": MINE}

    def make_src(root: Path, name: str, history: object) -> Path:
        """A skill-side templates_src. A str history is written as-is, so a
        caller can supply malformed JSON verbatim; anything else is serialized
        with json.dumps."""
        src = root / name
        src.mkdir()
        if history is None:
            return src
        body = history if isinstance(history, str) else json.dumps(history, indent=2) + "\n"
        (src / ".history.json").write_text(body, encoding="utf-8")
        return src

    def make_project(root: Path, name: str) -> Path:
        """A project as the pre-overlay era left it: a templates/ full of
        copies. Two match a recorded revision, two do not -- and one of those
        two is a name the history DOES know, which is what pins the classifier
        to byte identity rather than to the filename."""
        proj = root / name
        (proj / "templates").mkdir(parents=True)
        for tpl, body in (("translation.md", SHIPPED_NOW),
                          ("tn_generate.md", SHIPPED_OLDER),
                          ("recap.md", MINE_RECAP),
                          ("my_notes.md", MINE)):
            (proj / "templates" / tpl).write_text(body, encoding="utf-8", newline="\n")
        return proj

    def all_preserved(proj: Path) -> bool:
        return all((proj / "templates" / name).read_text(encoding="utf-8") == body
                   for name, body in PRESERVED.items())

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = make_src(root, "ship", HISTORY)

        proj = make_project(root, "real")
        lines = v017.migrate(proj, src)
        check("19a v017: every file matching a recorded revision is deleted and "
              "reported in sorted order (a non-current revision counts too)",
              lines == EXPECTED_LINES
              and not (proj / "templates" / "tn_generate.md").exists()
              and not (proj / "templates" / "translation.md").exists(),
              f"lines={lines!r}")
        check("19b v017: a name the history knows but whose bytes differ is kept "
              "verbatim and unreported (byte identity, not filename)",
              all_preserved(proj)
              and not any("recap.md" in line for line in lines),
              f"lines={lines!r}")
        check("19c v017: a file whose name the history never knew is kept "
              "verbatim and unreported",
              (proj / "templates" / "my_notes.md").read_text(encoding="utf-8") == MINE
              and len(lines) == 2,
              f"lines={lines!r}")
        second_run = v017.migrate(proj, src)
        check("19d v017: the second run reports nothing and writes nothing",
              second_run == []
              and all_preserved(proj),
              f"second_run={second_run!r}")

        dry = make_project(root, "dry")
        before_dry = snapshot(dry)
        lines_dry = v017.migrate(dry, src, dry_run=True)
        check("19e v017: --dry-run reports exactly the real run's lines",
              lines_dry == lines == EXPECTED_LINES,
              f"dry={lines_dry!r} real={lines!r}")
        check("19f v017: --dry-run deletes nothing",
              snapshot(dry) == before_dry,
              "a file changed under --dry-run")

        forced = make_project(root, "forced")
        lines_force = v017.migrate(forced, src, force=True, confirm=refuse_confirm)
        check("19g v017: --force classifies and deletes identically and never "
              "asks (force and confirm are documented as unused)",
              lines_force == EXPECTED_LINES and all_preserved(forced),
              f"lines={lines_force!r}")

        broken_histories = (("missing", None),
                            ("malformed", "{not json"),
                            ("not a mapping", "[1, 2]"))
        for idx, (label, broken) in enumerate(broken_histories):
            slug = label.replace(" ", "-")
            src_broken = make_src(root, f"ship-{slug}", broken)
            kept = make_project(root, f"kept-{slug}")
            before_broken = snapshot(kept)
            out_broken = v017.migrate(kept, src_broken)
            tag = "19hijk"[idx]
            check(f"{tag} v017: a {label} .history.json classifies "
                  "nothing -- every project template is preserved and the reason "
                  "is reported once",
                  len(out_broken) == 1
                  and out_broken[0].startswith("[warn] templates: no .history.json in ")
                  and "kept every project template" in out_broken[0]
                  and snapshot(kept) == before_broken,
                  f"lines={out_broken!r}")


def case_20b_v020_report() -> None:
    """v020.migrate called directly: report-only, and the report line names
    the blocks that declare a protocol like the load-time refusal does. A
    PRESENT null is invalid (the load refuses it), so the report's [FAIL]
    fires for direct module use -- through the CLI, migrate's own load
    pre-flight refuses the config before any step runs."""
    import json as _json

    def run(cfg: dict, td: Path) -> list[str]:
        proj = td / "proj"
        proj.mkdir(exist_ok=True)
        (proj / "config.json").write_text(_json.dumps(cfg, indent=2) + "\n",
                                          encoding="utf-8")
        return v020.migrate(proj, td / "templates")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        lines = run({"source_lang": "zh", "target_lang": "en", "version": 19,
                     "providers": {"translator": {"base_url": "http://x/v1",
                                                  "model": "m"}}}, root)
        check("20b-a v020: a no-protocol config reports the default openai",
              any("no provider block in config.json declares a protocol" in ln
                  and "[ok]" in ln and "layer 1" in ln
                  for ln in lines), f"lines={lines}")

        lines = run({"providers": {"translator": [
            {"base_url": "http://x/v1", "model": "m1", "protocol": "anthropic"},
            {"base_url": "http://y/v1", "model": "m2"}],
            "consensus": {"base_url": "http://x/v1", "model": "m1"}}}, root)
        before_text = (root / "proj" / "config.json").read_text(encoding="utf-8")
        check("20b-b v020: the declared block is named like the load refusal names it",
              any('translator[0] declare "anthropic"' in ln and "[ok]" in ln
                  for ln in lines), f"lines={lines}")
        check("20b-c v020: config.json is BYTE-IDENTICAL afterwards",
              (root / "proj" / "config.json").read_text(encoding="utf-8")
              == before_text,
              "v020 rewrote config.json")

        lines = run({"providers": {"translator": {"base_url": "http://x/v1",
                                                  "model": "m", "protocol": None}}}, root)
        check("20b-d v020: a PRESENT null is a [FAIL] (the load refuses it too)",
              any("[FAIL]" in ln and "protocol must be" in ln for ln in lines),
              f"lines={lines}")

        lines = run({"providers": {"translator": {"base_url": "http://x/v1",
                                                  "model": "m", "protocol": "gRPC"}}}, root)
        check("20b-e v020: an unknown value is a [FAIL] naming the got value",
              any('[FAIL]' in ln and '(got "gRPC")' in ln for ln in lines),
              f"lines={lines}")

        lines = run({"source_lang": "zh", "target_lang": "en", "version": 19}, root)
        check("20b-f v020: no authored providers still gets its line",
              any("no protocol declarations to report" in ln and "[ok]" in ln
                  for ln in lines), f"lines={lines}")


def case_22_v021() -> None:
    """v021.migrate called directly: sheet creation, template sync, the
    inherited-block deletion (authored/differing/legacy shapes), dry-run,
    idempotence, and that the rewritten config still loads."""
    import json as _json

    shipped = Path(__file__).resolve().parent.parent / "novel-translator" / "assets" / "templates"

    def run(cfg: dict | None, root: Path, **kw) -> tuple[Path, list[str]]:
        proj = root / "proj"
        proj.mkdir(exist_ok=True)
        if cfg is not None:
            (proj / "config.json").write_text(_json.dumps(cfg, indent=2) + "\n",
                                              encoding="utf-8", newline="\n")
        return proj, v021.migrate(proj, shipped, **kw)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, lines = run({"source_lang": "zh", "target_lang": "en", "version": 20}, root)
        sheet = proj / "characters.json"
        check("22a v021: creates the empty sheet and says so",
              sheet.is_file()
              and _json.loads(sheet.read_text(encoding="utf-8"))
              == {"version": 1, "characters": []}
              and any("created characters.json (empty sheet)" in ln and "[ok]" in ln
                      for ln in lines), f"lines={lines}")
        check("22b v021: ships both new templates through sync_templates",
              (proj / "templates" / "character_extract.md").is_file()
              and (proj / "templates" / "consensus_characters.md").is_file(),
              f"lines={lines}")
        check("22c v021: does not materialize the new DEFAULTS keys",
              not ({"contextual_characters_cap", "characters_enabled",
                    "max_character_updates"}
                   & set(_json.loads((proj / "config.json").read_text(encoding="utf-8")))),
              "a DEFAULTS key was left on disk")
        before = sheet.read_bytes()
        _proj, lines2 = run({"source_lang": "zh", "target_lang": "en", "version": 20}, root)
        check("22d v021: an existing sheet is left byte-identical and reported as kept",
              sheet.read_bytes() == before
              and any("already exists" in ln for ln in lines2), f"lines={lines2}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, lines = run({"version": 20}, root, dry_run=True)
        check("22e v021: dry_run reports the creation and writes nothing",
              not (proj / "characters.json").exists()
              and any("created characters.json" in ln for ln in lines),
              f"lines={lines}")

    block = {"base_url": "http://mine:9999/v1", "model": "m1"}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, lines = run({"version": 20, "providers": {
            "translator": dict(block), "glossary": dict(block),
            "characters": dict(block)}}, root)
        disk = _json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("22f v021: drops a characters block exactly equal to glossary",
              "characters" not in disk["providers"]
              and any("dropped providers.characters" in ln for ln in lines),
              f"providers={sorted(disk['providers'])} lines={lines}")
        check("22g v021: the parent block it mirrored is untouched",
              disk["providers"]["glossary"] == [block]
              or disk["providers"]["glossary"] == block,
              f"glossary={disk['providers']['glossary']!r}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, lines = run({"version": 20, "providers": {
            "translator": dict(block), "characters": dict(block)}}, root)
        disk = _json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("22h v021: with no glossary key it compares against translator",
              "characters" not in disk["providers"]
              and any("providers.translator" in ln for ln in lines), f"lines={lines}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, lines = run({"version": 20, "providers": {
            "glossary": dict(block),
            "characters": {"base_url": "http://mine:9999/v1", "model": "chosen"}}}, root)
        disk = _json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("22i v021: an authored block that differs in any value is kept",
              disk["providers"]["characters"]["model"] == "chosen"
              and not any("dropped providers.characters" in ln for ln in lines),
              f"lines={lines}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, lines = run({"version": 20, "providers": {
            "glossary": [dict(block)], "characters": dict(block)}}, root)
        disk = _json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("22j v021: the legacy bare-dict shape compares equal to a one-block array",
              "characters" not in disk["providers"], f"lines={lines}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, lines = run({"version": 20, "providers": {
            "glossary": dict(block), "characters": dict(block)}}, root, dry_run=True)
        disk = _json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("22k v021: dry_run reports the drop without rewriting",
              "characters" in disk["providers"]
              and any("dropped providers.characters" in ln for ln in lines),
              f"lines={lines}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, _ = run({"version": 20, "providers": {
            "glossary": dict(block), "characters": dict(block)}}, root)
        snap = {p.name: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
        _p = v021.migrate(proj, shipped)
        after = {p.name: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
        check("22l v021: a second call writes nothing",
              snap == after and any("already exists" in ln for ln in _p),
              f"lines={_p}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, _ = run({"version": 20, "source_lang": "zh", "target_lang": "en",
                       "providers": {"translator": dict(block),
                                     "glossary": dict(block),
                                     "characters": dict(block)}}, root)
        cfg = config.load_config(proj)
        check("22m v021: the rewritten config still loads and characters follows glossary",
              config.provider_list(cfg, "characters") == config.provider_list(cfg, "glossary"),
              f"characters={config.provider_list(cfg, 'characters')!r}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj = root / "proj"
        proj.mkdir()
        (proj / "config.json").write_text("{not valid json", encoding="utf-8", newline="\n")
        before = (proj / "config.json").read_bytes()
        lines = v021.migrate(proj, shipped)
        check("22n v021: an unreadable config.json is left byte-identical",
              (proj / "config.json").read_bytes() == before
              and not any("dropped providers.characters" in ln for ln in lines),
              f"lines={lines}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj = root / "proj"
        proj.mkdir()
        (proj / "config.json").write_text("[1, 2, 3]\n", encoding="utf-8", newline="\n")
        before = (proj / "config.json").read_bytes()
        v021.migrate(proj, shipped)
        check("22o v021: a non-object config.json is left byte-identical",
              (proj / "config.json").read_bytes() == before)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj, _ = run({"version": 20, "source_lang": "zh", "target_lang": "en",
                       "novel_title": "测试小说",
                       "providers": {"glossary": dict(block),
                                     "characters": dict(block)}}, root)
        disk = _json.loads((proj / "config.json").read_text(encoding="utf-8"))
        check("22p v021: sibling keys and non-ASCII values survive the rewrite",
              disk.get("novel_title") == "测试小说"
              and disk.get("source_lang") == "zh"
              and "characters" not in disk["providers"],
              f"disk={disk!r}")


def case_20_v018() -> None:
    """v018.migrate called directly: report-only for CONFIG, but NOT a no-op.

    The half of this step that is report-only is the part that can go wrong
    silently: materializing `providers.verify` into a project would pin one
    machine's endpoint where it out-ranks config.local.json, the exact behaviour
    the v016 overlay chain removed. So config.json must come out byte-identical,
    while the report still names what the job resolves to.

    The half that DOES write is sync_templates, which copies the two prompts the
    job needs so `verify` is runnable immediately. A step that copied nothing, or
    that claimed in its docstring to write nothing while copying two files, both
    pass a gate that only reads report lines -- so this case asserts the files,
    not the prose. Idempotence is asserted the same way: a second run must add no
    new template lines and must not touch config.json again.
    """
    SHIPPED = {"glossary_verify.md": "verify task rubric\n",
               "consensus_verify.md": "verify arbitration\n"}

    def make_src(root: Path, name: str) -> Path:
        src = root / name
        src.mkdir()
        for tpl, body in SHIPPED.items():
            (src / tpl).write_text(body, encoding="utf-8", newline="\n")
        return src

    def make_project(root: Path, name: str, providers: dict) -> Path:
        proj = root / name
        proj.mkdir()
        (proj / "config.json").write_text(
            json.dumps({"version": 17, "providers": providers}, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        return proj

    NEW_JOB_LINE = ("[ok] config: providers.verify is a new job (v018) - it "
                    "inherits the translator's provider blocks until you author "
                    "it; set providers.verify to point the whole-book drift scan "
                    "at its own models, or providers.consensus_verify to "
                    "arbitrate its fan-out differently.")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = make_src(root, "ship")

        proj = make_project(root, "unauthored", {
            "translator": [{"base_url": "http://x/v1", "model": "t"}],
            "consensus": {"base_url": "http://x/v1", "model": "c"},
        })
        before = (proj / "config.json").read_bytes()
        lines = v018.migrate(proj, src, confirm=refuse_confirm)
        check("20a v018: an unauthored verify job is reported with the line "
              "naming what it resolves to and how to change it",
              lines[0] == NEW_JOB_LINE, f"lines={lines!r}")
        check("20b v018: config.json is BYTE-IDENTICAL afterwards -- the job is "
              "a schema addition the read-time layering resolves on its own, and "
              "materializing it is the pre-v016 behaviour",
              (proj / "config.json").read_bytes() == before,
              "v018 rewrote config.json")
        copied = sorted(p.name for p in (proj / "templates").glob("*.md")) \
            if (proj / "templates").is_dir() else []
        check("20c v018: the two templates the job needs ARE written into the "
              "project -- the step does not merely report",
              copied == sorted(SHIPPED), f"copied={copied!r}")
        check("20d and they land byte-identical to the shipped copies, so the "
              "job is runnable as-is",
              all((proj / "templates" / t).read_text(encoding="utf-8") == body
                  for t, body in SHIPPED.items()), "")
        second = v018.migrate(proj, src, confirm=refuse_confirm)
        check("20e v018: idempotent -- the second run repeats the config line, "
              "adds no template lines and rewrites nothing",
              second == [NEW_JOB_LINE]
              and (proj / "config.json").read_bytes() == before,
              f"second={second!r}")

        authored = make_project(root, "authored", {
            "translator": [{"base_url": "http://x/v1", "model": "t"}],
            "verify": [{"base_url": "http://y/v1", "model": "v"}],
        })
        authored_before = (authored / "config.json").read_bytes()
        out_authored = v018.migrate(authored, src, confirm=refuse_confirm)
        check("20f v018: a project that already authored providers.verify is "
              "told so, naming the model it resolves to, and its config is still "
              "untouched",
              any("was already authored" in line and "v" in line
                  for line in out_authored)
              and (authored / "config.json").read_bytes() == authored_before,
              f"out={out_authored!r}")

        dry = make_project(root, "dry", {"translator": [
            {"base_url": "http://x/v1", "model": "t"}]})
        dry_before = snapshot(dry)
        out_dry = v018.migrate(dry, src, dry_run=True, confirm=refuse_confirm)
        check("20g v018: --dry-run reports the config line and both template "
              "additions, and creates nothing",
              out_dry[0] == NEW_JOB_LINE
              and [line for line in out_dry
                   if line.startswith("[ok] templates + ")] == [
                  "[ok] templates + consensus_verify.md (new)",
                  "[ok] templates + glossary_verify.md (new)"]
              and snapshot(dry) == dry_before,
              f"out={out_dry!r}")


def case_21_v019() -> None:
    """v019.migrate called directly: templates only, never config.

    This step exists because the skill's glossary_verify.md changed, and because
    an edit to assets/templates/.history.json is migration-grade. The half that
    can go wrong silently is a step that claims to write nothing and then copies
    a file, or one that rewrites config.json because a constant moved nearby --
    so this case asserts the files on disk, not the prose, and asserts
    config.json is byte-identical.

    The consent half is sync_templates' and is inherited, so it is asserted
    here only where v019 leans on it: a customized copy is kept, not taken.
    """
    SHIPPED = {"glossary_verify.md": "verify task rubric\n"}

    def make_src(root: Path, name: str) -> Path:
        src = root / name
        src.mkdir()
        for tpl, body in SHIPPED.items():
            (src / tpl).write_text(body, encoding="utf-8", newline="\n")
        return src

    def make_project(root: Path, name: str) -> Path:
        proj = root / name
        proj.mkdir()
        (proj / "config.json").write_text(
            json.dumps({"version": 18, "providers": {
                "translator": [{"base_url": "http://x/v1", "model": "t"}]}},
                indent=2) + "\n",
            encoding="utf-8", newline="\n")
        return proj

    NOTE = v019._NOTE

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = make_src(root, "ship")

        proj = make_project(root, "plain")
        before = (proj / "config.json").read_bytes()
        lines = v019.migrate(proj, src, confirm=refuse_confirm)
        check("21a v019: the behaviour change is REPORTED, naming blocks and the "
              "counts the prompt now states",
              lines[0] == NOTE and "block" in lines[0] and "occurrence" in lines[0],
              f"lines={lines!r}")
        check("21b v019: config.json is BYTE-IDENTICAL afterwards -- the batch "
              "cap is a constant, not a config key",
              (proj / "config.json").read_bytes() == before,
              "v019 rewrote config.json")
        copied = proj / "templates" / "glossary_verify.md"
        check("21c v019: the rubric IS synced into a project that has none, so "
              "the step is not report-only",
              copied.is_file()
              and copied.read_text(encoding="utf-8")
              == SHIPPED["glossary_verify.md"], f"copied={copied.exists()}")
        second = v019.migrate(proj, src, confirm=refuse_confirm)
        check("21d v019: idempotent -- the second run repeats the note, adds no "
              "template line and rewrites nothing",
              second == [NOTE]
              and (proj / "config.json").read_bytes() == before, f"second={second!r}")

        custom = make_project(root, "custom")
        asked: list[str] = []

        def no_confirm(question: str) -> bool:
            asked.append(question)
            return False

        write = custom / "templates"
        write.mkdir()
        mine = "my own rubric, keep me\n"
        (write / "glossary_verify.md").write_text(mine, encoding="utf-8", newline="\n")
        out_custom = v019.migrate(custom, src, confirm=no_confirm)
        check("21e v019: a project whose copy drifted is left ALONE when consent "
              "is declined -- a customization is not a leftover",
              (write / "glossary_verify.md").read_text(encoding="utf-8") == mine
              and len(asked) == 1
              and any("kept" in line for line in out_custom),
              f"out={out_custom!r} asked={asked!r}")
        forced = v019.migrate(custom, src, force=True)
        check("21f v019: and --force refreshes it, so the rubric can be brought "
              "current deliberately",
              (write / "glossary_verify.md").read_text(encoding="utf-8")
              == SHIPPED["glossary_verify.md"]
              and any("--force" in line for line in forced), f"out={forced!r}")

        dry = make_project(root, "dry")
        dry_before = snapshot(dry)
        out_dry = v019.migrate(dry, src, dry_run=True, confirm=refuse_confirm)
        check("21g v019: --dry-run reports the note and the template it would "
              "copy, and creates nothing",
              out_dry == [NOTE, "[ok] templates + glossary_verify.md (new)"]
              and snapshot(dry) == dry_before, f"out={out_dry!r}")

        check("21h v019: VERSION matches the filename", v019.VERSION == 19, "")
        check("21i v019: DESCRIPTION is one line",
              isinstance(v019.DESCRIPTION, str)
              and "\n" not in v019.DESCRIPTION, "")


def main() -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    case_1_v001()
    case_2_walker()
    case_3_not_a_project()
    case_4_real_chain()
    case_5_confirm_prompt()
    case_6_v002()
    case_7_v004()
    case_8_v005()
    case_9_v007()
    case_10_sync_bom()
    case_11_v008()
    case_12_v010()
    case_13_v011()
    case_14_v012()
    case_15_v013()
    case_16_v014()
    case_17_v015()
    case_18_migrate_never_requires_the_endpoint_it_repairs()
    case_19_v017()
    case_20_v018()
    case_20b_v020_report()
    case_21_v019()
    case_22_v021()

    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        print("failed checks:")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
