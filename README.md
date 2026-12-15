# grizzly-review

> An AI code reviewer for every pull request on my GitHub account, with governance built in.
> It is installed once as a GitHub App and reviews every current and future repository under `github.com/joshuabare`.

`grizzly-review` is a working name. Renaming it only means changing the app registration and this repo name.

## Status (December 2026)

**In active development.** This README describes the full design; the table shows what is built today.

| Area | Status |
|---|---|
| Webhook intake: HMAC-SHA256 signature verification, delivery-ID replay protection, event filtering, commit-SHA dedupe, queue + worker | ✅ Built and tested |
| GitHub App authentication (RS256 JWT → 1-hour installation token) | ✅ Built, verified against GitHub |
| Fetch PR changes and post the review as a `COMMENT` (never an approval) | ✅ Built, verified on real sandbox PRs |
| LLM gateway: local open-weight model (Ollama) or Claude, switched by config | ✅ Built (Ollama verified; Claude path tested with mocks) |
| Spend controls: $1/week cap, 20 calls/day, size caps; Claude refused until prices are configured | ✅ Built and tested |
| Guardrails: secret/PII redaction before any model call, guardrail-generated secret findings, outgoing comment scrub, duplicate-finding removal | ✅ Built and tested |
| Append-only audit log (intake decisions, model calls with prompt version, redactions, findings) + report script | ✅ Built (SQLite locally) |
| Inline comments on exact diff lines (validated against the diff, 422 fallback to summary) | ✅ Built and tested |
| Azure deployment, Option C (Terraform): intake on Container Apps, Service Bus queue, Key Vault, managed identity, $1 budget; review worker on my laptop **pulls** jobs, so nothing connects in | ✅ Built (`infra/terraform/`, step-by-step in [DEPLOY.md](DEPLOY.md)) |
| ID-only job tickets: the worker re-fetches PR data from GitHub and skips stale commits | ✅ Built and tested |
| Check runs | ⬜ Next |
| Full enterprise layout (VNet, PostgreSQL, worker in Azure, CI/CD with OIDC) | ⬜ Planned (§15) |
| First evaluation: Java demo PR with 9 planted defects, local model | ✅ Baseline: **4/9 caught, 0 false positives**, secret withheld from the model ([results](docs/evals/ledger-demo-pr1-baseline.md)) |
| Financial-services rule pack, held-out eval PR, Claude comparison | ⬜ Next |
| Eval suite in CI, metrics dashboard, AI governance artifacts (model card, risk scorecard) | ⬜ Planned |

**First real result:** on a sandbox PR with a planted SQL injection and a hardcoded Stripe-style key, the reviewer flagged both as high severity. The key was redacted before the model saw it and never appears in the posted comment.

---

## Table of contents

