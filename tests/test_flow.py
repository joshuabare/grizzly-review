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
    async def fake_review(job, diff):
        assert "SELECT" in diff
        return {"summary": "Adds lookup.", "findings": [
            {"file": "a.py", "severity": "high", "category": "security", "title": "SQL injection", "detail": "d", "suggestion": "param", "confidence": 0.95},
            {"file": "a.py", "severity": "low", "category": "other", "title": "nit", "detail": "d", "suggestion": "", "confidence": 0.2}]}
    monkeypatch.setattr(consumer, "review_diff", fake_review)
    from grizzly_review.intake.security import compute_signature
    from grizzly_review.intake import app as appmod
    posted = {}
    with respx.mock(assert_all_called=False) as rx:
        rx.post("https://api.github.com/app/installations/99/access_tokens").respond(201, json={"token": "ghs_x", "expires_at": "2099-01-01T00:00:00Z"})
        rx.get("https://api.github.com/repos/joshua-sandbox-codereviewer/test-repo/pulls/1/files").respond(200, json=[
            {"filename": "a.py", "status": "modified", "additions": 1, "deletions": 0, "patch": "+q = \"SELECT * FROM t WHERE e='\" + e"},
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
    assert posted["auth"] == "Bearer ghs_x"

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
