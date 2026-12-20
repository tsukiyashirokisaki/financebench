# Design rationale: FinanceBench QA system

This document backs up [WRITEUP.md](WRITEUP.md). For each design choice it gives the reason and the evidence, and says where the evidence is thin. Each choice is labelled by its evidence:

- **Measured:** an ablation or experiment was run on the 150 questions.
- **Reasoned:** follows from the structure of the documents or the task, but was not ablated.
- **Default:** a standard setting or off-the-shelf component, not tuned.

| # | Choice | Evidence |
|---|---|---|
| 1 | Row-preserving PDF parsing | Reasoned |
| 2 | Score small windows, give the model whole pages | Reasoned |
| 3 | Hybrid BM25 + dense retrieval, fused with RRF | Default |
| 4 | Cross-encoder rerank of the top 40 | Default |
| 5 | Statement locator | **Measured** (recall@1 32.7% → 59.3%) |
| 6 | Top 10 pages in the prompt | Measured for retrieval only |
| 7 | Small local model with thinking and a JSON schema | **Measured** (thinking: 1/6 → 4/6) |
| 8 | Python evaluates the formula | Measured: no accuracy change, so justified by auditability |
| 9 | Checking provenance after generation | **Measured** (376/377 exact, 1 near-match) |
| 10 | One follow-up search round | Not measured |

---

## 1. Row-preserving PDF parsing (`parse.py`)

**Choice.** PyMuPDF extracts words with coordinates. Words whose vertical midpoints are within 3 points of each other form one visual row, ordered left to right. Wide gaps become double spaces.

**Why.** Default extraction puts each table cell on its own line, which separates a label from its values. FinanceBench is mostly table lookup, so `Net income  5,363  4,869  5,058` on a single line is the most useful thing the parser can produce.

**Evidence.** Reasoned. Before and after views of a page show the difference, but accuracy with and without row grouping was not compared.

**Alternatives and limits.** A layout model, or PyMuPDF `find_tables`, could split tables into cells. That is slower and more complex, and row text was enough for these filings. Cell-level parsing is the natural next step (see §3 of the write-up).

## 2. Score small windows, give the model whole pages

**Choice.** Each page is split into 18-line windows, a new one starting every 12 lines, and the windows are scored. Hits are grouped by page, and the model receives the **full text** of each selected page.

**Why.** Small windows give retrieval a focused signal. Whole pages keep the table header (fiscal years, units such as "in millions") attached to the rows the model reads. FinanceBench's gold evidence is labelled by page, so the page is also the natural unit for citations.

**Evidence.** Reasoned. The window size of 18 and the step of 12 were not tuned; they are a guess at the size of a typical table block.

## 3. Hybrid retrieval: BM25 + dense embeddings, fused with reciprocal-rank fusion

**Choice.** Each window gets two scores:
- BM25 (k1 = 1.5, b = 0.75);
- `all-MiniLM-L6-v2` embeddings.

The two rankings are fused with RRF (k = 60). A small dictionary adds filing terminology to the BM25 query (*capex* → "purchases of property, plant and equipment").

**Why.**
- Financial questions contain exact tokens, such as line-item names, years and "FY2019", which lexical matching handles well.
- They also contain paraphrases that only dense retrieval catches.
- RRF combines the two rankings without calibrating their scores against each other.

**Evidence.** Default. k = 60 and the BM25 parameters are the standard published values. The hybrid was not ablated against either retriever alone. The query rewrites were written by hand while looking at this question set, so they may not generalise.

## 4. Cross-encoder rerank of the top 40

**Choice.** `cross-encoder/ms-marco-MiniLM-L-6-v2` rescores the 40 best fused windows. Its scores pass through a sigmoid, and the fused first-stage score is added as a small tie-break (×2.0).

**Why.** A cross-encoder reads the question and the passage together, so it ranks more precisely than separate encoders. It is too slow to run on every window, so it only sees a short pool.

**Evidence.** Default. A small model that runs locally; results with and without it, and with other pool sizes, were not compared.

## 5. Statement locator (`retrieve.py`)

**Choice.** The locator identifies the primary financial statements: income statement, balance sheet and cash flow statement. A page qualifies only if it has:
- the statement title on a line of its own, matched with spaces removed because PDFs split words ("Balance Shee t");
- at least one signature line item;
- many numbers, used as a tie-break.

When a question names a statement or implies one, these pages are boosted, and they are added even if the retrievers missed them. ROA, for example, implies the income statement and the balance sheet.

**Why.** Semantic retrieval ranks *discussion* of a figure (MD&A, notes, "Selected Financial Data") above the statement itself. For questions that say "based on the cash flow statement", the statement page is the answer, and it should not depend on similarity scores.

**Evidence.** Measured, and the largest single gain in the system:

| Configuration | @1 | @3 | @6 |
|---|---|---|---|
| Hybrid + rerank, simple header-match boost | 32.7% | 58.0% | 73.3% |
| + statement locator | **59.3%** | **71.3%** | **82.7%** |

