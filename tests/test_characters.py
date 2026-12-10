# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0"]
# ///
import json
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "novel-translator" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib import characters, project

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


def entry(source: str, **kw) -> dict:
    base = {"source": source, "aliases": [], "name": "", "pronouns": "unknown",
            "voice": "", "address_forms": {}}
    base.update(kw)
    return base


def sheet(*entries) -> dict:
    return {"version": 1, "characters": list(entries)}


def write_sheet(root: Path, data: dict) -> None:
    (root / "characters.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")


def read_disk(root: Path) -> dict:
    return json.loads((root / "characters.json").read_text(encoding="utf-8-sig"))


def case_1_matching() -> None:
    data = sheet(entry("修仙界"), entry("仙界"))
    pairs = characters.contextual(data, "他走进修仙界。", 30)
    check("1a longest-first: a nested source is not also credited",
          [p[0]["source"] for p in pairs] == ["修仙界"], f"pairs={pairs}")
    check("1b longest-first: the credited count is the occurrence count",
          pairs[0][1] == 1, f"count={pairs[0][1]}")

    shared = sheet(entry("林凡", aliases=["凡哥"]), entry("凡哥"))
    pairs = characters.contextual(shared, "凡哥来了。凡哥走了。", 30)
    check("1c shared string: each owner credited once per occurrence",
          sorted((p[0]["source"], p[1]) for p in pairs) == sorted([("林凡", 2), ("凡哥", 2)]),
          f"pairs={[(p[0]['source'], p[1]) for p in pairs]}")

    ranked = sheet(
        entry("alpha", last_updated_chapter="CHAPTER_0001.md"),
        entry("beta", last_updated_chapter="CHAPTER_0009.md"),
        entry("gamma", last_updated_chapter="CHAPTER_0009.md"))
    pairs = characters.contextual(ranked, "alpha beta gamma", 2)
    check("1d cap ranking: recency is applied BEFORE the cap, then source asc",
          [p[0]["source"] for p in pairs] == ["beta", "gamma"],
          f"order={[p[0]['source'] for p in pairs]}")

    counted = sheet(
        entry("alpha", last_updated_chapter="CHAPTER_0009.md"),
        entry("beta", last_updated_chapter="CHAPTER_0001.md"))
    pairs = characters.contextual(counted, "beta beta alpha", 2)
    check("1e count outranks recency",
          [p[0]["source"] for p in pairs] == ["beta", "alpha"],
          f"order={[p[0]['source'] for p in pairs]}")

    check("1f no match: empty list", characters.contextual(sheet(entry("甲")), "乙丙", 30) == [])
    check("1g empty sheet: empty list", characters.contextual(sheet(), "甲", 30) == [])
    check("1h zero cap: empty list", characters.contextual(sheet(entry("甲")), "甲", 0) == [])

    malformed = {"version": 1, "characters": [{"source": 123, "name": "X"}, entry("甲")]}
    pairs = characters.contextual(malformed, "甲", 30)
    check("1i non-string source never reaches the matcher",
          [p[0]["source"] for p in pairs] == ["甲"], f"pairs={pairs}")
    bad_alias = sheet(entry("甲", aliases="乙"))
    check("1j a string aliases field does not become single-char matchables",
          characters.contextual(bad_alias, "乙", 30) == [])


