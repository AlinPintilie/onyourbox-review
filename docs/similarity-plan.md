# Similarity checks beyond the reference list

## Decisions

1. **Verify continuous wording locally.** Keep the existing word fingerprints, SQLite index, human-readable offsets and coverage score. Query each language group with its own stemmer. One shared fingerprint is enough to start verification because an eight-word match can have only one stored fingerprint. A fingerprint alone never counts towards coverage.
2. **Preserve the paragraph evidence.** Look for continuous normalized wording over a single break between body paragraphs in the same section. Require at least four words on each side and at least eight overall. Alignments stay local to each paragraph for highlights and annotations. Treat a cited quotation across the break as one quotation. Compare each word once per score, even if several articles match.
3. **Choose the comparison set.** Add individual articles or all eligible articles from the local library. Deduplicate identical files. Exclude the paper by file hash or recognized primary DOI. The earlier-works folder takes priority over a duplicate in the regular sources. The report lists comparison sources and distinguishes unavailable scores from zero matches.
4. **Keep semantic evidence separate.** Compare sentences in batches. Refine the top two qualifying windows for same-language passages. For translations, consider up to six high-ranking windows and up to five opening windows of the best source. This helps recover abstract sentences when a results section ranks first. Keep the final 0.80 candidate threshold and the additional model review. Merge overlaps before suppressing duplicate AI checks. Semantic findings do not add words to either deterministic score.
5. **Make external discovery explicit.** An optional level 2 Europe PMC lookup uses user-entered keywords, DOI or doi.org link. It considers the first ten hits and tries up to three distinct open-access PMC articles, skipping recognized retractions and hits marked as lacking a PDF. Only accept the versioned article PDF from the [PMC open data bucket](https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/). A failed discovery search leaves the local comparison available. Terms are omitted from the report and its network log, including cached responses. Local app run options retain them. No manuscript extraction feeds this query.

## Local regression evaluation

The synthetic fixtures use English and Romanian examples created for these checks. Each positive case requires the expected source and every expected paragraph. Negative cases require no unexpected result. Semantic positives also require the expected category. These are small development fixtures, not a population accuracy estimate.

| Cases | Baseline 9c32147 | Updated |
| --- | ---: | ---: |
| Direct copying | 3/4 | 4/4 |
| One inserted word | 3/4 | 4/4 |
| Five words on each side of a paragraph break | 0/4 | 4/4 |
| Eight-word passages | 2/4 | 4/4 |
| Independent wording, cited quotations and translations excluded from word coverage | 12/12 | 12/12 |
| Local AI, paraphrase | 4/4 | 4/4 |
| Local AI, translation | 3/4 | 4/4 |
| Local AI, independent wording | 4/4 | 4/4 |

The same deterministic cases were repeated with 1,000 additional short unrelated source files. The script prints elapsed time and peak Python process memory. Model servers run separately. The automated tests also cover 136 valid break positions, one-fingerprint sources in isolation, split quotations, prior-work precedence, Word annotations, PDF data, browser controls, exports and simulated Europe PMC responses.

From the repository root, with the engine installed in editable mode, run the following commands.

```sh
engine/.venv/bin/python eval/similarity.py
engine/.venv/bin/python eval/similarity.py --decoys 1000
engine/.venv/bin/python eval/similarity.py --ai
cd engine
REVIEW_BROWSER="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" .venv/bin/python -m pytest -q
```

The AI run requires local BGE-M3, Qwen 3.5 4B and llama-server. Browser tests require Playwright and a Chromium executable. Tests use temporary libraries.

## Public article checks

The live run used three Europe PMC topic queries about marine heatwaves, urban heat islands and the gut microbiota. Each probe combined passages from three known results. All nine expected articles were retrieved with matching passages. The test articles were chosen from those searches, so this measures recovery under known queries. Search rankings may change. Two further checks used a DOI link and a DOI expression. The latter verified that the engine retrieved the main PDF for PMC12767184 even though the archive also contained a supplement.

The offline run compared each of nine PDFs with the other eight. One ten-word match remained between different articles. For the positive controls, the script converted the corresponding JATS XML to DOCX without the paper DOI and authors, so the self-match filter would allow comparison with the source PDF. The engine matched 48,908 of 51,648 body words across the controls (94.7%). Per-document coverage ranged from 86.9% to 100%. The original six controls improved from 24,563 to 31,886 of 32,639 words after fixing the abbreviation filter. The PDF paper DOI and reference count agreed with JATS for all nine articles (624 entries in total). Individual reference fields were not scored.