**Limits.** Unusual statement titles are missed, for example Microsoft's cash flow statement and PayPal's income statement.

## 6. Top 10 pages in the prompt

**Choice.** The model sees the 10 highest-ranked pages, tagged with page ids and in document order. The context window is 32k tokens, and the run fails loudly if the prompt would be truncated (`llm.py`).

**Why.** Recall is 87.3% at 10 pages, against 82.7% at 6 and 90.7% at 15. Ten pages fit comfortably in a 32k context on a laptop. Document order keeps multi-page statements readable.

**Evidence.** Measured for retrieval recall. The effect on answer accuracy of 6 against 10 against 15 pages was not tested.

## 7. Small local model with thinking and a JSON schema (`answer.py`, `llm.py`)

**Choice.** Gemma 4 e4b (7.5B parameters, 4-bit) runs through Ollama with temperature 0 and thinking on. Its output is constrained to a JSON schema whose **first** field is a reasoning note. Claude is available as an alternative backend.

**Why.**
- **Local model:** free, private and reproducible. A small model also shows that the accuracy comes from the pipeline rather than the model.
- **Thinking:** multi-step financial calculations need planning.
- **Schema:** the output always parses. Because the reasoning field comes first, the model plans before it commits to numbers.
- **Temperature 0:** repeatable runs.

**Evidence.** Measured for thinking. On the 6-question pilot (`outputs/pilot_*.jsonl`), accuracy went from 1/6 without thinking to 4/6 with it. The choice of model was not ablated: the Claude backend exists but was not used in any experiment.

## 8. Python evaluates the formula

**Choice.** The model returns named inputs, each with a page and a source row, plus a formula over those names. A restricted AST evaluator that allows only arithmetic computes the result and inserts it into the answer.

**Why.** Each number in the answer comes from a cited row, so the answer can be audited. The model also never does arithmetic: in the no-thinking pilot it made slips such as summing several years and then dividing by 3 again.

**Evidence.** Measured, with no accuracy gain. The pilot scored 4/6 with thinking alone and 4/6 with thinking plus the formula. The case for this choice is auditability and the removal of arithmetic errors, not a higher score.

## 9. Checking provenance after generation

**Choice.** Every quote is checked against the text of the page it cites:
- A quote that matches after normalising spacing and punctuation scores 1.0.
- Otherwise it scores the share of its tokens found on the page.
- A quote that scores below 0.9 is moved to the page where it fits best, if that page scores higher.
- Anything still below 0.9 is flagged as unverified.

**Why.** Models cite the wrong page and paraphrase. Checking makes provenance a property of the system, not a claim by the model.

**Evidence.** Measured. 376 of 377 quotes match their cited page exactly (after normalisation). One is a near-match above the 0.9 threshold.

## 10. One follow-up search round

**Choice.** If the model reports `insufficient_context`, its follow-up query retrieves up to 6 pages it has not seen yet, and the model answers once more with the original and new pages. There are at most 2 rounds.

**Why.** It recovers from retrieval misses while keeping the cost to two model calls per question.

**Evidence.** Not measured. How often the second round changed an answer was not counted.

---

## Evaluation choices

- **Single store per filing.** This matches the FinanceBench paper's single-vector-store setting, in which GPT-4-Turbo got 50% correct. That allows a like-for-like comparison of the setting, though not of the grading (see below).
- **LLM judge, then a Claude audit.** Gemma grades each answer against the gold answer. Claude (Opus, in an interactive Claude Code session) then reviewed all 150 grades: it read a shortened view of each and read 7 doubtful ones in full. The two agree on 139 of 150 (93%):

  | | Claude: correct | Claude: incorrect |
  |---|---|---|
  | **Gemma: correct** | 100 | 4 |
  | **Gemma: incorrect** | 7 | 33 |

  All 6 refusals were labelled the same by both. The 7 harsh grades were rounding differences. The 4 lenient grades are the more serious failure: each was the right conclusion resting on the wrong figure. The audit started from the judge's labels instead of grading blind, so the agreement rate may be slightly optimistic. Both graders are LLMs and no human checked either, so this is agreement between two models, not accuracy against a human. The paper graded by hand, so its numbers rest on a different grading standard.

  A tolerance-based numeric check for number questions would remove most of these disagreements.
- **No held-out split.** All 150 questions were used for both development and evaluation. Rules aimed at specific errors, such as query rewrites, therefore carry a risk of overfitting, and the reported scores should be read with that in mind.

## Ablations still to run

1. BM25 alone vs dense alone vs hybrid, and with vs without the rerank.
2. Window size and step (for example 12/8, 18/12, 30/20).
3. Pages in the prompt: 6 vs 10 vs 15, measured on answer accuracy.
4. Gemma vs Claude with retrieval and provenance held fixed, to test whether the remaining errors are reasoning errors.
5. How often the follow-up round is triggered, and how often it changes the result.