def case_2_snapshot_and_replace() -> None:
    data = sheet(entry("甲", aliases=["A"], voice="old", address_forms={"乙": "form"}))
    before = characters.snapshot(data)
    live = data["characters"][0]
    live["voice"] = "mutated"
    live["aliases"].append("B")
    live["address_forms"]["丙"] = "other"
    check("2a snapshot is a deep copy: scalar, list and dict all immune",
          before["甲"]["voice"] == "old" and before["甲"]["aliases"] == ["A"]
          and before["甲"]["address_forms"] == {"乙": "form"},
          f"before={before}")

    data = sheet(entry("甲", voice="old"), entry("乙", voice="keep"))
    before = characters.snapshot(data)
    original = data["characters"][0]
    data, modified, reasons = characters.apply_updates(
        data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
    check("2b apply_updates replaces the dict rather than mutating it",
          original["voice"] == "old" and data["characters"][0] is not original,
          f"original={original}")
    check("2c an entry no proposal names stays byte-equal to the snapshot",
          data["characters"][1] == before["乙"], f"untouched={data['characters'][1]}")
    check("2d modified holds exactly the changed source",
          modified == {"甲"} and reasons == [], f"modified={modified} reasons={reasons}")
    check("2e last_updated_chapter stamped on the changed entry only",
          data["characters"][0].get("last_updated_chapter") == "CHAPTER_0002.md"
          and "last_updated_chapter" not in data["characters"][1],
          f"chars={data['characters']}")

    data = sheet(entry("甲", name="Jia", voice="same", aliases=["A"],
                       last_updated_chapter="CHAPTER_0001.md"))
    before = characters.snapshot(data)
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "name": "Jia", "voice": "same", "aliases": ["A"]}],
        "CHAPTER_0009.md")
    check("2f a verbatim re-emit is not a modification and is not stamped",
          modified == set() and data["characters"][0] == before["甲"],
          f"modified={modified} entry={data['characters'][0]}")


