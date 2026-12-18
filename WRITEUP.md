# Financial Document QA on FinanceBench

**Code:** https://github.com/tsukiyashirokisaki/financebnech (`qa_system/`; mirror: https://github.gatech.edu/plin314/financebnech)
**Answers with provenance for all 150 questions:** `outputs/answers.md` (Appendix)
**Design rationale and evidence for each choice:** `DESIGN_RATIONALE.md`

## 1. System design

<img src="docs/system_diagram.png" alt="System diagram: parsing, hybrid retrieval with statement locator, generation with Python-evaluated formulas, and quote verification" width="420">

Each question is answered from its own filing, the "single store" setting in the FinanceBench paper. The model is **Gemma 4 e4b** (7.5B parameters, 4-bit), run locally through Ollama. Claude can be used instead with `--backend claude`.

1. **Parsing** (`parse.py`). PyMuPDF extracts words, and words are grouped into visual rows by their vertical position. Each table row stays on one line with its numbers, for example `Purchases of property, plant and equipment (PP&E) (1,577) (1,373) (1,420)`. Default extraction would put every cell on its own line.
2. **Retrieval** (`retrieve.py`). Pages are split into overlapping 18-line windows. Each window is scored two ways, and the scores are combined with reciprocal-rank fusion:
   - BM25;
   - MiniLM embeddings, after a small dictionary rewrites analyst terms into filing wording (*capex* → "purchases of property, plant and equipment").

   A cross-encoder reranks the top 40 windows, which are then grouped by page. A **statement locator** finds the actual income statement, balance sheet and cash flow statement pages and boosts them. A page counts only if it has the statement title on a line of its own, signature line items, and many numbers. Questions often name a statement or imply one; ROA, for example, needs the income statement and the balance sheet.
3. **Generation** (`answer.py`). The model reads the top 10 pages in full, each tagged with its page id. Thinking is on and the output follows a JSON schema with these fields:
   - the numbers it needs, each with the page and row it came from;
   - a formula over those numbers;
   - the answer text;
   - verbatim supporting quotes.

   **Python evaluates the formula**, so the model never does arithmetic. If the model says the context is insufficient, its follow-up search query adds pages and it answers once more.
4. **Provenance.** Every quote is checked against the page text. A quote on the wrong page is moved to the page where it appears, and a quote found nowhere is flagged as unverified. Citations therefore come from the system, not from the model.

## 2. Results (all 150 questions)

**Retrieval.** This is the share of questions with a gold evidence page in the top k retrieved pages.

| Configuration | @1 | @3 | @6 | @10 | @15 |
|---|---|---|---|---|---|
| Hybrid + rerank | 32.7% | 58.0% | 73.3% | — | — |
| + statement locator | **59.3%** | **71.3%** | **82.7%** | **87.3%** | **90.7%** |

**Answers.** The full run took about 1 minute per question on a laptop.

| | Result |
|---|---|
| **Correct (manually audited)** | **107/150 (71.3%)** |
| By type: metrics / domain-relevant / novel | 46/50 · 30/50 · 31/50 |
| Declined ("insufficient context") | 6 |
| Quotes verified on the cited page | 377/377 (376 exact, 1 near-match) |
| Answers citing a gold evidence page | 106/150 |

**Comparison with the paper.** In the same single-store setting, the FinanceBench paper reports **50% correct for GPT-4-Turbo**: 75 of 150 questions, with 39% not answered. With the whole filing in its context window, GPT-4-Turbo reached 79%.

**Grading.** Gemma first graded the answers against the gold answers and marked 104 correct. I then audited all 150 grades by hand and changed 11 (`outputs/audit_overrides.json`):
- 4 lenient grades overturned: the conclusion was right but rested on the wrong figure.
- 7 harsh grades restored: rounding differences, such as 302.6 against 303.

**Pilot on 6 mixed questions** (`outputs/pilot_*.jsonl`):

| Setting | Correct |
|---|---|
| No thinking, model does arithmetic | 1/6 |
| Thinking | 4/6 |
| Thinking + Python formula | 4/6, all quotes verified |

**Examples** (page numbers are 0-indexed; add 1 for the PDF viewer):

| Question | Answer | Provenance |
|---|---|---|
| Nike FY2021 inventory turnover | 3.46 = 24,576 / ((6,854 + 7,367) / 2) | p58 "Cost of sales 24,576 21,162 21,643"; p60 "Inventories 6,854 7,367" |
| American Express change in effective tax rate, FY2021→FY2022 | −3.0 points (24.6% → 21.6%) | p48 "The effective tax rate was 21.6 percent and 24.6 percent for 2022 and 2021, respectively." |

## 3. What worked, what didn't, and next steps

**What worked**
- **Treating statements as structure.** The statement locator was the largest single gain, raising recall@1 from 33% to 59%. Semantic search alone ranks tables in MD&A and the notes above the statements themselves.
- **Row-preserving parsing and whole-page context.** The model sees each label with its year columns and the table headers, so it rarely picks the wrong column.
- **Computing in code and verifying quotes.** A 7.5B local model gets 46 of 50 metric questions right, and every number it uses is cited.

**What didn't work**
- **Most remaining errors are reasoning, not retrieval.** For 34 of the 43 misses, the gold page was in the model's context. The model used the wrong definition or the wrong row, reversed a comparison, or applied gross margin to a bank.
- **Narrative questions are hard to retrieve.** Examples: "Is Boeing cyclical?", "What drove the margin change?". Their evidence sits in risk factors or MD&A and is phrased unlike the question.
- **Self-grading is unreliable.** The Gemma judge was both too lenient and too harsh, so the headline number needed a manual audit.
- **Some questions span two filings.** Retrieval is limited to the question's own document.

**With more time**
- Add a glossary of metric definitions to the prompt, noting which metrics don't apply to banks and insurers.
- Use a larger model for the reasoning step (`--backend claude`).
- Let the model search iteratively, for example by opening neighbouring pages.
- Parse tables into cells, so the model selects line items and code looks them up.
- Tag pages by 10-K Item so qualitative questions go to the right sections.

## How to reproduce

```bash
python -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt
ollama pull gemma4:e4b                                     # local model (needs Ollama installed and running)
.venv/bin/python -m qa_system.eval_retrieval --k 15 --out outputs/retrieval_eval.jsonl
.venv/bin/python -m qa_system.run --think --judge          # writes outputs/answers.jsonl; --backend claude needs ANTHROPIC_API_KEY
.venv/bin/python -m qa_system.report                       # writes outputs/answers.md, applying outputs/audit_overrides.json
```

`audit_overrides.json` holds the manual audit of the judge's grades. It is a hand-made input, not something the pipeline generates.

## Appendix: answers

`outputs/answers.md` has one row per question with these columns:
- the answer and its calculation;
- every evidence quote in full, with its page and whether it was verified;
- the gold answer and gold page;
- the judge's grade and the audited grade.
