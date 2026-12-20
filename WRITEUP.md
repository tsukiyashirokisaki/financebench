# Financial Document QA on FinanceBench

**Code:** https://github.com/tsukiyashirokisaki/financebnech

## 1. System design

<img src="docs/system_diagram.png" alt="System diagram: parsing, hybrid retrieval with statement locator, generation with Python-evaluated formulas, and quote verification" width="420">

Each question is answered from its own filing, the "single store" setting in the FinanceBench paper. The model is **Gemma 4 e4b** (7.5B parameters, 4-bit), run locally through Ollama. 

1. **Parsing** (`parse.py`). PyMuPDF extracts words, and words are grouped into visual rows by their vertical position. Each table row stays on one line with its numbers, for example `Purchases of property, plant and equipment (PP&E) (1,577) (1,373) (1,420)`. Default extraction would put every cell on its own line.
2. **Retrieval** (`retrieve.py`). Pages are split into overlapping 18-line windows. Each window is scored two ways, and the scores are combined with reciprocal-rank fusion:
   - BM25, after a small dictionary adds filing wording for analyst terms to the query (*capex* → "purchases of property, plant and equipment");
   - MiniLM embeddings of the original question.

   A cross-encoder reranks the top 40 windows, which are then grouped by page. A **statement locator** finds the actual income statement, balance sheet and cash flow statement pages and boosts them. A page counts only if it has the statement title on a line of its own, signature line items, and many numbers. Which statements to boost is decided by the question text. If the question names a statement ("cash flow statement", "P&L"), that one is boosted. If it names a metric instead, a hand-written table of keyword rules maps the metric to the statements its inputs come from. ROA, for example, maps to the income statement (net income) and the balance sheet (total assets). Metrics missing from the table get no boost.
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
| **Correct (LLM-graded, Claude-audited)** | **107/150 (71.3%)** |
| By type: metrics / domain-relevant / novel | 46/50 · 30/50 · 31/50 |
| Declined ("insufficient context") | 6 |
| Quotes verified on the cited page | 377/377 (376 exact, 1 near-match) |
| Answers citing a gold evidence page | 106/150 |

**Comparison with the paper.** In the same single-store setting, the FinanceBench paper reports **50% correct for GPT-4-Turbo**: 75 of 150 questions, with 39% not answered. With the whole filing in its context window, GPT-4-Turbo reached 79%.

**Grading.** Gemma first graded the answers against the gold answers and marked 104 correct. An interactive Claude session then reviewed all 150 grades. It read a shortened view of each, read the 7 doubtful ones in full, and changed 11 (`outputs/audit_overrides.json`):

- 4 lenient grades overturned: the conclusion was right but rested on the wrong figure.
- 7 harsh grades restored: rounding differences, such as 302.6 against 303.

**Examples** (page numbers are 0-indexed; add 1 for the PDF viewer):

| Question | Answer | Provenance |
|---|---|---|
| Nike FY2021 inventory turnover | 3.46 = 24,576 / ((6,854 + 7,367) / 2) | p58 "Cost of sales 24,576 21,162 21,643"; p60 "Inventories 6,854 7,367" |
| American Express change in effective tax rate, FY2021→FY2022 | −3.0 points (24.6% → 21.6%) | p48 "The effective tax rate was 21.6 percent and 24.6 percent for 2022 and 2021, respectively." |

## 3. What worked, what didn't, and next steps

**What worked**
- **Treating statements as structure.** The statement locator was the largest single gain, raising recall@1 from 33% to 59%. Semantic search alone ranks tables in MD&A and the notes above the statements themselves.
- **Row-preserving parsing and whole-page context.** The model sees each label with its year columns and the table headers, so it rarely picks the wrong column.
- **Thinking, for a small model.** On a 6-question pilot (`outputs/pilot_*.jsonl`), Gemma went from 1/6 to 4/6 with thinking on.
- **Computing in code and verifying quotes.** A 7.5B local model gets 46 of 50 metric questions right, and every number it uses is cited.

**What didn't work**

- **Most remaining errors are reasoning, not retrieval.** For 34 of the 43 misses, the gold page was in the model's context. The model used the wrong definition or the wrong row, reversed a comparison, or applied gross margin to a bank.
- **Narrative questions are hard to retrieve.** Examples: "Is Boeing cyclical?", "What drove the margin change?". Their evidence sits in risk factors or MD&A and is phrased unlike the question.
- **Self-grading is unreliable.** The Gemma judge was both too lenient and too harsh, so the headline number needed a second grader (Claude).

**With more time**

- **Give the model the benchmark's metric definitions.** Many misses use a textbook definition where the gold answer uses another. AMD's quick ratio came out as 1.77 (current assets less inventory) against a gold of 1.57 (cash, short-term investments and receivables), and Adobe's "free cash flow conversion" left out capex. A short glossary in the prompt would fix these. It should also list metrics that don't apply to card issuers, banks and insurers, such as gross margin and operating margin, so the model says so instead of trying to compute them (American Express).
- **Turn the one follow-up search into an agent loop.** Today the model gets one extra search, and only when it reports insufficient context; 12 of 150 questions used it. A loop over several steps could open the next page when a table continues, follow a note reference, or search again when the model is unsure.
- **Parse tables into cells.** The model now copies each number from the page text. If tables were parsed into a grid of line item × year, the model would name the row and column, and code would look up the value. That removes misread numbers and wrong-column errors.

## How to reproduce

```bash
python -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt
ollama pull gemma4:e4b                                     # local model (needs Ollama installed and running)
.venv/bin/python -m qa_system.eval_retrieval --k 15 --out outputs/retrieval_eval.jsonl
.venv/bin/python -m qa_system.run --think --judge          # writes outputs/answers.jsonl;
.venv/bin/python -m qa_system.report                       # writes outputs/answers.md, applying outputs/audit_overrides.json
```

## Appendix: answers

`outputs/answers.md` has one row per question with these columns:

- the answer and its calculation;
- every evidence quote in full, with its page and whether it was verified;
- the gold answer and gold page;
- the judge's grade and the audited grade.