def case_3_merge_rules() -> None:
    data = sheet(entry("甲", aliases=["A", "B"], first_seen_chapter="CHAPTER_0001.md"))
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "aliases": ["B", "C", "A", "C"]}], "CHAPTER_0005.md")
    check("3a aliases union is order-preserving and deduped",
          data["characters"][0]["aliases"] == ["A", "B", "C"],
          f"aliases={data['characters'][0]['aliases']}")
    check("3b first_seen_chapter preserved",
          data["characters"][0]["first_seen_chapter"] == "CHAPTER_0001.md")

    data = sheet(entry("甲", pronouns="she/her"))
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "pronouns": "unknown"}], "CHAPTER_0002.md")
    check("3c a known pronoun is never downgraded to unknown",
          data["characters"][0]["pronouns"] == "she/her" and modified == set(),
          f"pronouns={data['characters'][0]['pronouns']} modified={modified}")
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "pronouns": "they/them"}], "CHAPTER_0003.md")
    check("3d a known pronoun may be replaced by another known one",
          data["characters"][0]["pronouns"] == "they/them" and modified == {"甲"})
    data = sheet(entry("甲", pronouns="unknown"))
    data, _, _ = characters.apply_updates(
        data, [{"source": "甲", "pronouns": "he/him"}], "CHAPTER_0002.md")
    check("3e unknown is upgraded when the source reveals pronouns",
          data["characters"][0]["pronouns"] == "he/him")
    data = sheet(entry("甲", pronouns="she/her"))
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "pronouns": "   "}], "CHAPTER_0002.md")
    check("3f a blank pronoun leaves the stored one alone",
          data["characters"][0]["pronouns"] == "she/her" and modified == set())

    data = sheet(entry("甲"))
    data, _, _ = characters.apply_updates(
        data, [{"source": "甲", "voice": "v" * 400}], "CHAPTER_0002.md")
    check("3g voice truncated to 160 characters",
          len(data["characters"][0]["voice"]) == 160,
          f"len={len(data['characters'][0]['voice'])}")
    data = sheet(entry("甲", voice="kept"))
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "voice": ""}], "CHAPTER_0002.md")
    check("3h a blank voice never erases a stored one",
          data["characters"][0]["voice"] == "kept" and modified == set())

    data = sheet(entry("甲", address_forms={"乙": "old form", "丙": "keep"}))
    data, _, _ = characters.apply_updates(
        data, [{"source": "甲", "address_forms": {"乙": "new form", "丁": "  ", "戊": "added"}}],
        "CHAPTER_0002.md")
    check("3i address_forms merge per target; a blank form does not remove one",
          data["characters"][0]["address_forms"] == {"乙": "new form", "丙": "keep", "戊": "added"},
          f"forms={data['characters'][0]['address_forms']}")

    g = {"terms": [{"source": "甲", "translation": "Jia Canonical"},
                   {"source": "其他", "variants": ["乙"], "translation": "Other Term"}]}
    data = sheet(entry("甲", name="Stale"), entry("乙", name="Stored"))
    data, _, _ = characters.apply_updates(
        data, [{"source": "甲", "name": "Model Guess"}, {"source": "乙", "name": "Proposed"}],
        "CHAPTER_0002.md", g)
    check("3j an exact glossary source match pins the name",
          data["characters"][0]["name"] == "Jia Canonical",
          f"name={data['characters'][0]['name']}")
    check("3k a VARIANT match does not pin an unrelated term's translation",
          data["characters"][1]["name"] == "Proposed",
          f"name={data['characters'][1]['name']}")
    data = sheet(entry("甲", name="Stored"))
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲"}], "CHAPTER_0002.md", {"terms": []})
    check("3l an absent proposed name leaves the stored one alone",
          data["characters"][0]["name"] == "Stored" and modified == set())
    g_blank = {"terms": [{"source": "甲", "translation": "   "}]}
    data = sheet(entry("甲", name="Stored"))
    data, _, _ = characters.apply_updates(
        data, [{"source": "甲", "name": "Proposed"}], "CHAPTER_0002.md", g_blank)
    check("3m a blank glossary translation does not pin",
          data["characters"][0]["name"] == "Proposed")

    data = sheet()
    data, modified, _ = characters.apply_updates(
        data, [{"source": "新", "name": "New"}], "CHAPTER_0007.md")
    check("3n a new entry is stamped with first_seen and last_updated",
          modified == {"新"}
          and data["characters"][0]["first_seen_chapter"] == "CHAPTER_0007.md"
          and data["characters"][0]["last_updated_chapter"] == "CHAPTER_0007.md",
          f"entry={data['characters']}")

    data = sheet()
    data, modified, reasons = characters.apply_updates(
        data, [{"source": "甲"}, {"source": "乙"}, {"source": "丙"}],
        "CHAPTER_0002.md", None, 2)
    check("3o rows beyond the cap are skipped with a reason naming the cap",
          modified == {"甲", "乙"} and len(reasons) == 1 and "cap of 2" in reasons[0],
          f"modified={modified} reasons={reasons}")

    data = sheet(entry("keep"))
    rows = ["not an object", {"source": "  "}, {"source": 123},
            {"source": "甲", "aliases": "not a list"},
            {"source": "乙", "voice": 5},
            {"source": "丙", "address_forms": {"x": 3}},
            {"source": "丁", "pronouns": []},
            {"source": "ok", "name": "Good"}]
    data, modified, reasons = characters.apply_updates(data, rows, "CHAPTER_0002.md")
    check("3p malformed rows are skipped and the valid ones still land",
          modified == {"ok"} and len(reasons) == 7,
          f"modified={modified} reasons={reasons}")
    data, modified, reasons = characters.apply_updates(sheet(), [], "CHAPTER_0002.md")
    check("3q an empty updates list writes nothing",
          modified == set() and reasons == [] and data["characters"] == [])


