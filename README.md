# Financial Document QA on FinanceBench

A question-answering system for financial filings (10-Ks, 10-Qs, earnings releases), built on the [FinanceBench](https://github.com/patronus-ai/financebench) benchmark. Each answer comes with a page-level citation and a supporting quote from the filing, and every quote is checked against the page text.

**Results on all 150 open-source questions** (local Gemma 4 e4b, 7.5B parameters, on a laptop):

| | |
|---|---|
| Correct (LLM-graded, Claude-audited) | **107/150 (71.3%)** |
| Metrics / domain-relevant / novel questions | 46/50 · 30/50 · 31/50 |
| Gold evidence page in the top 10 retrieved pages | 87.3% |
| Quotes verified on the cited page | 377/377 |

In the same single-store setting, the FinanceBench paper reports 50% correct for GPT-4-Turbo.

<img src="docs/system_diagram.png" alt="System diagram" width="380">

## How it works

1. **Parsing:** PyMuPDF words are regrouped into visual rows, so each table label stays on one line with its numbers.
2. **Retrieval:** BM25 and MiniLM embeddings are fused with reciprocal-rank fusion and reranked by a cross-encoder. A **statement locator** finds the actual income statement, balance sheet and cash flow statement pages; it raised recall@1 from 33% to 59%.
3. **Generation:** the model reads the top 10 pages and returns the numbers it needs, each with its page and row, plus a formula. **Python computes the result**, so the model never does arithmetic.
4. **Provenance:** every quote is checked against the page it cites, moved to the right page if it was cited wrongly, and flagged if it can't be found.

## Documents

- [WRITEUP.md](WRITEUP.md): design, results, and what worked and what didn't
- [DESIGN_RATIONALE.md](DESIGN_RATIONALE.md): the reason and the evidence for each design choice
- [outputs/answers.md](outputs/answers.md): all 150 answers with citations, gold answers and grades

## Quick start

```bash
python -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt
ollama pull gemma4:e4b                                       # local model; or pass --backend claude
.venv/bin/python -m qa_system.eval_retrieval --k 15          # retrieval recall, no LLM needed
.venv/bin/python -m qa_system.run --think --judge            # answer all questions -> outputs/answers.jsonl
.venv/bin/python -m qa_system.report                         # -> outputs/answers.md
```

Code is in [`qa_system/`](qa_system/): `parse.py`, `retrieve.py`, `answer.py`, `llm.py`, `judge.py`, `run.py`, `report.py`.

---

## About the dataset: FinanceBench

*The rest of this README is the original from [patronus-ai/financebench](https://github.com/patronus-ai/financebench). The dataset, PDFs and paper results belong to its authors.*

### FinanceBench: A New Benchmark for Financial Question Answering

<p align="center">
    <img src="fig1.png" alt="drawing" style="width: 400px; display: block; margin: 0 auto; text-align:center;"/>
</p>

**Abstract:** 
FinanceBench is a first-of-its-kind test suite for evaluating the performance of LLMs on open book financial question answering (QA). This repository contains an open source sample of 150 annotated examples used in the evaluation and analysis of models assessed in the FinanceBench paper. FinanceBench comprises 10,231 questions about publicly traded companies, with corresponding answers and evidence strings. The questions in FinanceBench are ecologically valid and cover a diverse set of scenarios. They are intended to be clear-cut and straightforward to answer to serve as a minimum performance standard. We test 16 state of the art model configurations (including GPT-4-Turbo, Llama2 and Claude2, with vector stores and long context prompts) on a sample of 150 cases from FinanceBench, and manually review their answers (n=2,400). The cases are available open-source. We show that existing LLMs have clear limitations for financial QA. Notably, GPT-4-Turbo used with a retrieval system incorrectly answered or refused to answer 81\% of questions. While augmentation techniques such as using longer context window to feed in relevant evidence improve performance, they are unrealistic for enterprise settings due to increased latency and cannot support larger financial documents. We find that all models examined exhibit weaknesses, such as hallucinations, that limit their suitability for use by enterprises.

[![arXiv](https://img.shields.io/badge/arXiv-2311.11944-<COLOR>.svg)](https://arxiv.org/abs/2311.11944)

**Contact:**
To evaluate your models on the full `FinanceBench` dataset, or if you have questions about this work, you can email us at contact@patronus.ai

---

**Dataset Overview:**
The provided open-source dataset (n=150) consists of two JSONL files (located in `/data/`):


**`financebench_open_source.jsonl`**:
```text
    - financebench_id (int):            Unique identifier of the question
    - question (str):                   Question of interest
    - answer (str):                     Human-annotated gold answer
    - dataset_subset_label (str):       Label to identify in which data subset the question is present ("OPEN_SOURCE" or "CLOSED_SOURCE")
    - evidence (list[dict])             List of EvidenceDict's. 
    - justification (str)               Human-Annotated justification of the gold answer
    - question_type (str)               Type of Question: 'metrics-generated', 'domain-relevant', 'novel-generated' 
    - question_reasoning (str)          Reasoning Type needed to solve the question
    - domain_question_num (str)         ID of domain-relevant questions (`dg01` to `dg25`), "None" for 'metrics-generated' and 'novel-generated' questions
    - company (str)                     Company of Interest
    - doc_name (str)                    Unique Document Identifier. Format: {COMPANY}_{PERIOD}_{TYPE}. Some exceptions have the format {COMPANY}_{PERIOD}_{TYPE}_dated-{DATE}


    Each EvidenceDict contains four fields: 
        - "evidence_text" (str):            Extracted evidence text from annotators (sentence, paragraph or page) 
        - "evidence_doc_name" (str):        Unique Document Identifier of the relevant document containing the evidence
        - "evidence_page_num" (int):        Page number of the evidence text (ZERO-indexed)
        - "evidence_text_full_page" (str):  Full page extract containing the evidence text
 ```

**`financebench_document_information.jsonl`**:
```text
    - doc_name (str)            Unique Document Identifier. Format: {COMPANY}_{PERIOD}_{TYPE}
    - doc_type (str)            Type of the Document: {"10K", "10Q", "8K", "EARNINGS", "10K_ANNUAL"}
    - doc_period (int)          Period of the relevant financial document
    - doc_link (str)            URL of the relevant document
    - company (str)             Company 
    - comany_sector_gics (str)  Company Sector in terms of GICS standard
```

The above two files can be loaded and joined using:
```python
df_questions = pd.read_json("data/financebench_open_source.jsonl", lines=True)
df_meta = pd.read_json("data/financebench_document_information.jsonl", lines=True)
df_full = pd.merge(df_questions, df_meta, on="doc_name")
```

The relevant financial source documents (PDFS) are located in `/pdfs/`

In addition, we provide the human-annotated model completions of the evaluated model configurations in the paper of the open-source dataset in `/results/`

---

**Citation:** If you use our open-source dataset or refer to our result, please use the following citation:
```latex
@misc{islam2023financebench,
      title={FinanceBench: A New Benchmark for Financial Question Answering}, 
      author={Pranab Islam and Anand Kannappan and Douwe Kiela and Rebecca Qian and Nino Scherrer and Bertie Vidgen},
      year={2023},
      eprint={2311.11944},
      archivePrefix={arXiv},
      primaryClass={cs.CL}
}
```
