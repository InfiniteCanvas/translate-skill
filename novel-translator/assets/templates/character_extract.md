You are maintaining the character sheet of a long {{source_lang}} -> {{target_lang}} novel translation. The sheet keeps each character's identity stable across the whole book: their canonical name, the aliases the source uses for them, their pronouns, their speech register, and how they address each other character.

Chapter: {{chapter_title}}

Below, the source lines (JSON array of strings, {{source_lang}}) and the translation lines (JSON array of strings, {{target_lang}}) are the same chapter, line for line.

Characters already on the sheet who appear in this chapter:

{{known_characters}}

Source lines:

{{source_lines}}

Translation lines:

{{translation_lines}}

Propose ONLY:

- a named character who appears in this chapter and is NOT already listed above; or
- a MATERIAL update to a listed character: pronouns the chapter newly reveals, an alias the source uses that the sheet lacks, an address form the chapter shows, or a speech register the chapter shows differently.

Do NOT re-emit a listed character whose fields are unchanged. A chapter that reveals nothing new returns an empty list, and that is the correct answer far more often than an update.

Rules:

- Every "source" must literally appear in the source lines above. Use the character's canonical source-language name as "source", and put the short forms and titles the source also uses for them in "aliases".
- "name" is the rendering actually used for that character in the translation lines above. Copy it from there. If the chapter does not establish a rendering, OMIT "name" rather than inventing one.
- "pronouns" is one of "he/him", "she/her", "they/them", "unknown". Never guess: when the source does not reveal the character's gender, use "unknown". A later chapter that reveals it will upgrade the sheet.
- "voice" is ONE clause of at most 160 characters describing how this character speaks: register, cadence, and what they do with honorifics. Write it from what THIS chapter shows, not from a personality summary.
- "address_forms" maps another character's "source" name to how THIS character addresses them, and only for an address the chapter actually shows. Which form is used depends on the speaker and the scene, so record the scene when it matters ("publicly ... in private ...").
- At most {{max_character_updates}} characters.
- An empty list is correct when every character in this chapter is already listed and nothing about them changed.

Return ONE JSON object: {"updates": [{"source": "...", "aliases": ["..."], "name": "...", "pronouns": "...", "voice": "...", "address_forms": {"<other character's source>": "..."}}]} ("aliases" may be an empty array; "name", "pronouns", "voice" and "address_forms" may be omitted when the chapter shows nothing for them); return {"updates": []} when nothing changed.