def case_4_save_diff() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲", voice="old"), entry("乙", voice="keep"))
        write_sheet(root, data)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        disk = read_disk(root)
        disk["characters"][1]["voice"] = "manual edit"
        write_sheet(root, disk)
        reasons = characters.save_diff(root, data, before, modified)
        after = read_disk(root)
        check("4a a concurrent edit to an UNTOUCHED entry survives",
              after["characters"][1]["voice"] == "manual edit", f"after={after}")
        check("4b the stage's own change still lands",
              after["characters"][0]["voice"] == "new" and reasons == [],
              f"after={after} reasons={reasons}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲", voice="old"))
        write_sheet(root, data)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        disk = read_disk(root)
        disk["characters"][0]["voice"] = "manual wins"
        write_sheet(root, disk)
        reasons = characters.save_diff(root, data, before, modified)
        after = read_disk(root)
        check("4c a concurrent edit wins even over an entry the stage TOUCHED",
              after["characters"][0]["voice"] == "manual wins"
              and any("kept your edit" in r for r in reasons),
              f"after={after} reasons={reasons}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲", voice="old"), entry("乙"))
        write_sheet(root, data)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        (root / "characters.json").unlink()
        reasons = characters.save_diff(root, data, before, modified)
        check("4d a mid-flight deletion writes nothing and says so",
              not (root / "characters.json").exists() and len(reasons) == 1,
              f"exists={(root / 'characters.json').exists()} reasons={reasons}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲"))
        write_sheet(root, data)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        (root / "characters.json").write_text("{not json", encoding="utf-8")
        raw = (root / "characters.json").read_bytes()
        reasons = characters.save_diff(root, data, before, modified)
        check("4e an unreadable file at flush is left byte-identical",
              (root / "characters.json").read_bytes() == raw and len(reasons) == 1,
              f"reasons={reasons}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲", voice="same"))
        (root / "characters.json").write_text(
            '{"version":1,"characters":[{"source":"甲","voice":"same"}]}',
            encoding="utf-8", newline="\n")
        raw = (root / "characters.json").read_bytes()
        before = characters.snapshot(data)
        reasons = characters.save_diff(root, data, before, set())
        check("4f an empty modified set neither reads nor writes",
              (root / "characters.json").read_bytes() == raw and reasons == [])
        disk = read_disk(root)
        disk["characters"][0]["voice"] = "same"
        (root / "characters.json").write_text(
            json.dumps(disk, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8", newline="\n")
        raw = (root / "characters.json").read_bytes()
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "same"}], "CHAPTER_0002.md")
        data["characters"][0]["voice"] = "stage value"
        modified = {"甲"}
        reasons = characters.save_diff(root, data, before, modified)
        check("4g the changed guard leaves a hand-formatted file byte-identical "
              "even with a non-empty modified set",
              (root / "characters.json").read_bytes() == raw
              and any("kept your edit" in r for r in reasons),
              f"modified={modified} reasons={reasons}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        raw_sheet = {"version": 1, "characters": [{"source": 123, "name": "bad"},
                                                  entry("甲", voice="old")]}
        write_sheet(root, raw_sheet)
        data, reason = characters.read(root)
        check("4h read drops the malformed entry and names the drop",
              len(data["characters"]) == 1 and reason and "1" in reason,
              f"data={data} reason={reason}")
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        characters.save_diff(root, data, before, modified)
        after = read_disk(root)
        check("4i the raw re-read preserves the malformed entry on disk",
              len(after["characters"]) == 2 and after["characters"][0]["source"] == 123
              and after["characters"][1]["voice"] == "new", f"after={after}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲"))
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "name": "New"}], "CHAPTER_0002.md")
        write_sheet(root, sheet(entry("甲", name="already there")))
        reasons = characters.save_diff(root, data, before, modified)
        after = read_disk(root)
        check("4j a new source the disk already has keeps the disk value",
              after["characters"][0]["name"] == "already there"
              and any("kept your edit" in r for r in reasons),
              f"after={after} reasons={reasons}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet()
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "name": "First"}], "CHAPTER_0001.md")
        reasons = characters.save_diff(root, data, before, modified)
        check("4k a missing file with an empty baseline is created",
              (root / "characters.json").is_file() and reasons == []
              and read_disk(root)["characters"][0]["source"] == "甲")


