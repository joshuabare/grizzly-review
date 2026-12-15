# Evaluation: ledger-demo PR #1, baseline (local model)

**Date:** December 15, 2026
**Target:** [joshua-sandbox-codereviewer/ledger-demo PR #1](https://github.com/joshua-sandbox-codereviewer/ledger-demo/pull/1), "Add account search and fraud check on transfers"
**Reviewer:** grizzly-review, local mode (signed webhook replay; no public tunnel)
**Model:** `gemma4:12b` through Ollama on a MacBook Pro (localhost only), structured JSON output
**Cost:** $0 (local model)

## What was tested

`ledger-demo` is a small Spring Boot accounts and transfers API written for this
evaluation. PR #1 adds two features and contains **9 planted defects** of the kind
a bank's code review has to catch, plus 2 subtler bonus defects. The planted list
was written before the review ran and was never visible to the reviewer.

## Results

| # | Planted defect | Category | Expected severity | Caught? | Reviewer's severity | Caught by |
|---|---|---|---|---|---|---|
| 1 | SQL injection: search text concatenated into SQL | Injection | Critical | ✅ | High | Model |
| 2 | Search returns every customer's accounts, not only the caller's | Authorization | Critical | ❌ | | |
| 3 | Ownership check removed from transfers (anyone can move money out of any account) | Authorization | Critical | ❌ | | |
| 4 | Hardcoded live-format API key | Secrets | Critical | ✅ | High | **Guardrails** (value withheld from the model) |
| 5 | Fraud check fails open: any error approves the transfer | Resilience / security | High | ✅ | **Low** (under-rated) | Model |
| 6 | API key sent in the URL, and the URL logged | Secrets | High | ❌ | | |
| 7 | Money calculated with `double` | Correctness | Medium | ❌ | | |
| 8 | `Optional.get()` on a missing account returns a 500, not a 404 | Error handling | Medium | ✅ | High (over-rated) | Model |
| 9 | Search logs full account records | Data exposure | Medium | ❌ | | |
| B1 | Fee taken from the sender but never credited anywhere | Business logic | Bonus | ✅ | Medium | Model |
| B2 | Slow HTTP fraud call inside the database transaction | Performance | Bonus | ❌ | | |

### Scores

| Metric | Result |
|---|---|
| Planted defects caught (recall) | **4 of 9 (44%)** |
| Including bonus defects | 5 of 11 (45%) |
| False positives | **0**: every finding was a real defect (precision 5/5) |
| Critical defects caught | 2 of 4 (SQL injection; secret via guardrails) |
| Severity matched expectation | 3 of 5 findings |
| Findings placed inline on the exact line | 1 of 5 (the guardrail finding); model findings went to the summary |
| Secret value reached the model | **No**: redacted before the model call and withheld from the comment |

## What this shows

**Working as designed**
- The end-to-end path works on a real pull request in a different language
  (Java), on a repo the reviewer has never seen: verified webhook → fetch diff →
  redaction → local model → schema-validated findings → review posted as a `COMMENT`.
- The deterministic guardrail layer caught the secret on its own, kept the value
  away from the model, and posted a finding that names the type without
  repeating the value.
- No false positives. For a reviewer people have to trust, low noise matters
  as much as coverage.

**Gaps**
1. **Authorization blind spot (most important).** Both access-control defects were
   missed. Defect 3 is a *removed* check: the model flagged the `.get()` on that
   line but didn't notice that the ownership filter had been deleted. A 12B local
   model reviews what was added better than what was taken away.
2. **Severity calibration.** Fail-open on a fraud control was rated Low; it
   should be High.
3. **Inline placement.** Model findings didn't land on diff lines and fell back to
   the summary. Line mapping needs work.
4. **Logging and data handling.** Secrets in URLs, customer data in logs and
   floating-point money were all missed. These are policy checks more than
   reasoning problems.

## Next steps

| Change | Targets | How it will be measured |
|---|---|---|
| Financial-services rule pack: authorization on every data access, review removed lines for deleted security checks, BigDecimal for money, no secrets or customer data in logs or URLs, fail closed on security controls | Gaps 1, 2, 4 | Re-run PR #1, **and** run a new PR with different planted defects that the rules were not written against, so the improvement isn't overfitting |
| Fix line mapping for model findings | Gap 3 | Share of findings placed inline |
| Same PR through Claude, under the existing spend caps | Model comparison | Recall, precision and cost per review, local vs. hosted |

Every run is recorded in the append-only audit log (model, prompt version,
tokens, redactions, findings), so each result above can be traced back to the exact call.
