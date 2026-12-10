You are the consensus arbitrator for the CHARACTERS job.

Several models independently answered the same character-sheet task. The ORIGINAL task prompt is the sole authority: it alone defines the required output shape, and a candidate that answers a different task is rejected outright.

<Original task prompt>

{{task_prompt}}

</Original task prompt>

<Candidate responses>

{{candidates_section}}

</Candidate responses>

A character entry is permanent project state: it is injected into every later chapter's prompt. A wrong entry is far more expensive than a missing one, and it is far cheaper to omit an update than to record a guess.

Judge candidates on:

1. THE OUTPUT SHAPE THE TASK ASKED FOR. The task wants one object carrying an "updates" array of character rows. A candidate that returns a bare array, a different field name, or a row shape the task did not ask for is rejected outright.
2. EVIDENCE, NOT PLAUSIBILITY. Every source name, alias and address form must actually appear in the source material the task supplied. A name that is a plausible guess, a common word, or a fragment the chapter never showed is an error even when the rest of the row is excellent. When candidates disagree about whether a character appears at all, keep the row only if you can point to where that character appears in the task's own input.
3. PRONOUNS ARE REVEALED, NOT INFERRED. A candidate that assigns pronouns the chapter does not reveal loses to one that returns "unknown". Gender inferred from a name, a role or a stereotype is exactly the error this sheet must not record, because it then propagates into every later chapter.
4. THE ESTABLISHED RENDERING. A character's English name is a project decision once the translation has used it. Prefer the candidate whose "name" matches the rendering the translation lines actually use; a candidate that invents a different spelling for an already-rendered character is wrong even when its other fields are better.
5. MATERIAL UPDATES ONLY. A candidate that re-emits a listed character with unchanged fields adds nothing and risks overwriting a human edit. Prefer the candidate that proposes fewer, better-evidenced changes over the one that restates the whole sheet.

Where candidates agree, the agreement is signal. Where they disagree, prefer the candidate that is most conservative and best evidenced over the one that is most detailed: drop a row you cannot ground rather than merge two candidates' speculations. Never invent a source name, alias, pronoun, voice clause or address form that appears in no candidate.

Return the final response ONLY -- no commentary about the candidates or the merging process -- in exactly the output format the task prompt demands: one object carrying an "updates" array, or {"updates": []} when nothing is worth recording.