def case_5_read_policy() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data, reason = characters.read(root)
        check("5a missing file: empty sheet and no reason",
              data == characters.empty() and reason is None, f"data={data} reason={reason}")
        (root / "characters.json").write_text(
            "\ufeff" + json.dumps(sheet(entry("甲")), ensure_ascii=False),
            encoding="utf-8", newline="\n")
        data, reason = characters.read(root)
        check("5b BOM-tolerant read",
              reason is None and data["characters"][0]["source"] == "甲", f"reason={reason}")
        (root / "characters.json").write_text("[1,2]", encoding="utf-8")
        data, reason = characters.read(root)
        check("5c wrong shape: empty sheet plus a reason",
              data == characters.empty() and bool(reason), f"reason={reason}")
        (root / "characters.json").write_text("{broken", encoding="utf-8")
        data, reason = characters.read(root)
        check("5d unreadable: empty sheet plus a reason",
              data == characters.empty() and bool(reason), f"reason={reason}")
        data, reason = characters.read(root)
        check("5e read prints nothing", reason is not None)


def case_6_renderers() -> None:
    check("6a render_section empty: empty string", characters.render_section([]) == "")
    check("6b render_known empty: empty string", characters.render_known([]) == "")
    matched = [(entry("林凡", aliases=["凡哥"], name="Lin Fan", pronouns="he/him",
                      voice="terse", address_forms={"苏婉": "Junior Sister Su"}), 2)]
    block = characters.render_section(matched)
    check("6c block carries the header and the full line",
          block.startswith("[Character Voices]")
          and "- Lin Fan (林凡 / 凡哥, he/him): terse" in block
          and 'Address: 苏婉 -> Junior Sister Su' in block, f"block={block}")
    banned = ("verdict", "terms", "notes", "note", "recap", "### Source Data", "Flagged Terms")
    guidance = block.splitlines()[-1]
    check("6d the shipped guidance line carries no sniff token",
          not any(token in guidance for token in banned),
          f"hits={[t for t in banned if t in guidance]}")
    check("6e the guidance line names no task number and no verdict rule",
          "task 1" not in block and "tasks 1" not in block, f"block={block}")
    bare = characters.render_section([(entry("甲"), 1)])
    check("6f unknown pronouns, empty voice and empty name drop their clauses",
          bare.splitlines()[1] == "- 甲 (甲)", f"line={bare.splitlines()[1]}")
    known = characters.render_known(matched)
    rows = json.loads(known)
    check("6g render_known emits exactly the six sheet fields",
          set(rows[0]) == {"source", "aliases", "name", "pronouns", "voice", "address_forms"},
          f"keys={sorted(rows[0])}")
    check("6h render_known keeps non-ASCII unescaped", "林凡" in known, f"known={known}")


def case_7_paths() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        check("7a paths exposes characters.json",
              project.paths(root)["characters"] == root / "characters.json")
        characters.save(root, sheet(entry("甲")))
        text = (root / "characters.json").read_text(encoding="utf-8")
        check("7b save writes indent 2, unescaped non-ASCII, one trailing newline",
              text.endswith("\n") and not text.endswith("\n\n")
              and "甲" in text and '\\u' not in text, f"text={text!r}")


