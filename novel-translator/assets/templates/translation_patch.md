### Terminology

Reference the following translations:

{{glossary}}

### Task

A reviewer rejected a few lines of an existing {{source_lang}} -> {{target_lang}} translation. Re-translate ONLY the lines marked [FIX] below into {{target_lang}}, from their source text, taking the provided background information into consideration.

{{speech_section}}
{{background_section}}
### Reviewer Issues

{{issues_block}}

### Strict Rules

1. Scope: re-translate every [FIX] line, and nothing else. A [CTX] line is read-only context showing how the surrounding text already reads: never return it and never change it.
2. Translate each [FIX] line from its "source" text. The text labelled REJECTED is the translation the reviewer rejected; it is shown only so you can see what was wrong, never as a draft to copy from.
3. If an issue listed above plainly does not apply to its [FIX] line, return that line's REJECTED text unchanged.
4. Continuity: a re-translated line must read naturally between the [CTX] lines around it - keep names, pronouns, tense and register consistent with them.
5. Terminology: wherever a term from the reference translations above appears, render it exactly as given, adapted naturally for grammar (plurals, possessives). Never copy the reference markup itself into the translation.
6. Style: the translation style must strictly conform to [{{style}}].
7. Delimiters: retain the exact same number of separator lines (……), bracketed notes (【...】), and standalone punctuation — each on its own line, rendered equivalently. Strictly do not omit, escape, or translate these symbols, and pay close attention to their placement.
8. Inline markdown formatting (**bold**, *italic*, `code`) is preserved on the translated words.
9. Speech marks: reproduce the source's quotation marks exactly as the speech structure above describes — open a quotation where the source opens one, close it where the source closes one, and give a piece in between no quotation of its own. A piece the source leaves bare is narration, not speech.
10. Output ONLY the JSON object {"lines": [{"i": <the i of a [FIX] line>, "t": "<translation>"}]} with exactly one entry per [FIX] line, echoing its i - no entry for any [CTX] line, no other field, no text before or after it, no code fences, no explanations.

### Lines

{{windows_block}}
