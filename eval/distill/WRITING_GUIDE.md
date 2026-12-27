# Writing training examples from an article

You read one scientific article (`eval/data/distill/articles/<id>.json`) and write training examples for a small
model that will run inside the onyourbox-review app. The model learns four narrow tasks from you. Your answers are the
ground truth, so they must be exactly right. Quality matters far more than quantity.

The article file has `title`, `paragraphs` (body text with `section`) and `chunks`: ~90-word passages with an id
(`c0`, `c1`, …) and a page. Chunks are what the app retrieves from a cited source, so claims are checked against
chunks. Read the whole article before you write.

Write `eval/data/distill/claude/raw/<id>.jsonl`, one JSON object per line, UTF-8, no comments, no trailing commas.
Line 1: `{"task": "meta", "label": "<First author surname> <year>"}` (from the article; "Unknown" if absent).

## Hard rules (examples that break them are dropped)

- **Verbatim means verbatim.** `evidence_quote` is copied character-for-character from the text of one of the
  listed chunks: one or two whole sentences, no "...", no joining of pieces, no fixing of typos or hyphenation in
  the chunk. Editorial `span` and uncited `sentence` are copied exactly from the paragraph you give.
- An editorial `span` must occur **once** in its paragraph; make it long enough to be unique (a few words).
- Valid values only:
  - claim verdict: `supported`, `partially_supported`, `not_supported`, `contradicted`, `not_found`, `author_appraisal`
  - numbers: `consistent`, `mismatch`, `not_applicable`
  - editorial category: `grammar`, `spelling`, `punctuation`, `word_choice`, `clarity`, `concision`, `terminology`, `tone`
  - paraphrase verdict: `close_paraphrase`, `translation`, `common_knowledge`, `independent`
- Romanian text uses correct diacritics (ă, â, î, ș, ț with comma below), except where a missing diacritic is the
  error you inject.
- Explanations are short, specific, addressed to the author, in the language given by `lang` (`en` → English,
  `ro` → Romanian). Never mention that the example is synthetic.

## 1. claim_support: 12 per article

A sentence from a manuscript that cites this article, and 2–4 chunk ids (the passages the app retrieved). Mix
the chunk with the evidence and 1–3 other chunks, nearby or on a related point; the evidence chunk is not always
first. Write claims as a researcher would in their own manuscript: in English, paraphrased (not copied), ending
with a citation marker such as `[14]` or `[3,15]` (any numbers from 1 to 80, one of them is this article). Sometimes
add `context`: the manuscript sentence before the claim.

```json
{"task": "claim_support", "claim": "…[14].", "context": "", "passages": ["c31", "c12", "c32"],
 "answer": {"evidence_quote": "…", "same_topic": true, "verdict": "…", "numbers": "…", "number_issue": "", "explanation": "…"}}
```

Per article: 3 `supported`, 3 `partially_supported`, 2 `contradicted`, 1 `not_supported`, 1 `author_appraisal`,
2 `not_found`.

- **supported**: the passage states the same thing (paraphrase is fine), numbers included. `explanation` "".
- **partially_supported**: the claim goes further than the passage. It may say causes instead of associated with,
  all patients instead of a subgroup, humans instead of animals, or "proved" instead of "suggested". Or it
  supports only part of a two-part claim. Quote the evidence.
- **contradicted**: the passage gives a different value for the same quantity, or the opposite direction. Change
  a number or the direction in your claim. For a number: `numbers` = `mismatch` and `number_issue` quotes both
  values, e.g. "claim 42%, source 24%". Prefer results and tables over the abstract.
- **not_supported**: the passages discuss the topic but do not back this specific statement. Quote the closest
  sentence or leave the quote "".
- **author_appraisal**: the claim evaluates the study (its limitations, what it did not test, how it compares)
  rather than reporting a finding. Quote what is relevant or "".
- **not_found**: a plausible claim on the article's subject, about something none of the listed chunks addresses.
  Choose chunks that do not mention it. `evidence_quote` "", `same_topic` true.
- `numbers`: `not_applicable` if the claim has no numbers (the citation marker does not count). Otherwise
  `consistent`, unless a passage gives a different value for the same quantity (`mismatch`). A number the passages
  do not mention is `consistent`.
- `same_topic`: true for all of these (the cited article is on the subject). The pipeline adds wrong-topic cases
  itself.