def case_8_regressions() -> None:
    data = sheet({"source": "甲", "name": "Jia", "voice": "terse"})
    before = characters.snapshot(data)
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "name": "Jia", "voice": "terse"}], "CHAPTER_0002.md")
    check("8a a verbatim re-emit of an entry with NO pronouns key is not a modification",
          modified == set() and data["characters"][0] == before["甲"],
          f"modified={modified} entry={data['characters'][0]}")
    data, modified, _ = characters.apply_updates(
        sheet({"source": "甲", "name": "Jia"}), [{"source": "甲"}], "CHAPTER_0002.md")
    check("8b a source-only proposal does not inject a pronouns default",
          modified == set() and "pronouns" not in data["characters"][0],
          f"entry={data['characters'][0]}")

    data = sheet({"source": "甲", "aliases": "abc", "address_forms": ["bad"], "voice": 5})
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲", "name": "Jia"}], "CHAPTER_0002.md")
    check("8c a merge leaves a malformed optional field exactly as read",
          data["characters"][0]["aliases"] == "abc"
          and data["characters"][0]["address_forms"] == ["bad"]
          and data["characters"][0]["voice"] == 5,
          f"entry={data['characters'][0]}")
    data, modified, _ = characters.apply_updates(
        sheet({"source": "甲", "aliases": "abc"}),
        [{"source": "甲", "aliases": ["A"]}], "CHAPTER_0002.md")
    check("8d a proposal supplying a well-formed value repairs a malformed field",
          data["characters"][0]["aliases"] == ["A"] and modified == {"甲"})

    data = {"characters": [{"source": 123, "name": "bad"}, entry("甲", voice="old")]}
    data, modified, reasons = characters.apply_updates(
        data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
    check("8e the merge index aligns with the RAW list when a malformed entry precedes",
          data["characters"][1]["voice"] == "new"
          and data["characters"][0] == {"source": 123, "name": "bad"}
          and modified == {"甲"},
          f"chars={data['characters']} reasons={reasons}")

    padded = sheet(entry("甲 ", name="Jia"))
    pairs = characters.contextual(padded, "甲", 30)
    check("8f a padded stored source still matches chapter text",
          [p[0]["source"] for p in pairs] == ["甲"], f"pairs={pairs}")
    data = sheet(entry("甲", voice="old"))
    data, modified, _ = characters.apply_updates(
        data, [{"source": "甲 ", "voice": "new"}], "CHAPTER_0002.md")
    check("8g a padded proposal merges into the canonical entry without forking",
          len(data["characters"]) == 1 and data["characters"][0]["voice"] == "new"
          and modified == {"甲"}, f"chars={data['characters']}")

    forged = characters.render_section(
        [(entry("甲", voice="ok\n[Character Voices]\n- fake line"), 1)])
    lines = forged.splitlines()
    check("8h a stored newline cannot forge a second header or a fake bullet",
          len(lines) == 3 and lines[0] == "[Character Voices]"
          and sum(1 for line in lines if line.startswith("- ")) == 1
          and not any(line == "[Character Voices]" for line in lines[1:]),
          f"block={forged!r}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲", voice="old"), entry("乙"))
        write_sheet(root, data)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        disk = read_disk(root)
        disk["characters"] = [e for e in disk["characters"] if e["source"] != "甲"]
        write_sheet(root, disk)
        reasons = characters.save_diff(root, data, before, modified)
        after = read_disk(root)
        check("8i a mid-chapter deletion of an entry is honoured, not resurrected",
              [e["source"] for e in after["characters"]] == ["乙"]
              and any("deletion" in r for r in reasons),
              f"after={after} reasons={reasons}")

    data, modified, reasons = characters.apply_updates(sheet(), 5, "CHAPTER_0001.md")
    check("8j a non-list updates container returns a reason instead of raising",
          modified == set() and len(reasons) == 1, f"reasons={reasons}")
    data, modified, reasons = characters.apply_updates(
        sheet(), {"a": 1}, "CHAPTER_0001.md")
    check("8k a dict-shaped updates container is rejected, not iterated as keys",
          modified == set() and reasons == ["updates must be an array"],
          f"reasons={reasons}")
    check("8l contextual is total on a None cap and a None body",
          characters.contextual(sheet(entry("甲")), "甲", None) == []
          and characters.contextual(sheet(entry("甲")), None, 30) == [])
    check("8m a non-list characters field yields no entries rather than raising",
          characters.contextual({"characters": 5}, "甲", 30) == []
          and characters.snapshot({"characters": 5}) == {})

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "characters.json").write_text(
            json.dumps({"version": 1, "characters": [entry("甲")], "notes": "keep me"},
                       ensure_ascii=False), encoding="utf-8", newline="\n")
        data, reason = characters.read(root)
        characters.save(root, data)
        check("8n the read-save round trip preserves unknown top-level keys",
              read_disk(root).get("notes") == "keep me" and reason is None,
              f"disk={read_disk(root)}")
        write_sheet(root, {"version": 1, "characters": [entry("甲", voice="1"),
                                                        entry("甲", voice="2")]})
        data, reason = characters.read(root)
        check("8o a duplicate source is deduped at read and named in the reason",
              len(data["characters"]) == 1 and data["characters"][0]["voice"] == "1"
              and reason and "duplicate" in reason, f"data={data} reason={reason}")
        check("8p a deduped sheet renders one line for the character",
              len(characters.render_section(characters.contextual(data, "甲", 30)).splitlines()) == 3)

    data = sheet(entry("甲"))
    reasons = characters.save_diff(Path(tempfile.gettempdir()), data, {}, {"不存在"})
    check("8q a modified source absent from the sheet is reported, not silently skipped",
          len(reasons) == 1 and "不存在" in reasons[0], f"reasons={reasons}")


