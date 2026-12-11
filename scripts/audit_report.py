"""Print a readable summary of the audit log.

Usage:
    python scripts/audit_report.py            # last 10 review jobs
    python scripts/audit_report.py 25         # last 25
"""

import sys

from grizzly_review.audit import store  # reads GR_AUDIT_DB_PATH from .env

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 10
audit = store.audit

print("== Intake decisions ==")
for r in audit.query("SELECT decision, COUNT(*) AS n FROM intake_events GROUP BY decision"):
    print(f"  {r['decision']:<10} {r['n']}")

print("\n== Spend ==")
for r in audit.query(
    "SELECT provider, model, COUNT(*) AS calls, SUM(input_tokens) AS tin, "
    "SUM(output_tokens) AS tout, ROUND(SUM(cost_usd), 4) AS cost, "
    "CAST(AVG(latency_ms) AS INTEGER) AS ms FROM llm_calls GROUP BY provider, model"
):
    print(f"  {r['provider']}/{r['model']}: {r['calls']} calls, {r['tin']} in / {r['tout']} out "
          f"tokens, ${r['cost']}, avg {r['ms']} ms")

print(f"\n== Last {limit} review jobs ==")
jobs = audit.query("SELECT * FROM review_jobs ORDER BY id DESC LIMIT ?", (limit,))
for j in jobs:
    status = audit.query(
        "SELECT status, detail FROM job_events WHERE job_id = ? ORDER BY id DESC LIMIT 1", (j["id"],)
    )[0]
    redacted = audit.query(
        "SELECT kind, COUNT(*) AS n FROM redactions WHERE job_id = ? GROUP BY kind", (j["id"],)
    )
    findings = audit.query(
        "SELECT source, severity, title, posted FROM findings WHERE job_id = ?", (j["id"],)
    )
    print(f"\n#{j['id']}  {j['at']}  {j['repo']}#{j['pr_number']} @ {j['head_sha'][:7]}  "
          f"by {j['author']}  -> {status['status']} {status['detail']}")
    if redacted:
        print("   redacted: " + ", ".join(f"{r['kind']} x{r['n']}" for r in redacted))
    for f in findings:
        shown = "posted" if f["posted"] else "filtered"
        print(f"   [{(f['severity'] or '?').upper()}] {f['title']}  ({f['source']}, {shown})")