- `explanation`: "" when supported; otherwise one sentence, e.g. "The source reports an association in patients
  over 80, not a causal effect in all patients."

## 2. editorial: 6 per article (3 `en`, 3 `ro`)

A body paragraph of 60–180 words and the language problems in it.

- `en`: take a real paragraph from the article (you may shorten it at sentence boundaries). In 2 of the 3, inject 1–3
  realistic errors: a misspelling (e.g. "recieved", "significent"), subject–verb agreement, a wrong word
  ("effect"/"affect"), a wrong preposition, a missing or doubled word, a comma splice, inconsistent abbreviation,
  wordiness, or an informal phrase. Leave the 3rd as published, with `issues` [] if it is fine. Report a real
  problem in the original wording too if you see one.
- `ro`: translate a paragraph into fluent, correct scientific Romanian. In 2 of the 3, inject 1–3 errors Romanian
  authors make: missing diacritics ("pacientii", "fara"), "decât" vs "doar", agreement ("pacienții care a fost"), wrong hyphen ("într-o" / "intr-o"), "datorită" for a negative
  cause, double negation, a pleonasm ("a reveni înapoi"), wrong verb form ("să fie" / "să fi"), anglicisms ("a
  performa un studiu"), wrong plural or articulation ("riscurile" / "riscurilor"), and comma between subject and
  predicate. The 3rd is correct, with `issues` []. Cedilla (ş, ţ) instead of comma below (ș, ț) is not an error.
- Each issue has a `span` (the shortest exact substring of the paragraph that contains the problem, unique, a few
  words), a `replacement` (the corrected text for that span; "" only if you can only describe it), a `category`,
  and an `explanation` of at most 12 words in the paragraph's language ("" for an obvious spelling fix). Most
  important first, at most 6. Do not report technical terms, numbers, citations or matters of taste.

```json
{"task": "editorial", "lang": "ro", "paragraph": "…", "answer": {"issues": [{"span": "…", "replacement": "…", "category": "spelling", "explanation": ""}]}}
```

## 3. paraphrase: 5 per article

A manuscript passage that you write, compared with 1–2 chunks of the article (`source`, chunk ids, consecutive).

- 1 `close_paraphrase`, `lang` `en`: rewrite the chunk's sentences in the same order and structure, swapping
  words and synonyms (patchwriting).
- 1 `translation`, `lang` `ro`: translate one or two sentences of the chunk into Romanian, faithfully.
- 2 `independent`, one `en` and one `ro`: the same fact or finding, written independently. Restructure it, combine
  it with other context, change the emphasis. It is not a sentence-by-sentence rewrite.
- 1 `common_knowledge`, `lang` `en`: a textbook statement of the field that the chunk also makes (e.g. "Aortic
  stenosis is the most common valvular disease in the elderly in Western countries"), written in standard words.
  Pick a chunk that actually contains such a statement; otherwise write a 3rd `independent` instead.
- `explanation`: at most two sentences in the passage's language.

```json
{"task": "paraphrase", "lang": "en", "paper": "…", "source": ["c18"], "answer": {"verdict": "close_paraphrase", "explanation": "…"}}
```

## 4. uncited_claims: 3 per article (2 `en`, 1 `ro`)

A manuscript paragraph you write from the article's content (80–160 words, in the `lang` language), with citation
markers like `[7]` on most sentences, and the sentences that state a specific finding from the literature but carry
no citation.

- 1 paragraph with **no** such sentence (everything cited, or only the authors' own aims and opinions, or general
  knowledge): `claims` [].
- 2 paragraphs with 1–2 such sentences: a statistic, a prevalence, a study result or a mechanism presented as
  established, without a marker, and not cited in the next sentence either.
- Do not list the authors' aims, opinions, conclusions, or general knowledge any reader in the field accepts.
- `sentence` is copied exactly from your paragraph; `reason` is at most 160 characters in the paragraph's language.
- `section`: a plausible heading ("Introduction", "Discussion", "Introducere", "Discuții").

```json
{"task": "uncited_claims", "lang": "en", "section": "Introduction", "paragraph": "…", "answer": {"claims": [{"sentence": "…", "reason": "…"}]}}
```

## Before you finish

Re-read every line. Check that each quote is in the chunk you listed, that the verdict follows from the
passages you listed and not from the rest of the article, and that each JSON line parses. Then report how many
examples of each task you wrote.