def case_9_delta_regressions() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        write_sheet(root, {"version": 1, "characters": [
            entry("甲", voice="1"), entry("甲", voice="2"), entry("乙", voice="b")]})
        data, reason = characters.read(root)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "3"}], "CHAPTER_0002.md")
        reasons = characters.save_diff(root, data, before, modified)
        after = read_disk(root)
        check("9a a differing duplicate does not fabricate a manual edit",
              reasons == [] and after["characters"][0]["voice"] == "3",
              f"reasons={reasons} after={after}")
        check("9b the later duplicate copies stay on disk untouched",
              len(after["characters"]) == 3 and after["characters"][1]["voice"] == "2"
              and after["characters"][2]["voice"] == "b", f"after={after}")

    check("9c every public entry point is total on a non-dict sheet",
          characters.snapshot(None) == {}
          and characters.contextual(None, "甲", 30) == []
          and characters.apply_updates(None, [], "CHAPTER_0001.md")[1] == set()
          and characters.render_section([]) == "")
    with tempfile.TemporaryDirectory() as td:
        reasons = characters.save_diff(Path(td), None, {}, {"甲"})
        check("9d save_diff reports rather than raising on a non-dict sheet",
              len(reasons) == 1, f"reasons={reasons}")
    data, modified, reasons = characters.apply_updates(
        sheet(), [{"source": "甲"}, {"source": "乙"}], "CHAPTER_0001.md", None, None)
    check("9e a None cap falls back to the shipped default instead of raising",
          modified == {"甲", "乙"} and reasons == [], f"modified={modified}")
    data, modified, reasons = characters.apply_updates(
        sheet(), [{"source": "甲"}, {"source": "乙"}], "CHAPTER_0001.md", None, 1)
    check("9f an explicit cap still skips with a reason naming it",
          modified == {"甲"} and len(reasons) == 1 and "cap of 1" in reasons[0],
          f"reasons={reasons}")


def case_10_flush_window() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲", voice="old"))
        write_sheet(root, data)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        real_index = characters._first_index
        fired: list[int] = []

        def racing(entries):
            if not fired:
                fired.append(1)
                disk = read_disk(root)
                disk["characters"][0]["voice"] = "landed in the window"
                write_sheet(root, disk)
            return real_index(entries)

        characters._first_index = racing
        try:
            reasons = characters.save_diff(root, data, before, modified)
        finally:
            characters._first_index = real_index
        after = read_disk(root)
        check("10a an edit landing between the read and the write aborts the "
              "flush instead of being overwritten",
              after["characters"][0]["voice"] == "landed in the window"
              and any("changed during the flush" in r for r in reasons),
              f"after={after} reasons={reasons}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = sheet(entry("甲", voice="old"))
        write_sheet(root, data)
        before = characters.snapshot(data)
        data, modified, _ = characters.apply_updates(
            data, [{"source": "甲", "voice": "new"}], "CHAPTER_0002.md")
        reasons = characters.save_diff(root, data, before, modified)
        after = read_disk(root)
        check("10b an undisturbed flush still writes",
              after["characters"][0]["voice"] == "new" and reasons == [],
              f"after={after} reasons={reasons}")


def main() -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    case_1_matching()
    case_2_snapshot_and_replace()
    case_3_merge_rules()
    case_4_save_diff()
    case_5_read_policy()
    case_6_renderers()
    case_7_paths()
    case_8_regressions()
    case_9_delta_regressions()
    case_10_flush_window()

    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        print("failed checks:")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
