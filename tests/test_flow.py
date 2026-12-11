import asyncio, json, time
import httpx, jwt, respx, pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

def payload(action="reopened", sha="abc1234def", draft=False, state="open", utype="User", assoc="OWNER"):
    return {"action": action, "number": 1,
        "pull_request": {"number": 1, "state": state, "draft": draft, "title": "Add lookup", "body": "desc",
            "user": {"login": "joshuabare", "type": utype}, "author_association": assoc, "head": {"sha": sha}},
        "repository": {"id": 42, "name": "test-repo", "owner": {"login": "joshua-sandbox-codereviewer"}},
        "installation": {"id": 99}}

def test_everything(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    (tmp_path/"k.pem").write_text(pem)
    from grizzly_review import settings as s
    new = s.Settings("sekret", "12345", tmp_path/"k.pem", "https://api.github.com", "x", "m")
    for mod in ["grizzly_review.settings","grizzly_review.intake.app","grizzly_review.github.auth","grizzly_review.github.client","grizzly_review.worker.reviewer"]:
        import importlib; m = importlib.import_module(mod); monkeypatch.setattr(m, "settings", new, raising=False)
    from grizzly_review.github.auth import create_app_jwt
    claims = jwt.decode(create_app_jwt("12345", pem), key.public_key(), algorithms=["RS256"])
    assert claims["iss"] == "12345" and claims["exp"] - claims["iat"] == 600

    from grizzly_review.worker import consumer, reviewer
    from grizzly_review.audit import store
    from grizzly_review.audit.store import AuditLog
    test_audit = AuditLog(":memory:")
    monkeypatch.setattr(store, "audit", test_audit)
    from grizzly_review.worker.llm import Completion

    async def fake_review(job, diff):
        assert "SELECT" in diff
        assert "sk_live_51Hx" not in diff and "[REDACTED:stripe_key]" in diff  # model never sees it
        return {"summary": "Adds lookup.", "findings": [
            {"file": "a.py", "severity": "high", "category": "security", "title": "SQL injection", "detail": "leaked sk_test_ABCDEFGHIJKLMNOP oops", "suggestion": "param", "confidence": 0.95},
            {"file": "a.py", "severity": "high", "category": "security", "title": "Hardcoded API Key", "detail": "key [REDACTED:stripe_key] in code", "suggestion": "", "confidence": 1.0},
            {"file": "a.py", "severity": "low", "category": "other", "title": "nit", "detail": "d", "suggestion": "", "confidence": 0.2}]}, \
            Completion("{}", 300, 120, "ollama", "gemma4:12b", 0.0, 1500)
    monkeypatch.setattr(consumer, "review_diff", fake_review)
    from grizzly_review.intake.security import compute_signature
    from grizzly_review.intake import app as appmod
    posted = {}
    with respx.mock(assert_all_called=False) as rx:
        rx.post("https://api.github.com/app/installations/99/access_tokens").respond(201, json={"token": "ghs_x", "expires_at": "2099-01-01T00:00:00Z"})
        rx.get("https://api.github.com/repos/joshua-sandbox-codereviewer/test-repo/pulls/1/files").respond(200, json=[
            {"filename": "a.py", "status": "modified", "additions": 1, "deletions": 0, "patch": "@@ -0,0 +1,2 @@\n+q = \"SELECT * FROM t WHERE e='\" + e\n+API_KEY = \"sk_live_51HxFAKEFAKEFAKEFAKE\""},
            {"filename": "img.png", "status": "added", "additions": 0, "deletions": 0}])
        def capture(req):
            posted.update(json.loads(req.content)); posted["auth"] = req.headers["authorization"]; return httpx.Response(200, json={})
        rx.post("https://api.github.com/repos/joshua-sandbox-codereviewer/test-repo/pulls/1/reviews").mock(side_effect=capture)
        with TestClient(appmod.app) as c:
            def send(p, delivery, secret="sekret", event="pull_request"):
                b = json.dumps(p).encode()
                return c.post("/webhooks", content=b, headers={"X-Hub-Signature-256": compute_signature(secret, b), "X-GitHub-Event": event, "X-GitHub-Delivery": delivery})
            assert send(payload(), "d1", secret="wrong").status_code == 401
            r = send(payload(), "d1"); assert r.status_code == 202, r.text
            assert send(payload(), "d1").json()["status"] == "duplicate"
            assert send(payload(), "d2").json()["reason"] == "commit already reviewed"
            assert send(payload(draft=True, sha="z"), "d3").json()["reason"] == "pull request is a draft"
            assert send(payload(action="closed", sha="y"), "d4").json()["status"] == "skipped"
            assert send(payload(utype="Bot", sha="w"), "d5").json()["status"] == "skipped"
            assert send(payload(assoc="NONE", sha="v"), "d6").json()["status"] == "skipped"
            assert send({}, "d7", event="check_suite").json()["status"] == "skipped"
            for _ in range(50):
                if posted: break
                time.sleep(0.05)
    assert posted["event"] == "COMMENT" and posted["commit_id"] == "abc1234def"
    assert "SQL injection" in posted["body"] and "nit" not in posted["body"]
    assert "Hardcoded secret (stripe key)" in posted["body"] and "line 2" in posted["body"]
    assert "sk_live_51Hx" not in posted["body"] and "sk_test_ABC" not in posted["body"]  # output scrubbed
    assert posted["auth"] == "Bearer ghs_x"
    assert "Hardcoded API Key" not in posted["body"]  # model's duplicate of the guardrail finding dropped

    # Audit log captured every decision, without any secret values
    decisions = sorted(r["decision"] for r in test_audit.query("SELECT decision FROM intake_events"))
    assert decisions == ["duplicate", "queued", "rejected"] + ["skipped"] * 6
    for _ in range(50):
        if test_audit.query("SELECT 1 FROM job_events WHERE status='posted'"): break
        time.sleep(0.05)
    statuses = [r["status"] for r in test_audit.query("SELECT status FROM job_events ORDER BY id")]
    assert statuses == ["started", "fetched", "posted"]
    call = test_audit.query("SELECT * FROM llm_calls")[0]
    assert call["prompt_version"] == "review-v1" and call["input_tokens"] == 300 and call["latency_ms"] == 1500
    red = test_audit.query("SELECT kind, file, line FROM redactions")
    assert [(r["kind"], r["file"], r["line"]) for r in red] == [("stripe_key", "a.py", 2)]
    f = {(r["source"], r["title"], r["posted"]) for r in test_audit.query("SELECT * FROM findings")}
    assert ("guardrails", "Hardcoded secret (stripe key)", 1) in f and ("model", "nit", 0) in f
    assert ("model", "[duplicate of guardrails] Hardcoded API Key", 0) in f
    dump = str([dict(r) for t in ["intake_events","job_events","llm_calls","redactions","findings"]
                for r in test_audit.query(f"SELECT * FROM {t}")])
    assert "sk_live" not in dump and "SELECT * FROM t" not in dump  # no secrets, no code

def test_audit_is_append_only():
    import sqlite3, pytest
    from grizzly_review.audit.store import AuditLog
    a = AuditLog(":memory:")
    a.intake("queued", "d1", "pull_request")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        a._db().execute("UPDATE intake_events SET decision='skipped'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        a._db().execute("DELETE FROM intake_events")

def test_parse_fence():
    import pytest
    from grizzly_review.worker.reviewer import parse_review
    assert parse_review('```json\n{"summary":"s","findings":[]}\n```')["findings"] == []
    assert parse_review('{"summary":"looks fine"}')["findings"] == []
    with pytest.raises(ValueError, match="raw|missing"):
        parse_review('{"review":"x"}')

def test_weekly_spend_budget():
    from datetime import date
    from grizzly_review.worker.budget import SpendBudget, estimate_cost
    day = [date(2026, 12, 7)]  # a Monday
    b = SpendBudget(weekly_usd=1.00, daily_calls=3, today=lambda: day[0])
    assert estimate_cost(1_000_000, 0, 3.0, 15.0) == 3.0
    b.record(0.60); assert b.allow()[0]
    b.record(0.45)
    ok, reason = b.allow(); assert not ok and "weekly spend cap" in reason
    day[0] = date(2026, 12, 13)  # Sunday, same ISO week: still blocked
    assert not b.allow()[0]
    day[0] = date(2026, 12, 14)  # next Monday: weekly spend resets
    assert b.allow()[0]
    b.record(0); b.record(0); b.record(0)
    ok, reason = b.allow(); assert not ok and "daily call cap" in reason


def test_ollama_provider(monkeypatch):
    import asyncio, respx, httpx
    from grizzly_review import settings as s
    from grizzly_review.worker import llm
    from grizzly_review.worker.budget import SpendBudget
    cfg = s.Settings("x", "1", s.Path("k"), "https://api.github.com", "", "m",
                     llm_provider="ollama", ollama_url="http://localhost:11434", ollama_model="gemma3")
    monkeypatch.setattr(llm, "settings", cfg)
    monkeypatch.setattr(llm, "budget", SpendBudget(1.0, 5))
    with respx.mock() as rx:
        route = rx.post("http://localhost:11434/api/chat").respond(200, json={
            "message": {"content": '{"summary":"ok","findings":[]}'}, "prompt_eval_count": 120, "eval_count": 30})
        out = asyncio.run(llm.complete("sys", "user"))
        sent = __import__("json").loads(route.calls[0].request.content)
    assert out.provider == "ollama" and out.text.startswith("{") and out.input_tokens == 120
    assert sent["format"] == "json" and sent["stream"] is False and sent["model"] == "gemma3"
    with respx.mock() as rx:
        route = rx.post("http://localhost:11434/api/chat").respond(200, json={
            "message": {"content": "{}"}, "prompt_eval_count": 1, "eval_count": 1})
        asyncio.run(llm.complete("s", "u", json_schema={"type": "object"}))
        assert __import__("json").loads(route.calls[0].request.content)["format"] == {"type": "object"}
    assert llm.budget.calls_today == 2 and llm.budget.spent_this_week == 0.0  # local = $0

def test_claude_refused_without_prices(monkeypatch):
    import asyncio, pytest
    from grizzly_review import settings as s
    from grizzly_review.worker import llm
    from grizzly_review.worker.budget import SpendBudget
    cfg = s.Settings("x", "1", s.Path("k"), "https://api.github.com", "key", "m", llm_provider="anthropic")
    monkeypatch.setattr(llm, "settings", cfg)
    monkeypatch.setattr(llm, "budget", SpendBudget(1.0, 5))
    with pytest.raises(RuntimeError, match="USD_PER_MTOK"):
        asyncio.run(llm.complete("sys", "user"))


def test_redaction_patterns():
    from grizzly_review.guardrails.redaction import redact_patch, redact_text, secret_findings
    patch = "\n".join([
        "@@ -10,3 +10,8 @@",
        " unchanged = 1",
        "-old = 2",
        '+aws = "AKIAIOSFODNN7EXAMPLE"',
        '+db_password = "hunter2hunter2"',
        "+-----BEGIN RSA PRIVATE KEY-----",
        "+MIIEowIBAAKCAQEA",
        "+-----END RSA PRIVATE KEY-----",
        '+url = "postgres://admin:S3cretPass@db:5432/app"',
        '+who = "king@example.com"',
        "+not_a_card = 1733900000123",
    ])
    r = redact_patch("cfg.py", patch)
    for secret in ["AKIAIOSFODNN7EXAMPLE", "hunter2hunter2", "MIIEowIBAAKCAQEA", "S3cretPass", "king@example.com"]:
        assert secret not in r.text
    assert "1733900000123" in r.text  # fails Luhn, left alone
    lines = {h.kind: h.line for h in r.hits}
    assert lines == {"aws_access_key": 11, "hardcoded_credential": 12, "private_key": 13,
                     "connection_string_password": 16, "email": 17}
    found = secret_findings(r.hits)
    assert len(found) == 4 and all("hunter2" not in str(f) for f in found)  # email isn't a secret
    assert redact_text("card 4111 1111 1111 1111 ok").text == "card [REDACTED:card_number] ok"
    assert redact_text('token = "[REDACTED:github_token]"').hits == []  # no double counting


def test_drop_duplicate_secret_findings():
    from grizzly_review.guardrails.redaction import Hit, drop_duplicate_secret_findings
    hits = [Hit("stripe_key", True, "app.py", 8), Hit("email", False, "other.py", 2)]
    findings = [
        {"file": "app.py", "title": "Hardcoded API Key", "detail": "x"},
        {"file": "app.py", "title": "SQL injection", "detail": "concatenated query"},
        {"file": "other.py", "title": "Hardcoded password", "detail": "x"},  # no secret hit there
    ]
    kept, dropped = drop_duplicate_secret_findings(findings, hits)
    assert [f["title"] for f in dropped] == ["Hardcoded API Key"]
    assert [f["title"] for f in kept] == ["SQL injection", "Hardcoded password"]