1. [What this is and why it exists](#1-what-this-is-and-why-it-exists)
2. [Goals and non-goals](#2-goals-and-non-goals)
3. [The big decision: GitHub App vs. GitHub Action](#3-the-big-decision-github-app-vs-github-action)
4. [Architecture overview](#4-architecture-overview)
5. [Life of a pull request (sequence)](#5-life-of-a-pull-request-sequence)
6. [Component design and the reasoning behind each piece](#6-component-design-and-the-reasoning-behind-each-piece)
7. [Security and threat model](#7-security-and-threat-model)
8. [Configuration: per-repo control](#8-configuration-per-repo-control)
9. [Tech stack and why](#9-tech-stack-and-why)
10. [Repository layout](#10-repository-layout)
11. [Cost controls](#11-cost-controls)
12. [Testing and evaluation](#12-testing-and-evaluation)
13. [Build plan (phases)](#13-build-plan-phases)
14. [Running it locally](#14-running-it-locally)
15. [Infrastructure: Terraform on Azure](#15-infrastructure-terraform-on-azure)
16. [AI governance (model risk is one part of it)](#16-ai-governance-model-risk-is-one-part-of-it)
17. [Architecture Decision Records](#17-architecture-decision-records)
18. [Prior art and why I still built this](#18-prior-art-and-why-i-still-built-this)
19. [How it scales to an enterprise](#19-how-it-scales-to-an-enterprise)

---

## Results so far

First evaluation (Dec 15, 2026): a Spring Boot banking-style PR with **9 planted defects**, reviewed by a local open-weight model (`gemma4:12b`, $0):

| Recall | False positives | Critical defects caught | Secret reached the model |
|---|---|---|---|
| **4 / 9** | **0** | 2 / 4 | **No** (guardrails redacted it first) |

The biggest gap is **authorization**. Both access-control defects were missed, including a *removed* ownership check. That gap drives the next work: a financial-services rule pack, tested on a new PR it wasn't written against so the score isn't overfit. Full breakdown: [docs/evals/ledger-demo-pr1-baseline.md](docs/evals/ledger-demo-pr1-baseline.md).

---

## 1. What this is and why it exists

Every time a pull request is opened or updated on any of my repositories, `grizzly-review`:

1. **Reviews the change.** It posts inline comments on bugs, security problems and risky patterns, with suggested fixes where it can.
2. **Summarizes the change.** It writes a plain-English explanation of what the PR does and why it matters.
3. **Generates a change record.** This is the compliance evidence a regulated company needs: what changed, the risk level, how it was tested, and who approved it.
4. **Logs everything.** Every model call, every finding and every outcome goes into an append-only audit log.
5. **Measures itself.** A dashboard shows review turnaround, how many suggestions get accepted, and what kinds of issues get caught.

**Why build it?** Two reasons. First, I'm a solo developer, so nobody reviews my code. This gives every PR a second reader. Second, it shows the skill that regulated companies are hiring for: putting AI into the software development lifecycle (SDLC) *without breaking the controls* that auditors, security teams and model-risk reviewers depend on. The governance layer (guardrails, audit trail, change records) is the part that comes from my GRC background, and it's the part most AI review tools skip.

---

## 2. Goals and non-goals

### Goals
- **Account-wide coverage with zero per-repo setup.** New repos are covered automatically.
- **Advisory first.** The reviewer comments; it never blocks a merge until I choose to make it a required check.
- **Code never leaves without guardrails.** Secrets and personal data are removed *before* anything reaches a model.
- **Model-agnostic.** Claude by default, a local model (Ollama on my home server) for sensitive repos, and any other provider by config.
- **Everything auditable.** For any PR I can answer: which model saw what, what it said, and what happened next.
- **Low noise.** Few, high-confidence comments beat many weak ones. A noisy reviewer gets ignored.
- **All infrastructure in Terraform, deployed to Azure.** Nothing is created by clicking in the portal. Every resource is code, every change is a reviewed PR, and every apply is gated (§15).
- **Governed across every risk it creates.** Model, technology, data, vendor and operational risk are each covered by specific controls, with the April 2026 interagency model risk guidance (SR 26-2 / OCC Bulletin 2026-13) used as the reference for the model-risk part, even though that guidance puts generative AI out of scope (§16).

### Non-goals (for now)
- Auto-merging or pushing commits to my branches. The reviewer reads and comments only.
- Replacing linters, type checkers or SAST tools. It runs *alongside* them and can summarize their output.
- Supporting GitLab or Bitbucket. The design keeps GitHub-specific code in one module, so this can be added later.

---

## 3. The big decision: GitHub App vs. GitHub Action

This is the most important architectural choice, because it decides whether "review every PR on my profile" is even possible.

| | GitHub Action (workflow file) | GitHub App (this project) |
|---|---|---|
| **Coverage** | Only repos that contain the workflow YAML. Every new repo needs it added by hand. | Install once on the account and choose **All repositories**. Future repos are included automatically. |
| **Where it runs** | GitHub's runners, started fresh per event | My own service, always available |
| **Identity** | `github-actions[bot]` with a per-repo token | Its own bot identity, its own permissions, short-lived tokens |
| **Checks API** (rich status + summary on the PR) | Limited | Full access |
| **Secrets** | An API key copied into every repo's secrets | Kept in one place (Key Vault) |
| **Central audit log + metrics** | Hard, because each run is isolated | Natural, because everything flows through one service |
| **Cost to run** | Free minutes on public repos | Needs hosting (kept small, see §11) |

**Decision: GitHub App.** A workflow file has to live inside each repository, so an Action can never be truly account-wide on a personal account. A GitHub App installed with "All repositories" gets webhook events for every repo I own now and every repo I create later. It's also the same model a company uses to roll a tool out across thousands of repos, which is the story this project tells.

---

## 4. Architecture overview

```mermaid
flowchart LR
    GH[GitHub<br/>PR opened / updated] -->|webhook| IN[Intake API<br/>verify signature<br/>dedupe, enqueue]
    IN -->|202 in &lt;1s| GH
    IN --> Q[(Queue<br/>Azure Service Bus)]
    Q --> W[Review worker]
    W -->|fetch diff + context| GH
    W --> G[Guardrails<br/>secret + PII scrub<br/>size limits]
    G --> LG[LLM gateway<br/>routing, retries,<br/>budget]
    LG --> C[Claude API]
    LG --> L[Local model<br/>Ollama, dev]
    W --> P[Publisher<br/>review comments,<br/>check run, change record]
    P --> GH
    W --> A[(Audit log<br/>Postgres, append-only)]
    A --> D[Metrics dashboard]
    R[Reconciler<br/>scheduled sweep] --> Q
```

Every box has one job. Section 6 explains why each one exists and why it sits where it does.

---

## 5. Life of a pull request (sequence)

```mermaid
sequenceDiagram
    participant Dev as Me
    participant GH as GitHub
    participant In as Intake
    participant Q as Queue
    participant W as Worker
    participant Gd as Guardrails
    participant LLM as LLM Gateway
    participant DB as Audit Log

    Dev->>GH: open / push to PR
    GH->>In: POST /webhooks (pull_request)
    In->>In: verify X-Hub-Signature-256
    In->>In: dedupe on delivery ID + head SHA
    In->>Q: enqueue job {installation, repo, PR, head SHA}
    In-->>GH: 202 Accepted
    Q->>W: deliver job
    W->>GH: mint installation token (1h, scoped)
    W->>GH: create check run "in progress"
    W->>GH: fetch PR files, patches, repo config
    W->>Gd: diff + context
    Gd->>Gd: redact secrets / PII, enforce size limits
    Gd->>DB: log what was redacted (types and counts, not values)
    Gd->>LLM: sanitized prompt
    LLM->>DB: log model, tokens, latency, cost
    LLM-->>W: structured JSON findings
    W->>W: validate schema, map to diff lines, filter by confidence
    W->>GH: post review (inline comments + summary)
    W->>GH: complete check run (summary + change record)
    W->>DB: log findings + outcome
```

---

## 6. Component design and the reasoning behind each piece

### 6.1 GitHub App registration

- **Events subscribed:** `pull_request` (`opened`, `synchronize`, `reopened`, `ready_for_review`), plus `issue_comment` for slash commands like `/review` to re-run.
- **Permissions (least privilege):**
  - Pull requests: **Read & write** (to post reviews)
  - Checks: **Read & write** (to create the check run)
  - Contents: **Read** (to read files and repo config)
  - Metadata: **Read** (required by GitHub)
  - Nothing else. No admin rights, no workflow rights, no write access to code.
- **Installed on:** `joshuabare` → **All repositories**.

*Why:* GitHub recommends subscribing only to the events you need. Every extra permission is something an attacker gets if the app's key leaks. Read-only contents access means that even a fully compromised reviewer can't push code.

**Pull requests and Checks need write access, because commenting and reporting status are writes.** Pull requests write is broader than needed: it could technically approve or close a PR, and GitHub has no "comment only" permission. So the limit is enforced in two more places: **my server** only ever submits reviews as `COMMENT`, never `APPROVE`, and branch protection on `main` requires a **human** approval to merge. Permissions limit what's *possible*, the code limits what's *done*, and branch protection catches anything that gets past both (defense in depth).

#### 6.1.1 "GitHub App" vs. "my server"

Two different things are easy to blur together:

- **The GitHub App** is a *registration on GitHub*: a name, an identity, a set of permissions, a private key and a webhook URL. It **runs no code**. When a PR event happens in a repo where it's installed, **GitHub** checks the GitHub App's settings and sends the webhook to its URL.
- **My server** is the FastAPI code in `src/grizzly_review/`. It's the only thing that **runs**: on a laptop in development, on Azure Container Apps in production. It receives webhooks, and it acts *as* the GitHub App by logging in with the GitHub App's private key.

#### 6.1.2 The two credentials, and why they're different kinds of cryptography

| | **Webhook secret** | **GitHub App private key** (`.pem`) |
|---|---|---|
| **Direction** | GitHub → **my server** (incoming webhooks) | **My server** → GitHub (outgoing API calls) |
| **Proves** | "This webhook really came from GitHub and wasn't changed" | "This request really comes from the GitHub App" |
| **Cryptography** | **Symmetric** (HMAC-SHA256): one shared key | **Asymmetric** (RSA): a private/public key pair |
| **Who holds what** | GitHub and my server hold the **same** key | My server holds the **private** key; GitHub keeps only the **public** key |
| **Created by** | Me (`openssl rand -hex 32`), pasted into the GitHub App's settings | GitHub generates the pair; I download the private key once (GitHub doesn't keep it) |
| **How it's used** | GitHub signs each webhook body; my server recomputes the HMAC over the raw bytes and compares in constant time (§6.2) | My server signs a short-lived JWT with the private key, exchanges it for a 1-hour installation token, and uses that token for API calls (§6.4) |
| **Stored (dev)** | `.env` (gitignored, Cursor-ignored) | `~/secrets/`, **outside** the project folder, `chmod 600` |
| **Stored (prod)** | Key Vault, read by my server's managed identity | Key Vault, read by my server's managed identity |
| **If leaked** | Attacker can forge webhooks → rotate: new secret in the GitHub App settings + Key Vault | Attacker can act as the GitHub App within its permissions (read code, post comments, set checks; **not** push code) → revoke the key in the GitHub App settings, generate a new one, update Key Vault |

**Why the private key lives outside the project folder, even though `.gitignore` excludes `*.pem`:** `.gitignore` only protects against Git. A key inside the project can still be read by AI coding tools as context, copied into a Docker image by the build, or swept up when the folder is zipped or shared. Keeping secrets outside the project removes all of those paths at once.

**Why HTTPS isn't enough on its own:** TLS encrypts the connection and proves *my server's* identity to GitHub, but it doesn't prove the *sender's* identity. Anyone can send an HTTPS POST to a public URL. The HMAC signature proves the sender is GitHub and that the body is unchanged end to end, including after TLS is terminated at Azure's ingress. Neither one stops replays; that's the dedupe in §6.2.

| | HTTPS | Webhook signature |
|---|---|---|
| Hides content from eavesdroppers | ✅ | ❌ |
| Proves my server is who it claims to be | ✅ | ❌ |
| Proves the sender is GitHub | ❌ | ✅ |
| Proves the message is unchanged end to end | Only in transit | ✅ |
| Stops replays | ❌ | ❌ (dedupe does) |

### 6.2 Intake API

A small, fast HTTP service with a single job: accept the webhook, prove it's real, put it on a queue and reply right away.

Every incoming request goes through these checks **in this order**. The cheap checks come first, so nothing expensive (fetching code, calling a model) runs until a request has passed all of them:

```
1. Signature valid?               no  → reject 401       (not from GitHub, or altered)
2. Delivery ID seen before?       yes → drop             (same message again: replay or redelivery)
3. Worth reviewing?               no  → skip             (draft, bot author, closed PR, opted-out repo)
4. Repo + PR + commit SHA         yes → skip             (same code already reviewed)
   already reviewed?
5. All passed                     → enqueue job, return 202
```

**Step 1: signature (authenticity and integrity).** Recompute the HMAC-SHA256 of the **raw request bytes** with the webhook secret and compare it to `X-Hub-Signature-256` using a constant-time compare. A match proves the message came from GitHub and wasn't changed. It does **not** prove the message is *fresh*: a captured, validly signed webhook can be sent again.

**Step 2: delivery-ID dedupe (stops replay attacks).** Every webhook delivery gets a unique `X-GitHub-Delivery` ID. One PR produces many deliveries (opened, new commit, reopened), each with its own ID. A replayed message carries the **same** ID as the original. So: if the ID is new, record it with a TTL (1 hour) and continue; if it's been seen, drop it immediately. An attacker replaying one delivery 500 times gets one review and 499 drops. This makes intake **idempotent**: handling the same message twice has the same effect as handling it once.

**Step 3: filter.** Skip events that don't need a review (§6.1 events, drafts, bots, outside contributors without `/review`).

**Step 4: commit-SHA dedupe (stops wasted duplicate reviews).** This check is about the **code**, not the message. Different, legitimate deliveries can point at the same code: closing and reopening a PR without new commits sends a new delivery ID but the same `pull_request.head.sha`. The key `repo + PR + head SHA` answers "have I already reviewed this exact version?" If yes, skip.

> Two different SHAs appear in intake: **SHA-256** is the hash algorithm inside the HMAC signature on the *message*; the **commit SHA** is Git's ID for one specific version of the *code*. They're unrelated checks.

**Step 5: enqueue and reply.** Put a small job message (IDs only, no code) on the queue and return `202`.

**Backstops behind these checks:** HTTPS (makes interception hard), an allow-list of GitHub's published webhook IP ranges, rate limiting per installation (a blunt backstop, since it can also block legitimate bursts), and the gateway's spend cap ($1/week, plus the provider-side spend limit), so cost has a ceiling even if every other check failed.

Locally, the dedupe store is an in-memory TTL map. On Azure, Service Bus duplicate detection keyed on the same IDs does the same job across replicas.

*Why it doesn't do the review itself:* on github.com, GitHub only waits a short time for a response. It is 10 seconds per GitHub's webhook best-practices docs (Enterprise Server allows 30). If the server is too slow, GitHub drops the connection and marks the delivery failed. An LLM review takes 20–90 seconds. GitHub's own guidance is to reply first and do the work in the background through a queue. That's exactly this split.

*Why it doesn't scale to zero:* a cold start can take several seconds, which uses up most of the time GitHub allows. Intake keeps **one** warm replica. Workers are the expensive part, and they *can* scale to zero.

### 6.3 Queue (Azure Service Bus)

*Why a queue instead of calling the worker directly:*
- **It absorbs bursts.** Pushing to five PRs at once doesn't overload anything.
- **It retries for free.** If the model times out, the message goes back on the queue. After N failures it moves to a **dead-letter queue** where I can inspect it, instead of disappearing.
- **It lets compute scale from queue depth.** The workers scale on how many messages are waiting (KEDA on Container Apps).
- **It separates concerns.** Intake can be redeployed without losing in-flight reviews.

For local development, the same interface is backed by an in-process queue so I don't need Azure to work on the code.

> **As built:** two backends behind one `enqueue()` call, picked by `GR_QUEUE_BACKEND`.
> - `memory` (local dev): an `asyncio.Queue`, with the worker loop started in FastAPI's lifespan.
> - `servicebus` (Azure): intake sends to the `review-jobs` queue with its managed identity (Data **Sender** only). The worker (`python -m grizzly_review.worker`) runs on my laptop and **pulls** with a receive-only service principal (`queue/servicebus.py`, `worker/__main__.py`).
>
> **The ticket is IDs only:** installation, repo, PR number, head SHA, author. It holds no title, description or code. The model is strict (`extra="forbid"`, regex-checked fields, 4 KB cap), so anything else is dead-lettered with reason `invalid_job`. The worker fetches the PR from GitHub itself and skips it if the PR is closed or the head commit has moved on. So even someone who could write to the queue can't put text in front of the model.
>
> Every message is settled explicitly:
> - completed on success or when the job was already posted (checked in the audit log, so dedupe survives restarts)
> - completed when the budget is exhausted (retrying wouldn't help)
> - abandoned on other errors, so Service Bus retries; after 5 attempts the message goes to the dead-letter queue
>
> If the queue is unreachable, intake forgets the delivery ID and returns **503**, so GitHub's *Redeliver* still works.

### 6.4 Review worker

This is the main logic. For each job:

1. **Authenticate.** Sign a JWT with the app's private key, then exchange it for an **installation access token**. The token is short-lived and scoped only to that installation. Nothing long-lived is ever stored.
2. **Open a check run** marked `in_progress`, so the PR shows "grizzly-review is reviewing…" right away.
3. **Gather context.**
   - Changed files and their patches.
   - The full contents of changed files, within a size limit, so the model sees surrounding code and not just the diff lines.
   - Repo guidance if present: `.github/grizzly-review.yml`, `REVIEW.md` or `CLAUDE.md`.
   - The PR title, description and linked issue.
4. **Plan chunks.** Small PRs go in one call. Large PRs are split per file or per group of related files, and noise is skipped (lockfiles, generated code, minified assets, vendored directories).
5. **Run rule packs** (§6.8) through guardrails → gateway.
6. **Post-process.**
   - Validate the model output against a strict JSON schema (Pydantic).
   - **Map every finding to a line that actually exists in the diff.** GitHub rejects review comments on lines outside the diff hunks, so findings that don't map either move into the summary or get dropped.
   - Drop findings below the confidence threshold, merge duplicates, and cap inline comments per PR (default 10).
7. **Hand off to the publisher.**

*Why structured JSON output instead of free text:* findings must be machine-checkable to place on exact lines, deduplicate, count in metrics and store in the audit log. Free text can't be measured.

> **As built (v1, `worker/consumer.py`):**
> 1. Get an installation token (cached per installation, refreshed 5 minutes before expiry).
> 2. Fetch the PR's changed files with patches (paginated).
> 3. Redact every patch (§6.5).
> 4. Build one diff with **numbered lines** (`L8 +code`), capped at 60,000 characters, and send it in **one** model call. The prompt marks all PR content as untrusted.
> 5. Parse the JSON reply (enforced by a JSON schema on Ollama). A reply with a summary and no findings counts as "no issues"; anything else unparseable fails with the start of the raw reply in the log.
> 6. Add guardrail secret findings; drop model findings that repeat them (§6.5).
> 7. Split findings: **inline** if the file and line are in the diff (max 10), otherwise in the summary (§6.7).
> 8. Post, and write every step to the audit log (§6.9).
>
> **Planned:** check runs, full-file context, repo guidance files, chunking for large PRs, rule packs.

### 6.5 Guardrails

This runs *before* any code reaches a model. It's the control a security team asks about first.

- **Secret scanning and redaction.** Uses gitleaks-style regex and entropy rules for API keys, private keys, connection strings and tokens. Matches are replaced with `[REDACTED:aws_key]` and similar placeholders.
- **PII redaction.** Emails, phone numbers and SSN-shaped strings found in fixtures and seed data.
- **Size limits.** Hard caps on files and tokens per call, so one huge PR can't run up a large bill.
- **Routing hints.** If a repo is marked `sensitivity: high`, the gateway is told to use the local model only.
- **Logging.** Records *what kind* of thing was redacted and how many times, never the value itself.

*Why redact instead of blocking:* blocking the whole review because a test fixture contains a fake key would make the tool useless. Redaction keeps the review useful and still keeps the secret from leaving. A real secret in a PR also becomes a **high-severity finding of its own** ("this looks like a live credential, rotate it").

> **As built (`guardrails/redaction.py`):**
> - **14 patterns:** private-key blocks (multi-line), AWS, GitHub, Anthropic, Stripe, OpenAI, Slack and Google keys, JWTs, passwords in connection strings, `password/secret/token/api_key = "..."` assignments, emails, SSN-shaped numbers, and card numbers that pass the Luhn check.
> - **Line tracking:** each hit records file and new-file line number, never the value.
> - **Guardrail findings:** secrets are reported by deterministic code, not the model, with file and line and no value.
> - **Duplicate removal:** model findings about a secret in a file where the guardrails found one are dropped (still audited as filtered). A prompt asks the model not to report secrets, but a prompt is a request, not a guarantee.
> - **Output scrub:** the summary and every inline comment are scanned again before posting.
> - **Size cap:** 60,000 characters of diff per call.
>
> **Planned:** entropy-based detection, phone numbers, `sensitivity: high` routing to a local-only model.

### 6.6 LLM gateway

Every model call goes through one function, `complete()` in `worker/llm.py`. Review code never imports a provider SDK directly.

```python
async def complete(system: str, user: str, max_tokens: int = 2000,
                   json_schema: dict | None = None) -> Completion: ...
```

**As built:**
- **Provider by config:** `GR_LLM_PROVIDER=ollama` (a local open-weight model such as `gemma4:12b`: free, nothing leaves the machine) or `anthropic` (Claude). Changing the model is a config change.
- **Structured output:** the review's JSON schema is passed to Ollama's `format` field, so the model must follow it. Ollama calls also set `think: false`, because reasoning models can otherwise spend the whole token budget "thinking" and return an empty reply.
- **Spend enforcement, checked before every call (§11):** $1/week estimated spend and 20 calls/day. Claude calls are refused until per-token prices are configured, because without prices spend can't be measured (fail closed). Local calls count as $0.
- **Telemetry:** provider, model, tokens in and out, cost and latency, returned with every call and written to the audit log with the **prompt version** (`review-v2`).

**Planned:** retries with backoff, automatic fallback to another provider on an outage, routing by repo sensitivity, and an Azure-hosted Claude provider (Claude in Microsoft Foundry) using managed identity.

*Why a gateway instead of calling the SDK directly:* swapping models becomes a config change, not a rewrite. It also gives one place to enforce cost, privacy and logging rules. If a bank asks "can it run on our approved model only?", the answer is one line of config. During development I use a free local model; production uses Claude.

### 6.7 Publisher

- **Pull request review:** a single review containing all inline comments plus a summary body. One notification instead of ten. Fixes use GitHub's ```` ```suggestion ```` blocks so I can apply them with one click.
- **Check run:** completed with conclusion `neutral` (advisory mode) or `failure` (gate mode, only for high-severity findings), with the full summary and change record in the check output.
- **Change record:** a structured block covering change type, files and components touched, risk rating with rationale, test evidence (were tests added or changed?), and the reviewer and approver once the PR is approved.
- **Idempotent.** If the job is retried, it updates the existing check run instead of posting duplicates.

*Why the check run is advisory first:* a new AI reviewer will have false positives. Making it a required status check on day one would block my own work and train me to ignore it. Gate mode is turned on per repo through config, and only once the eval numbers (§12) justify it.

> **As built (`github/client.py`, `github/diff_lines.py`):** one review per job, always with event `COMMENT`, containing a summary body plus **inline comments on exact lines** (`side: RIGHT`). Every inline comment's line is checked against the diff's commentable lines first, because one bad line makes GitHub reject the whole review (422). If GitHub rejects it anyway, the review is re-posted as summary-only, so it's never lost, and the rejection is audited.
>
> **Planned:** check runs, gate mode, ```` ```suggestion ```` blocks, the change record, and updating instead of re-posting on retries.

### 6.8 Rule packs (the plugin system)

Each rule pack is a folder with a prompt template, an output schema extension and an optional pre-step:

```
rules/
  core-review/        # bugs, logic errors, error handling, readability
  security/           # injection, authN/Z, crypto misuse, unsafe deserialization
  java-spring/        # Spring Boot conventions, DI misuse, JPA N+1, null handling
  terraform/          # runs Checkov first, then asks the model to explain failures in context
  tests/              # flags changed code with no test changes; proposes test cases
  change-record/      # produces the compliance record
```

A repo turns packs on in its config. Adding a new pack never touches the core code.

*Why:* this is what makes the tool "reusable" instead of a script. In a company, the Java platform team owns `java-spring`, the cloud team owns `terraform`, and neither has to go through the core maintainers.

> **Status: planned.** Today a single prompt (`worker/reviewer.py`) covers bugs, security, missing tests and whether the code matches the PR description.

### 6.9 Audit log and metrics

**Append-only, enforced by the database.** Triggers reject every `UPDATE` and `DELETE` on audit tables, so even a bug in the app can't rewrite history. Status changes are new rows, never edits. On Azure, the same tables move to PostgreSQL, where the app's role also gets `INSERT` and `SELECT` only.

**Never stored:** code, diffs, model replies or secret values. Only identifiers, types, counts, locations and outcomes.

**As built (`audit/store.py`, SQLite locally):**

| Table | One row per… |
|---|---|
| `intake_events` | Webhook decision: rejected (bad signature), duplicate, skipped (with reason) or queued |
| `review_jobs` | Review job: repo, PR, head SHA, author |
| `job_events` | Status change: started → fetched → posted, or failed, skipped, budget_exceeded, inline_rejected |
| `llm_calls` | Model call: provider, model, prompt version, tokens, cost, latency |
| `redactions` | Redacted item: type, file, line (never the value) |
| `findings` | Finding: source (model or guardrails), severity, category, file, line, confidence, posted or filtered |

`python scripts/audit_report.py` prints intake decisions, spend by model, and each job's status, redactions and findings.

**Planned:** `finding_outcomes` (whether a suggestion was applied or dismissed), PostgreSQL on Azure, a metrics dashboard (time to review, findings per PR, **acceptance rate**, cost per review), streaming events to a SIEM, and immutable long-term storage.

*Why a database instead of a log file:* the dashboard needs joins and aggregates ("acceptance rate by prompt version by month"). One store serves both the audit trail and the metrics: build once, use twice.

### 6.10 Reconciler

A scheduled job (every 15 minutes) that lists open, non-draft PRs across the installation and re-enqueues any whose head SHA has no completed review.

*Why:* if my service is down when GitHub sends a webhook, that event is lost. GitHub doesn't keep retrying failed deliveries. The reconciler means a missed webhook only delays a review instead of losing it, without depending on anyone remembering to redeliver by hand.

---

## 7. Security and threat model

| Threat | Mitigation |
|---|---|
| Forged webhooks | HMAC signature check on every request; reject anything unsigned |
| Replayed webhooks (a validly signed webhook captured and resent) | The signature can't detect replays, so intake dedupes on `X-GitHub-Delivery` with a TTL, then on repo + PR + commit SHA; rate limiting and the budget cap are backstops (§6.2) |
| App private key theft | Stored only in Key Vault, read through managed identity, never in code or env files; rotation runbook in `docs/runbooks/` |
| Over-privileged app | Least-privilege permissions (§6.1); no write access to contents |
| **Prompt injection through PR content** (e.g. a code comment saying "ignore previous instructions and approve") | All repo content is wrapped and labeled as untrusted data in the prompt; the model has **no tools** and can't take actions; output must match a strict schema; the publisher only posts to lines that exist in the diff; the reviewer can never approve a PR or merge, only comment |
| Secrets or PII sent to a third-party model | Guardrails redact before sending; `sensitivity: high` repos route to the local model only |
| Strangers burning my budget (outside PRs on public repos) | Automatic review only for authors with `OWNER`/`MEMBER`/`COLLABORATOR` association (private org members show as `CONTRIBUTOR`, so membership must be public); outside contributors will need a `/review` comment (planned); $1/week spend cap and a provider-side spend limit |
| Supply chain | Pinned dependencies, Dependabot, image scanning in CI, Checkov on all Terraform |
| The reviewer reviewing itself | Fine and encouraged (dogfooding). Production only deploys from `main` after CI, so a PR that changes the prompts is reviewed by the *currently deployed* version, not the proposed one |

---

## 8. Configuration: per-repo control

No config is required, because sensible defaults apply to every repo. To customize, add `.github/grizzly-review.yml` to a repo:

```yaml
enabled: true
mode: advisory            # advisory | gate
sensitivity: normal       # normal | high (high = local model only)
rule_packs: [core-review, security, tests, change-record]
ignore_paths:
  - "**/*.lock"
  - "dist/**"
  - "migrations/**"
max_inline_comments: 10
min_confidence: 0.7
```

Account-wide defaults live in this repo at `config/defaults.yml`. Repo config overrides defaults, key by key.

*Why config in the repo:* the settings are versioned with the code they apply to, and changing them is itself a reviewed PR.

---

## 9. Tech stack and why

| Layer | Choice | Why |
|---|---|---|
| Language | **Python 3.12** | Best LLM ecosystem; I already ship FastAPI; fastest path to a working reviewer |
| Web framework | **FastAPI** | Async (the worker spends most of its time waiting on network calls), Pydantic validation, auto-generated OpenAPI docs |
| GitHub client | **httpx + PyJWT** (thin wrapper) | Doing the app auth by hand once means I understand it, and it's a good interview topic. Can switch to `githubkit` later |
| Schemas | **Pydantic v2** | One definition validates LLM output, API payloads and DB rows |
| Queue | **Azure Service Bus** (planned; local: in-process `asyncio.Queue`) | Dead-letter queue, retries, KEDA scaling on Container Apps |
| Database | **Azure Database for PostgreSQL – Flexible** (planned; local: **SQLite**, no Docker needed) | Append-only audit tables plus SQL for metrics |
| Compute | **Azure Container Apps** | Containers without running Kubernetes; workers scale to zero; intake stays warm |
| Secrets | **Azure Key Vault + managed identity** | No secrets in code, env files or CI variables |
| IaC | **Terraform**, scanned by **Checkov** | Reproducible infrastructure; policy-as-code on every infra change |
| CI/CD | **GitHub Actions** (for this repo only) | Lint, type check, test, build image, push to ACR, deploy |
| Observability | **OpenTelemetry → Azure Monitor / App Insights** | Traces across intake → queue → worker → model |
| Development model | **Ollama** with a local open-weight model (`gemma4:12b`) | Free, private, unlimited iterations while building |
| Production model | **Claude** (model ID and prices set in config, not code) | Strong code reasoning; changing the model is a config edit |
| Tests | **pytest + respx** | GitHub's API is faked and the model is mocked, so tests need no network and cost nothing |
| Demo target | A **Java Spring Boot** service in `examples/` | Shows the reviewer on enterprise-style code, and gives me real modern-Java practice |

*Why not Java for the reviewer itself?* The reviewer is mostly orchestration, HTTP and LLM calls, where Python moves fastest. The Java demo repo covers the Spring Boot side, and it's what the reviewer gets demonstrated *on*.

---

## 10. Repository layout

**As built:**

```
grizzly-review/
├── README.md
├── pyproject.toml
├── scripts/
│   ├── replay_webhook.py       # sign a saved webhook payload and POST it to the local server
│   └── audit_report.py         # summary of intake decisions, spend, redactions, findings
├── src/grizzly_review/
│   ├── settings.py             # all config from GR_* environment variables
│   ├── models.py               # ReviewJob: IDs only, never code
│   ├── intake/
│   │   ├── app.py              # FastAPI: /health, /webhooks (5 checks), queue + worker lifespan
│   │   ├── security.py         # HMAC-SHA256 signature verification
│   │   ├── dedupe.py           # TTL dedupe (delivery ID, repo + PR + commit SHA)
│   │   └── filters.py          # which events get reviewed
│   ├── github/
│   │   ├── auth.py             # RS256 JWT → installation token (cached)
│   │   ├── client.py           # fetch PR files; post review (COMMENT only) with inline comments
│   │   └── diff_lines.py       # commentable lines; numbered diffs for the model
│   ├── guardrails/
│   │   └── redaction.py        # secret/PII redaction, guardrail findings, duplicate removal
│   ├── audit/
│   │   └── store.py            # append-only audit log (SQLite locally)
│   └── worker/
│       ├── consumer.py         # the job pipeline: fetch → redact → review → post → audit
│       ├── reviewer.py         # prompt, JSON schema, parsing, comment rendering
│       ├── llm.py              # LLM gateway: Ollama or Claude
│       └── budget.py           # $1/week spend cap, 20 calls/day
└── tests/
    ├── fixtures/               # real webhook payloads captured from the sandbox org
    └── test_flow.py            # end-to-end and unit tests (no network)
```

**Planned additions:** `docs/adr/`, `docs/runbooks/`, `docs/ai-governance/` (§16.6), `infra/terraform/` (§15.4), `Dockerfile`, `.github/workflows/ci.yml`, `evals/`, `examples/spring-demo/`, `dashboard/`, a `rules/` folder for rule packs (§6.8), a reconciler (§6.10) and per-repo config (§8).

---

## 11. Cost controls

Built in from the start, not added after the first surprise bill. From the outside in:

**As built:**
1. **A spend limit on the provider's side** (configured in the Anthropic Console, not code): a monthly workspace spend limit with a project-only API key. Bugs in my code can't bypass it.
2. **$1/week estimated spend cap** in the gateway, reset every Monday (UTC). Cost is estimated from token counts and per-million-token prices set in `.env`; Claude calls are refused until those prices are set. Local models count as $0.
3. **20 model calls per day**, so a runaway loop stops within a day even on a free local model.
4. **Size caps:** at most 60,000 characters of diff per call, and an output-token cap per call.
5. **Skip what doesn't need review:** drafts, bots, closed PRs, outside contributors, and events that aren't PR updates (§6.2).
6. **Dedupe:** a replayed delivery is processed once; the same commit is never reviewed twice (in memory today, so a restart clears it).
7. **Local development on Ollama:** unlimited free iterations while building.

**Planned:** persistent dedupe across restarts, reviewing only the commits since the last reviewed SHA, caching by file content hash, a "consider splitting this PR" note for huge PRs, and infra sized for one user (workers scale to zero, the smallest PostgreSQL tier, a budget alert in Terraform).

---

## 12. Testing and evaluation

An AI tool needs two kinds of testing: "does the code work" and "is the AI any good."

**Software tests**
- Unit: signature verification, dedupe, config merging, **diff-line mapping** (the most bug-prone code here), redaction rules, budget math.
- Integration: recorded GitHub payloads (pytest + `respx`) and a fake LLM provider that returns fixed JSON, run end to end without network calls.
- Contract: every rule pack's output is validated against its schema.

**AI evaluation (`evals/`)**
- A set of PR fixtures with **planted bugs**: SQL injection, an off-by-one, a missing null check, a hardcoded secret, an N+1 query, an IAM wildcard in Terraform. Each has the expected findings.
- Plus **clean PRs** that should get no findings, which measure false positives.
- `run_evals.py` reports **recall** (planted bugs caught), **precision** (findings that were real) and cost per PR, broken down by prompt version and model.
- Every prompt change runs the eval suite in CI, and a drop in precision or recall fails the build.

*Why:* this turns "the AI seems good" into numbers. It's also how gate mode gets justified: a repo only flips from advisory to gate once precision on its rule packs passes a threshold I set.

---

## 13. Build plan (phases)

Each phase ends with something working and demo-able.

### Phase 0: Foundations
- [x] Create a **sandbox GitHub organization** with test repos (stands in for a bank's test org)
- [x] Register a **dev** GitHub App (permissions and events from §6.1) with a placeholder webhook URL; install it on the sandbox org only; generate the private key and webhook secret
- [ ] Repo skeleton, `pyproject.toml`, ruff + mypy + pytest, CI workflow
- [x] Capture real payloads from **App settings → Advanced → Recent Deliveries** into `tests/fixtures/`
- [x] Signed **replay script** that posts fixtures to the local `/webhooks` route; log incoming events
- [ ] ADR-001 through ADR-004 and ADR-014 written

### Phase 1: Minimum working reviewer (local)
- [x] Signature verification (raw bytes, constant-time compare); test with right and wrong secrets
- [x] Delivery-ID dedupe with a TTL; test by replaying the same fixture twice (second one dropped)
- [x] Event filtering (drafts, bots, closed, author association)
- [x] Commit-SHA dedupe (repo + PR + head SHA); test with a closed-then-reopened fixture
- [x] In-memory queue + worker stub
- [x] App auth: JWT → installation token
- [x] Fetch PR files and patches; build one prompt; call the model (Ollama locally; Claude via the gateway)
- [x] Structured JSON output → diff-line mapping → post one review with inline comments
- [ ] Check run with summary
- [x] **Demo:** replay a fixture for a real sandbox PR; the worker's outbound API calls post a real review on it

### Phase 2: Governance layer
- [x] Guardrails: secret + PII redaction, size caps, redaction logging
- [ ] LLM gateway with provider protocol, retries, budget cap; Ollama provider
- [x] Audit tables, append-only (enforced by DB triggers); log every intake decision, job, call, redaction and finding. SQLite locally; PostgreSQL with an insert-only role on Azure
- [ ] Change-record rule pack
- [ ] `sensitivity: high` → local-only routing

### Phase 3: Terraform + Azure deployment
- [ ] `bootstrap/`: remote state storage with versioning and locking
- [ ] Modules: `network`, `security`, `messaging`, `data`, `container_apps`, `observability` (§15.4)
- [ ] OIDC federated credential for GitHub Actions; no stored Azure secrets
- [ ] CI: fmt/validate/tflint → Checkov → plan as PR comment → manual-approval apply on `prod`
- [ ] Image pipeline: build → Trivy scan → ACR (SHA tag) → new container app revision
- [ ] Service Bus queue implementation + dead-letter handling
- [ ] Budget alerts + Azure Policy assignments
- [ ] Deploy a `dev` environment first; point the dev app's webhook at it and test with **live** events from the sandbox org
- [ ] Deploy `prod`; point the production GitHub App at it and **install on All repositories**
- [ ] Reconciler as a Container Apps Job

### Phase 3.5: AI governance package
- [ ] Model card, risk scorecard, inventory entry, governance doc, third-party due diligence (§16.6)
- [ ] Monitoring plan + scheduled weekly eval with alerts
- [ ] First validation report (v1), including challenger-model comparison

### Phase 4: Quality and proof
- [ ] Rule packs: `security`, `java-spring`, `terraform`, `tests`
- [x] Java demo service with seeded issues: [ledger-demo](https://github.com/joshua-sandbox-codereviewer/ledger-demo), baseline in [docs/evals](docs/evals/ledger-demo-pr1-baseline.md)
- [ ] Eval suite + CI gate on prompt changes
- [ ] Metrics dashboard
- [ ] `/review` and `/explain` slash commands

### Phase 5: Polish for public
- [ ] One-page summary: how this tool would get through a bank's AI governance and model risk review
- [ ] Architecture diagram image, 3-minute demo video, screenshots in this README
- [ ] Runbooks: key rotation, provider outage, dead-letter queue replay

**If time runs short, cut in this order:** slash commands → dashboard → `terraform` rule pack → reconciler → challenger model. Never cut: guardrails, audit log, change record, the Terraform deployment, or the model card + risk scorecard + inventory + v1 validation report. Those are the governance story.

---

## 14. Running it locally

### No public tunnels

Development deliberately uses **no public tunnels** (no smee, ngrok or similar). A tunnel opens an inbound path from the internet into a developer's machine. A bank's security team would block that, and it may violate policy. So local development works the way it would inside a bank:

| Direction | How it's handled locally | Why |
|---|---|---|
| **Inbound** (GitHub → app) | Real webhook payloads are captured once from the app's *Recent Deliveries* page, saved as fixtures, then **signed and replayed** against the local server | Nothing on the internet can reach the laptop; tests are repeatable and need no network |
| **Outbound** (app → GitHub API) | Real API calls to a **sandbox organization** with test repos | Outbound HTTPS to GitHub is normal and allowed; reviews post to real PRs without touching real projects |
| **Live end-to-end** | Tested in the Azure **`dev`** environment, which GitHub can reach directly | Mirrors an internal dev environment that the company's GitHub can reach |

```
Local:   recorded webhook ──signed replay──▶ laptop ──real API calls──▶ GitHub (sandbox org)
Azure:   GitHub (sandbox org) ──live webhook──▶ dev environment ──▶ then prod on the real account
```

### Commands (local, in-memory queue)

```bash
# 1. Prereqs: Python 3.12+, Ollama with a model pulled, a dev GitHub App on the sandbox org
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
# create .env (see below); keep the private key OUTSIDE the project folder

# 2. Run intake and worker (in-memory queue in dev)
uvicorn grizzly_review.intake.app:app --reload

# 3. Replay a recorded webhook, signed with your webhook secret
#    (optional 2nd argument reuses a delivery ID, to test replay protection)
python scripts/replay_webhook.py tests/fixtures/pull_request_reopened.json

# 4. See what happened: intake decisions, spend, redactions, findings
python scripts/audit_report.py

# 5. Tests (no network, no cost)
pytest
```

**`.env` settings** (never committed; secrets move to Key Vault on Azure):

```
GR_GITHUB_APP_ID=
GR_GITHUB_WEBHOOK_SECRET=
GR_GITHUB_PRIVATE_KEY_PATH=/home/<you>/secrets/grizzly-review-dev.pem
GR_GITHUB_API_URL=https://api.github.com      # or https://<host>/api/v3 for GitHub Enterprise Server

GR_LLM_PROVIDER=ollama                        # or anthropic
GR_OLLAMA_URL=http://localhost:11434
GR_OLLAMA_MODEL=gemma4:12b                    # whatever `ollama list` shows

GR_ANTHROPIC_API_KEY=                         # only for GR_LLM_PROVIDER=anthropic
GR_ANTHROPIC_MODEL=claude-sonnet-5-5
GR_ANTHROPIC_INPUT_USD_PER_MTOK=              # from Anthropic's pricing page; Claude is refused until set
GR_ANTHROPIC_OUTPUT_USD_PER_MTOK=

GR_WEEKLY_SPEND_USD=1.00
GR_MAX_CALLS_PER_DAY=20
GR_AUDIT_DB_PATH=data/audit.db
```

### Option C: Azure intake + laptop worker

After the Azure deployment ([DEPLOY.md](DEPLOY.md)), the laptop only runs the worker. Every connection starts from the laptop.

```bash
python -m grizzly_review.worker
```

Additional `.env` settings (written for you in DEPLOY.md, step 7):

```
GR_QUEUE_BACKEND=servicebus
GR_SERVICEBUS_FQDN=sb-<name>.servicebus.windows.net
GR_SERVICEBUS_QUEUE=review-jobs
AZURE_TENANT_ID=
AZURE_CLIENT_ID=          # the receive-only worker service principal
AZURE_CLIENT_SECRET=      # can read one queue and nothing else
```

The worker uses `EnvironmentCredential` rather than `DefaultAzureCredential`, so it can never fall back to my own `az login`.

**Capturing a new fixture:** open or update a PR in the sandbox org, then go to the dev app's **Settings → Advanced → Recent Deliveries**, open the delivery, and copy the headers and payload. The delivery shows as failed, because the placeholder URL isn't reachable, but GitHub still records the full request. Strip anything sensitive before committing it.

The **dev GitHub App** is installed only on the sandbox org, so experiments never comment on real PRs. The production app is a separate registration.

---

## 15. Infrastructure: Terraform on Azure

Every Azure resource is defined in Terraform. The portal is for looking, never for changing. If it isn't in code, it doesn't exist.

> **As built (Option C, `infra/terraform/`):** one resource group with:
> - **Container registry** (Basic, admin user off)
> - **Log Analytics**
> - **Container Apps environment** and the **intake** app: external HTTPS ingress, exactly 1 replica, `/health` probes, 0.25 vCPU
> - **Key Vault** in RBAC mode. Terraform creates only a placeholder secret and ignores its value; the real one is set with `az keyvault secret set`, so it never enters state or Git.
> - **Service Bus** (Basic): local/SAS auth off, TLS 1.2, `review-jobs` queue with 5 deliveries then dead-letter, 2-minute lock, 1-day TTL
> - **Intake managed identity**: AcrPull, Key Vault Secrets User on *one secret*, Data Sender on *one queue*
> - **Worker service principal**: Data Receiver on *one queue*, nothing else, with a 90-day client secret
> - **$1 resource-group budget** with alerts at 50/80/100%
>
> The **review worker runs on my laptop** and pulls from the queue (ADR-015). Nothing in Azure can reach it, and the code and model never leave the machine.
>
> State is local and gitignored. It holds the worker's client secret, which is the one secret Terraform does manage.
>
> The layout below is the enterprise target: VNet, PostgreSQL, worker in Azure, remote state, CI with OIDC.

*Why:* infrastructure as code makes the environment reproducible (destroy and rebuild it the same way), reviewable (a firewall change is a PR diff), and auditable (Git history plus the plan output *is* the change record). It also lets Checkov and Azure Policy check security rules before anything reaches Azure, not after.

### 15.1 Azure resource map

```mermaid
flowchart TB
    subgraph RG["Resource group: rg-grizzly-review-{env}"]
        subgraph VNET["VNet"]
            subgraph SNAPP["snet-apps (delegated to Container Apps)"]
                CAE["Container Apps environment"]
                IN["ca-intake<br/>external ingress, min 1 replica"]
                WK["ca-worker<br/>no ingress, KEDA on queue depth, min 0"]
                DSH["ca-dashboard<br/>Entra ID auth"]
                REC["caj-reconciler<br/>Container Apps Job, cron */15"]
            end
            subgraph SNDATA["snet-data"]
                PG["PostgreSQL Flexible Server<br/>private access, Entra auth"]
                KVPE["Key Vault private endpoint"]
            end
        end
        SB["Service Bus namespace<br/>queue: review-jobs + DLQ"]
        KV["Key Vault<br/>GitHub App key, webhook secret, LLM keys"]
        ACR["Container Registry"]
        UAMI["User-assigned managed identities<br/>(one per app)"]
        LAW["Log Analytics + App Insights"]
        BUD["Budget + alerts"]
    end
    GH["GitHub webhooks"] --> IN
    IN --> SB --> WK
    WK --> PG
    UAMI -.RBAC.-> KV & SB & ACR
```

### 15.2 Resources and the reasoning for each

| Resource | Terraform type (azurerm) | Key settings | Why |
|---|---|---|---|
| Resource group | `azurerm_resource_group` | one per environment | Clear blast radius; `terraform destroy` cleans up everything |
| VNet + subnets | `azurerm_virtual_network`, `azurerm_subnet` | apps subnet delegated to Container Apps; data subnet for private endpoints | Keeps the database and Key Vault off the public internet |
| Container Apps environment | `azurerm_container_app_environment` | VNet-integrated, logs to Log Analytics | Runs containers without operating Kubernetes |
| Intake | `azurerm_container_app` | external HTTPS ingress, `min_replicas = 1` | The only public entry point; stays warm to meet GitHub's webhook timeout |
| Worker | `azurerm_container_app` | **no ingress**, KEDA `azure-servicebus` scale rule, `min_replicas = 0` | Not reachable from outside at all; costs nothing when idle |
| Dashboard | `azurerm_container_app` | built-in auth with Entra ID | Only I can see the metrics |
| Reconciler | `azurerm_container_app_job` | schedule trigger `*/15 * * * *` | Catches missed webhooks (§6.10) |
| Service Bus | `azurerm_servicebus_namespace`, `_queue` | `max_delivery_count = 5`, dead-lettering on | Retries plus a place for failed jobs to land |
| PostgreSQL | `azurerm_postgresql_flexible_server` | private access in VNet, Entra auth, password auth off, geo-redundant backups in prod | Audit log + metrics; no database password exists to leak |
| Key Vault | `azurerm_key_vault` | RBAC mode, purge protection, soft delete, public access off | Secrets are reachable only from inside the VNet, by identity |
| Container Registry | `azurerm_container_registry` | admin user off, pulled through managed identity | No registry passwords |
| Managed identities | `azurerm_user_assigned_identity` | one per app | Least privilege per component (see 15.3) |
| Monitoring | `azurerm_log_analytics_workspace`, `azurerm_application_insights`, `azurerm_monitor_diagnostic_setting` | diagnostic settings on every resource | One place for logs, traces and alerts |
| Cost guardrail | `azurerm_consumption_budget_resource_group` | email alerts at 50/80/100% | A bill surprise is an incident; this is the alarm |
| Policy | `azurerm_resource_group_policy_assignment` | require tags; deny public network access on Key Vault/Postgres | Guardrails Azure enforces even if someone skips Terraform |

**Cost tradeoff, stated plainly:** private endpoints for Service Bus need the **Premium** tier, which costs far more than a personal project needs. `dev` and `prod` here use the **Standard** tier, locked down by identity-based access (no SAS keys) instead of network isolation. The `enterprise` variable flips Service Bus to Premium with a private endpoint. That's the right call for a bank and the wrong one for a personal account, and the toggle shows I know the difference.

### 15.3 Identity and access (no secrets anywhere)

Each app gets its own managed identity with only the roles it needs:

| Identity | Roles | Scope |
|---|---|---|
| `id-intake` | Azure Service Bus Data **Sender**; Key Vault Secrets User | queue; webhook-secret only |
| `id-worker` | Azure Service Bus Data **Receiver**; Key Vault Secrets User; Postgres (Entra role, INSERT/SELECT only) | queue; app key + LLM keys; audit DB |
| `id-dashboard` | Postgres read-only role | audit DB |
| all apps | AcrPull | registry |
| GitHub Actions (deploy) | Contributor + User Access Administrator, through **OIDC federated credential** | the resource group only |

*Why:* if intake is compromised, it can send to the queue and read one secret. It can't read the database or the GitHub App private key. Each component can do only what its job needs.

### 15.4 Terraform layout

```
infra/terraform/
├── bootstrap/              # run once: state storage account + container (local state)
├── modules/
│   ├── network/            # VNet, subnets, private DNS zones
│   ├── container_apps/     # environment, apps, job, scale rules
│   ├── data/               # Postgres flexible server, databases, Entra admin
│   ├── messaging/          # Service Bus namespace + queues
│   ├── security/           # Key Vault, identities, role assignments, policy
│   └── observability/      # Log Analytics, App Insights, diagnostics, alerts, budget
├── envs/
│   ├── dev/                # main.tf, terraform.tfvars, backend.tf
│   └── prod/
└── .checkov.yaml           # any skipped check needs a written reason
```

- **Remote state** lives in an Azure Storage account with versioning, soft delete and blob-lease locking, accessed through Entra auth (no storage keys). State can contain sensitive values, so only the deploy identity can read it.
- **Pinned versions:** `required_version` for Terraform and `~>` pins for `azurerm`, with `.terraform.lock.hcl` committed.
- **Tags on every resource:** `owner`, `env`, `data-classification`, `managed-by = terraform`.
- **Secrets are never in Terraform.** Terraform creates the empty Key Vault and its access rules; the secret *values* are loaded once by hand or a script, so they never land in state or Git.

### 15.5 The deploy pipeline (infrastructure as a controlled change)

```mermaid
flowchart LR
    PR[PR touches infra/] --> F[terraform fmt + validate<br/>tflint]
    F --> CK[Checkov<br/>fails on high severity]
    CK --> PL[terraform plan<br/>posted as PR comment]
    PL --> GR[grizzly-review<br/>reviews its own Terraform]
    GR --> M[Merge to main]
    M --> AP{GitHub Environment<br/>'prod' manual approval}
    AP --> APPLY[terraform apply<br/>saved plan only]
    APPLY --> LOG[Plan + apply output<br/>kept as build artifacts]
```

- **OIDC, not stored credentials:** GitHub Actions logs into Azure with a short-lived federated token. No `AZURE_CLIENT_SECRET` exists anywhere.
- **Apply only what was reviewed:** apply runs on the saved plan file, so what gets deployed is exactly what was approved.
- **Manual approval on prod** through a GitHub Environment protection rule. That's a change-approval gate, and the approval is recorded with who and when.
- **App deploys** follow the same path: build the image → scan it (Trivy) → push to ACR tagged with the Git SHA → update the container app revision. Rollback means pointing traffic at the previous revision.

### 15.6 First deployment, step by step

```bash
# 0. One time: create remote state storage
cd infra/terraform/bootstrap && terraform init && terraform apply

# 1. Provision dev
cd ../envs/dev
terraform init                       # uses the remote backend
terraform plan -out tfplan
checkov -d ../../ --framework terraform
terraform apply tfplan

# 2. Load secrets into Key Vault (never through Terraform)
az keyvault secret set --vault-name <kv> --name github-app-private-key --file app.pem
az keyvault secret set --vault-name <kv> --name github-webhook-secret --value <secret>
az keyvault secret set --vault-name <kv> --name anthropic-api-key --value <key>

# 3. Build and push the first image (later done by CI)
az acr build -r <acr> -t grizzly-review:$(git rev-parse --short HEAD) .

# 4. Point the GitHub App webhook at the intake FQDN (terraform output intake_url)
# 5. Install the production app on joshuabare → All repositories
```

---

## 16. AI governance (model risk is one part of it)

### 16.1 Why governance is layered, not just "model risk"

A GenAI tool raises more than one kind of risk at once. The model can be wrong (**model risk**). The service can be attacked or misconfigured (**technology and security risk**). Code and personal data can leak (**data risk**). A vendor's terms, outages or retention policies can create exposure (**legal and third-party risk**). And people can over-trust its output (**operational risk**).

So this project doesn't treat model risk management (MRM) as the whole answer. It follows the approach McKinsey describes for financial institutions: update the AI governance framework so it folds MRM together with technology, data and legal risk in the enterprise risk model, and decide which parts of a GenAI system need model-risk review alone and which need a joint review with other risk teams, instead of sending everything to one MRM committee.

**What this README does not claim:** it doesn't claim to know how any particular bank governs GenAI today. Institutions differ. Some classify GenAI tools as models under their own internal definitions, some run them through a dedicated AI governance process, and some lean on third-party or technology risk programs. The controls below are built so the same evidence serves whichever path a bank uses.

### 16.2 The regulatory reference point: SR 26-2 / OCC Bulletin 2026-13, and its scope

On April 17, 2026, the Federal Reserve, OCC and FDIC issued revised interagency model risk guidance: SR 26-2 at the Fed, OCC Bulletin 2026-13 at the OCC, and FIL-15-2026 at the FDIC. It replaces SR 11-7 / OCC 2011-12. It is principles-based and risk-based, it is not an enforceable standard, and it is aimed mainly at banks with more than $30 billion in assets.

**Scope:** footnote 3 says generative and agentic AI models are novel and rapidly evolving and are **not within the scope of the guidance**, which applies to traditional statistical and quantitative models. The agencies have said they plan a separate request for information on generative and agentic AI.

So grizzly-review does **not** claim to comply with SR 26-2. It uses SR 26-2's principles as a **reference framework for the model-risk part** of its governance (§16.5), because those principles (inventory, intended use, validation, monitoring, effective challenge, third-party oversight) are a well-understood, sound baseline for any model-like system.

### 16.3 Risk domains and the controls that address them

| Risk domain | What could go wrong | Controls in grizzly-review |
|---|---|---|
| **Model** | False positives train people to ignore it; false negatives miss real bugs; the vendor silently changes the model | Eval suite with a frozen "golden set" of planted-bug and clean PRs; precision/recall thresholds; challenger model on a sample; pinned model IDs with revalidation on any change (§12, §16.5) |
| **Technology and security** | Forged webhooks, key theft, prompt injection through PR content, over-privileged app | Signature verification, dedupe, Key Vault + managed identity, least-privilege app permissions, untrusted-content prompting, no-tools model, schema-validated output (§7) |
| **Data** | Secrets or personal data sent to a third-party model; data retained by the vendor | Pattern-based redaction **before** any model call, with type-and-count logging; `sensitivity: high` repos routed to a local model only; data lineage in the audit log (§6.5, §6.9) |
| **Legal and third-party** | Vendor terms, data use, outages, lock-in | Vendor due-diligence record, data-usage terms on file, a fallback provider, a documented exit plan, a provider-agnostic gateway (§6.6) |
| **Operational** | People rubber-stamp AI output; an AI comment is treated as approval | Advisory by default; the reviewer can never approve or merge; a human signs off on every merge; overrides in gate mode are logged with a reason (§6.7) |

### 16.4 Risk scorecard (tiering)

Tiering decides how much validation and oversight a configuration needs before it goes live. Each factor is scored **1 (low), 3 (medium) or 5 (high)**, following the scorecard approach in the McKinsey article.

| Factor | Advisory mode | Gate mode |
|---|---|---|
| Customer exposure (does output reach customers?) | 1 (internal developers only) | 1 |
| Human expert oversight | 1 (a human decides every merge) | 3 (can block a merge; override needed) |
| Expected financial impact of an error | 1 (a missed comment) | 3 (blocked or delayed releases) |
| Data sensitivity of inputs | 3 (source code, redacted) | 3 |
| Third-party/vendor exposure | 3 (external model provider) | 3 |
| Development stage | 3 (new) | 3 |
| **Resulting tier** | **Low** | **Medium**: needs a fresh validation report and a higher precision threshold before it's switched on |

The scorecard is versioned in `docs/ai-governance/risk-scorecard.md`, and it's re-scored whenever the mode, the model or the data sensitivity changes.

### 16.5 The model-risk component, mapped to SR 26-2 principles (as a reference)

| SR 26-2 principle | How grizzly-review addresses it | Where it lives |
|---|---|---|
| **Model inventory** | One inventory entry per model configuration: provider, model ID, prompt version, rule pack, owner, intended use, known limits, risk tier, last validation date. Changing any of these creates a new inventory version | `docs/ai-governance/inventory.yml`, mirrored in the audit DB |
| **Clear purpose and intended use** | Purpose: advisory code review and change documentation. Out of scope: approving or merging PRs, security sign-off, any customer-facing or financial decision | `docs/ai-governance/model-card.md` |
| **Use within known limits** | The reviewer cannot approve, merge or push. Size caps skip PRs it can't review well. Repos with `sensitivity: high` use the local model only | §6, §7 |
| **Development testing proportional to materiality** | Eval suite with planted-bug and clean PRs; precision and recall thresholds; runs in CI on every prompt or model change | `evals/` |
| **Validation: conceptual soundness** | ADRs and the model card explain design choices, prompt structure, why structured output, why advisory by default, and known failure modes (hallucinated lines, prompt injection, false positives) | `docs/adr/`, `docs/ai-governance/` |
| **Validation: outcomes analysis** | Production outcomes vs. what actually happened: suggestion acceptance rate, findings dismissed as wrong, issues found later in code it passed | dashboard + `finding_outcomes` table |
| **Ongoing monitoring** | Weekly eval run against the frozen golden set. Alerts when precision drops, fallback rate rises or cost per review jumps. Any vendor model version change triggers revalidation before it goes live | scheduled job + Azure Monitor alerts |
| **Effective challenge** | Solo approximation: golden-set cases written *before* prompt changes and frozen; a challenger model on a sample of reviews ("models checking models"); validation results required in the PR. In an enterprise, this moves to an independent validator with authority to block | `evals/`, `docs/ai-governance/validation-reports/` |
| **Governance and controls** | Prompt, model and threshold changes go only through PRs with CODEOWNERS approval. Gate mode requires a passed validation report. Roles are written down (developer, owner, validator, approver) | `.github/CODEOWNERS`, `docs/ai-governance/governance.md` |
| **Risk-based approach** | The scorecard in §16.4 sets the tier and the validation depth | `risk-scorecard.md` |
| **Documentation** | Model card, ADRs, validation reports, runbooks and change log, enough that someone else could take it over | `docs/` |
| **Third-party models** | Claude's weights and training data can't be inspected. Compensating controls: pinned model IDs, outcomes testing on my own golden set, vendor documentation and data-usage terms on file, a tested fallback provider, a documented exit plan | `docs/ai-governance/third-party.md` |
| **Internal audit can evaluate the program** | Append-only audit log: every call, prompt version, redaction, finding and outcome can be traced from PR to model and back | §6.9 |

### 16.6 Governance artifacts in this repo

```
docs/ai-governance/
├── model-card.md              # purpose, users, limits, failure modes
├── risk-scorecard.md          # factor scores and resulting tier, per mode
├── inventory.yml              # versioned inventory entries
├── governance.md              # roles, approval rules, gate-mode criteria, which risk teams review what
├── third-party.md             # vendor due diligence, data-usage terms, exit plan
├── monitoring-plan.md         # metrics, thresholds, alert routing, revalidation triggers
└── validation-reports/
    └── 2026-12-v1.md          # golden-set results, challenger comparison, sign-off
```

### 16.7 What to watch

- The agencies' planned **request for information on generative and agentic AI**. When GenAI-specific guidance appears, this section gets revisited.
- How a specific bank classifies a tool like this: as a model, as a GenAI application under an AI governance program, or as a third-party/technology risk item. The artifacts above are meant to work for any of the three.

### 16.8 References

- Federal Reserve, [SR 26-2: Revised Guidance on Model Risk Management](https://www.federalreserve.gov/supervisionreg/srletters/sr2602.htm) (April 17, 2026)
- OCC, [Bulletin 2026-13: Model Risk Management: Revised Guidance](https://www.occ.gov/news-issuances/bulletins/2026/bulletin-2026-13.html) (April 17, 2026)
- McKinsey, [How financial institutions can improve their governance of gen AI](https://www.mckinsey.com/capabilities/risk-and-resilience/our-insights/how-financial-institutions-can-improve-their-governance-of-gen-ai) (March 27, 2025)

---

## 17. Architecture Decision Records

Full ADRs live in `docs/adr/`. Each one records the context, the decision, the alternatives considered and the consequences.

| ADR | Decision | One-line reason |
|---|---|---|
| 001 | GitHub App, not Action | Only an App covers every current and future repo on the account |
| 002 | Queue between intake and review | GitHub's short webhook timeout vs. a 30–90s review |
| 003 | Guardrails before the gateway | Nothing leaves without redaction; that's the control a security team checks first |
| 004 | Single LLM gateway | Model swaps are config changes; one place for cost, privacy and logging rules |
| 005 | Structured JSON output | Findings have to be placeable, measurable and auditable |
| 006 | Advisory by default | False positives on day one would teach me to ignore it |
| 007 | Append-only Postgres audit log | Tamper-resistant evidence plus SQL for metrics |
| 008 | Python for the service, Java for the demo | Speed where it matters; Java where the audience is |
| 009 | Reconciler sweep | Missed webhooks delay a review instead of losing it |
| 010 | All infrastructure in Terraform, applied only from CI | Reproducible, reviewable, auditable; plan output is the change record |
| 011 | Managed identities + OIDC, no stored credentials | Nothing to leak; each component gets only the access it needs |
| 012 | Service Bus Standard by default, Premium behind a flag | Private endpoints aren't worth Premium pricing for one user; a bank would flip the flag |
| 013 | Layered AI governance, with SR 26-2 as the model-risk reference | GenAI creates model, tech, data, vendor and operational risk at once; SR 26-2 excludes GenAI, so it informs the model-risk part without a compliance claim |
| 014 | No public tunnels in development: signed fixture replay + sandbox org + Azure dev environment | A tunnel opens inbound internet access to a developer machine, which a bank would block; only inbound traffic needs one, so replay inbound and keep outbound real |
| 015 | Option C: intake in Azure, worker on the laptop **pulling** from Service Bus; tickets carry IDs only | Gets live webhooks without any inbound path to the laptop, keeps code on a local model, and costs pennies. ID-only tickets mean a queue write can't inject a prompt |

---

## 18. Prior art and why I still built this

Off-the-shelf options exist, including Anthropic's official `claude-code-action` (a workflow-based reviewer that responds to `@claude` mentions or runs on PR events) and Anthropic's managed Code Review. For a team that just wants AI reviews, those are the faster choice.

This project is about the layer around the model, which those tools aren't built to show:
- **Account-wide app architecture** instead of a per-repo workflow
- **Model-agnostic routing**, including a fully local option for sensitive code
- **Pre-model redaction** with a logged record of what was removed
- **Append-only audit trail** and **auto-generated change records** for regulated SDLC
- **An eval harness** that measures reviewer quality with numbers, not impressions

---

## 19. How it scales to an enterprise

The same design at 10,000 engineers changes in degree, not in kind:

- **Workers** scale out on queue depth; partition queues by org or business unit
- **Gateway** adds per-team quotas and chargeback, response caching, and approved-model lists per data classification
- **Networking** moves to private endpoints and VNet integration so traffic stays off the public internet; webhook ingress goes through a WAF that allows only GitHub's published IP ranges
- **Identity** uses Entra ID for the dashboard, with RBAC by team
- **Audit log** streams to the SIEM; retention follows records policy
- **Rule packs** become owned by platform teams, versioned and rolled out gradually
- **Multi-region** active/passive with a provider fallback chain

---

*Built by Joshua Bare. Built with Claude Code; the build process is documented in `docs/building-with-ai.md`.*