The optional translation check uses local Romanian sentences keyed by PMC ID and independent control labels. The models attributed eight of nine translations to the correct sources and left all four controls unflagged. The missed sentence came from PMC9245663. The sample is too small to estimate general performance or justify lowering the threshold.

Run the following commands at the repository root. The first uses public queries and article identifiers. The second reuses the downloaded files offline. The third needs a local JSON object mapping identifiers and control labels to individual Romanian sentences. The publication files, translation examples and reports stay in the ignored directories `eval/data/` and `eval/runs/`.

```sh
engine/.venv/bin/python eval/academic_similarity.py --live
engine/.venv/bin/python eval/academic_similarity.py
engine/.venv/bin/python eval/academic_similarity.py --translations eval/data/live/translations-ro.json
```

## Multidisciplinary screening and documented cases

The extended local run used 60 Romanian-language PDFs from six [Studia Universitatis Moldaviae series](https://ojs.studiamsu.md/index.php) and 60 English-language PDFs from six Europe PMC searches. Topics included education, law, history, economics, natural sciences, machine learning, solar energy, public health, wheat, microplastics and psychology. The selection used the full text to check language. Five duplicate files and two short conference records were replaced before the final run.

Each of the 120 papers was compared with the other 119 in both directions, for 7,140 distinct pairs. Shared wording was reviewed in context. The longest overlaps involved laboratory procedures in two wheat papers with eleven shared author names. In Romanian, two education papers sharing an author reused wording on how publications were selected. These observations alone cannot establish misconduct.

Four separate controls used sources identified in published notices. The source appeared first by covered words in each comparison against the same 124 PDFs. The four target documents and the notices were never included in the comparison library. These are selected examples with known sources available locally, so the results do not estimate retrieval rates on the open web.

| Published evidence | Matching words | Analyzed words | Coverage |
| --- | ---: | ---: | ---: |
| [ANACEC decision 8, annex p. 14](https://anacec.md/files/8.Invalidare-Dr-Mazare-25.06.2023.semnat.semnat.pdf#page=14), Romanian abstract | 53 | 4,477 | 1.18% |
| [Bioinformation retraction](https://pmc.ncbi.nlm.nih.gov/articles/PMC3912550/) | 576 | 1,482 | 38.87% |
| [Indian Journal of Psychiatry retraction](https://pmc.ncbi.nlm.nih.gov/articles/PMC6366288/) | 2,722 | 5,688 | 47.86% |
| [Saudi Journal of Biological Sciences retraction](https://pmc.ncbi.nlm.nih.gov/articles/PMC6601360/) | 2,628 | 4,912 | 53.50% |

For the Romanian abstract the engine compared the two published PDFs directly. It found two near-matches in a multilingual paper. Both appear on PDF page 2. The tested article prints page 53 where the annex says 52. The source prints page 109. For the other controls, the targets were converted from public JATS XML to DOCX using `eval/jats_to_docx.py`. The PDFs of the three original sources were used directly. The percentage is the share of analyzed words covered by aligned spans, including local variations.

To repeat the offline screening on this machine, use the local files and manifests in `eval/data/extended/`. The final outputs include the paper manifest, one line per paper with all scored source spans, the control rankings and the individual control reports. Downloaded publications stay outside version control.

```sh
engine/.venv/bin/python eval/academic_screen.py --out eval/runs/extended/final
```

## Limits

The report covers the supplied and successfully recovered sources. It cannot establish misconduct, cover the whole web or search private academic collections. Exclude unpublished drafts manually when they have different file hashes and lack a recognizable DOI. A scanned PDF needs readable text. The automated test suite simulates external services. The separate live check depends on the availability of Europe PMC and the public article archive.

Boundary matching keeps one continuous alignment per source and break. Edits at the break, smaller fragments, very frequent seeds beyond the first 50 positions and complex multi-paragraph quotes can be missed. AI recall depends on the embedding model and the finite candidate budget. Large collections still require memory for their text and embeddings. Independent validation on a larger labeled corpus is needed before setting institutional thresholds.
