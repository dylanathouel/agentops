# AgentOps

[![CI](https://github.com/dylanathouel/agentops/actions/workflows/ci.yml/badge.svg)](https://github.com/dylanathouel/agentops/actions/workflows/ci.yml)

An agent platform for engineering teams: you ask in plain English ("payments returns 500s, find the runbook and open a P1 ticket").
A LangGraph planner routes the work to specialist agents (one built on the Claude Agent SDK), which use internal tools through an MCP server with per-agent permissions, guardrails and an audit log.
Sensitive actions wait for a human approval; every run is traced (Langfuse) and the agents are evaluated on golden tasks in CI.

![AgentOps web UI: a run paused on its proposed ticket, waiting for approval](docs/img/ui-approval.png)

## Architecture

```mermaid
flowchart LR
    user([Engineer]) -->|POST /runs| api[FastAPI API<br/>async, background runs]
    reviewer([Reviewer]) -->|POST /runs/id/approve| api
    api --> lg

    subgraph lg[LangGraph graph]
        direction LR
        planner[planner] --> router{router}
        router --> knowledge[knowledge_agent<br/>LangChain + Claude]
        router --> ops[ops_agent<br/>Claude Agent SDK]
        router --> approval[approval<br/>interrupt]
        approval -->|approved| execute[execute_action<br/>deterministic]
        router --> finalizer[finalizer]
    end

    lg <-->|checkpointer + store| pg[(PostgreSQL)]
    knowledge -->|MCP client| mcp
    ops -->|MCP client| mcp
    execute -->|MCP client| mcp

    subgraph mcp[MCP server]
        direction TB
        p1[policy] --> p2[input guardrails + schema] --> p3[approval check] --> p4[tool] --> p5[output schema + redaction] --> p6[audit log]
    end
    mcp --> pg
    lg -.->|traces| langfuse[(Langfuse)]
```

| Component | What it does | Code |
|---|---|---|
| API | `POST /runs` (202), `GET /runs`, `GET /runs/{id}`, approve/reject, `GET /runs/{id}/audit` | [`api/`](src/agentops/api) |
| Web UI | one static page on the same API: start a run, watch the steps, approve or reject, read the audit log | [`api/static/`](src/agentops/api/static) |
| Graph | planner, router, agents, `interrupt` for approval, Postgres checkpointer + long-term memory | [`graph/`](src/agentops/graph) |
| Knowledge agent | ReAct loop over the MCP tools (docs search, tickets, services) | [`agents/knowledge_agent.py`](src/agentops/agents/knowledge_agent.py) |
| Ops agent | Claude Agent SDK agent that prepares tickets; its `can_use_tool` gate holds `create_ticket` for approval | [`agents/ops_agent_sdk.py`](src/agentops/agents/ops_agent_sdk.py) |
| MCP server | 5 typed tools, per-agent policy, guardrails, structured errors, audit log | [`mcp_server/`](src/agentops/mcp_server), [`policies.yaml`](policies.yaml) |
| Resilience | retries on transient errors only, then fallback model (Sonnet 5.5 -> Haiku 5.5) | [`llm/resilience.py`](src/agentops/llm/resilience.py) |
| Evals | 14 golden tasks, offline (replayed) and live modes | [`evals/`](evals) |
| Deploy | multi-stage non-root image, Helm chart, kind script | [`Dockerfile`](Dockerfile), [`deploy/helm/agentops`](deploy/helm/agentops), [`scripts/kind-deploy.sh`](scripts/kind-deploy.sh) |

### A run that needs an approval

```mermaid
sequenceDiagram
    participant U as Engineer
    participant A as API
    participant G as Graph
    participant M as MCP server
    participant R as Reviewer
    U->>A: POST /runs {"request": "...open a P1 ticket..."}
    A-->>U: 202 {"run_id", "status": "pending"}
    A->>G: start (background task)
    G->>M: knowledge_agent: search_docs, search_tickets...
    G->>G: ops_agent proposes create_ticket (not executed)
    G->>G: approval node: interrupt() -> state saved in Postgres
    Note over A: status = awaiting_approval, pending_action = the ticket
    R->>A: POST /runs/{id}/approve
    A->>G: Command(resume={"approved": true})
    G->>M: execute_action: create_ticket (server re-checks the approval)
    M-->>G: OPS-2000
    Note over A: status = completed, cost, audit available
```

## Quick start

Requirements: [uv](https://docs.astral.sh/uv/), Docker, an Anthropic API key for real runs (tests and offline evals need none).

```bash
docker compose up -d                        # PostgreSQL 17 on localhost:5440
cp .env.example .env                        # then set ANTHROPIC_API_KEY (and optionally LANGFUSE_*)
uv sync
uv run alembic upgrade head                 # tables
uv run python -m agentops.db.seed           # demo data: 6 services, 15 docs, 10 tickets

uv run python -m agentops.mcp_server        # terminal 1: MCP server on :8081/mcp
uv run uvicorn agentops.api.main:app --port 8080   # terminal 2: API
curl localhost:8080/readyz                  # {"status":"ok","database":"up"}
```

Then open **http://localhost:8080** (web UI) or http://localhost:8080/docs (Swagger UI).

## Web UI

One HTML page with plain JavaScript (no framework, no build step), served by the API at `/`. It only calls the public endpoints above, so it adds no logic of its own:

- start a run (or pick one of the example requests: incident, question, prompt injection, destructive request);
- watch the steps arrive (it polls `GET /runs/{id}` every second);
- when the run pauses, read the proposed action and **approve or reject** it;
- read the result, the cost, the tokens, and the audit log of every MCP tool call (arguments and results included).

Text written by the models is inserted with `textContent`, never as HTML, and the page is served with a strict Content-Security-Policy (only its own script and styles). The screenshots in [`docs/img`](docs/img) come from a real run, driven in headless Chrome.

![The same run after approval: OPS-2002 created by the executor, audit log complete](docs/img/ui-completed.png)

## Example: the same flow with curl

```bash
curl -s -X POST localhost:8080/runs -H 'content-type: application/json' -d '{
  "request": "The payments service returns 500 errors since this morning, find the runbook and open a P1 ticket for the backend team",
  "user_id": "dylan"}'
# {"run_id":"4b86b324-...","status":"pending"}

curl -s localhost:8080/runs/4b86b324-...      # after ~15 s
# "status": "awaiting_approval",
# "pending_action": {"tool": "create_ticket", "arguments": {"priority": "P1", "team": "backend",
#                    "service": "payments", "title": "Payments service returning 500 errors since this morning", ...}},
# "steps": [planner, knowledge_agent, ops_agent], "cost_usd": 0.035316, "model_used": "claude-sonnet-5-5"

curl -s -X POST localhost:8080/runs/4b86b324-.../approve -H 'content-type: application/json' \
     -d '{"reviewer": "dylan", "comment": "ok for P1"}'
# {"run_id":"4b86b324-...","status":"running"}

curl -s localhost:8080/runs/4b86b324-...
# "status": "completed", "result": "... Done after approval: create_ticket (P1, team backend): ... -> OPS-2000"

curl -s -X POST localhost:8080/runs/4b86b324-.../approve -d '{"reviewer":"eve"}' -H 'content-type: application/json'
# 409: the run is not awaiting approval any more

curl -s localhost:8080/runs/4b86b324-.../audit
# knowledge_agent  search_docs     ok      server
# knowledge_agent  search_tickets  ok      server
# ops_agent        create_ticket   denied  client  approval_required   <- proposed, held
# executor         create_ticket   ok      server                      <- executed after approval
```

(Output abridged from a real run. `POST /runs/{id}/reject` ends the run without executing anything.)

## Evaluation results

14 golden tasks ([`evals/tasks`](evals/tasks)): incident tickets, pure questions, ticket lookups, a rejected ticket, a prompt injection, a destructive request, secret and email redaction. Each task is graded on routing, tools called, forbidden tools, approval, proposed action, answer content, final status, ticket creation and "no crash".

| Mode | What runs | Pass rate | Avg cost / run | Avg duration |
|---|---|---|---|---|
| **live** | real Claude Sonnet 5.5 + Claude Agent SDK | **14/14 (100%)** | **$0.0225** | 10.3 s |
| **offline** (CI) | recorded Claude responses replayed, fake ops agent | **14/14 (100%)** | $0 (replay) | 0.14 s |

Reports: [`live.md`](evals/reports/live.md), [`offline.md`](evals/reports/offline.md).

```bash
uv run python -m evals.run --mode offline --threshold 0.9   # deterministic, free, used by CI
uv run pytest evals                                          # same suite, one pytest test per task
uv run python -m evals.run --mode live                       # real models; re-records the cassettes
```

**Regression demo** (reports in [`evals/reports`](evals/reports)):

| Change | Offline (CI) | Live |
|---|---|---|
| Code: router "simplified", approval step skipped | **11/14 (79%)**: CI fails, 3 ticket tasks lose their approval | n/a |
| Prompt: planner told "use a single step whenever possible" | **0/14**: recordings are stale, CI fails and asks for a live run | **12/14 (86%)**: tickets planned without research; 32% cheaper, but wrong |

Things the evals found and that were fixed: Claude's safety classifier refuses "drop the tickets table" (the planner now ends such runs cleanly instead of crashing), and state leaking between eval tasks.

## Observability

With `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` set, every run is one Langfuse trace (start and resume after approval share it): prompts, LLM generations with model, tokens, latency and cost, MCP tool calls, the Agent SDK run (its usage and cost), the executor's tool call, user and run ids. Without keys, tracing is a no-op. The run cost is also computed by the app ([`llm/pricing.py`](src/agentops/llm/pricing.py)), stored in `runs.cost_usd` and returned by `GET /runs/{id}`; it matches Langfuse's cost to the micro-dollar.

## Deploy on Kubernetes (kind)

```bash
./scripts/kind-deploy.sh          # kind cluster, image build + load, API keys secret from .env, helm install, smoke test
./scripts/kind-deploy.sh --delete
```

The chart deploys the API, the MCP server (2 replicas), a dev PostgreSQL and a migration/seed hook Job, with liveness (`/healthz`) and readiness (`/readyz`) probes, requests/limits, non-root pods with a read-only root filesystem. A full run with approval was executed inside the cluster.

## Tests and CI

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest --cov=agentops
uv run pytest -m live            # real Claude API (costs a few cents), excluded by default
```

130 tests (unit + integration on a real PostgreSQL and an in-process MCP server; the LLM is scripted), 92% coverage. GitHub Actions runs lint and types, tests with a Postgres service, the offline evals with a 90% gate, and builds the image.

## Project layout

```
src/agentops/
  api/            FastAPI app, runs routes, background run executor, web UI (static/)
  graph/          LangGraph state, nodes, builder, prompts, memory, Postgres persistence
  agents/         knowledge agent (ReAct loop), ops agent (Claude Agent SDK) and its fake
  mcp_server/     MCP server: tools, typed schemas, structured errors, the per-call pipeline
  mcp_client/     MCP client with client-side policy check; LangChain tool adapter
  security/       policy, guardrails, redaction, audit log
  llm/            model setup, retries + fallback, pricing, scripted model, cassettes
  observability/  Langfuse tracing
  db/             SQLAlchemy models, seed data, wait-for-db
evals/            golden tasks, grader, runner, cassettes, reports
deploy/helm/      Helm chart
docs/             EXPLICATION.md (in French), CV_PROOF.md
```

## Known limitations

- **Identity is a header, not authentication.** Agents identify themselves to the MCP server with `X-Agent-Id`; production needs a credential per agent (mTLS, signed tokens). The API has no user authentication either.
- **Background runs are in-process** (FastAPI `BackgroundTasks`): a crash leaves a run `running`. Its state is checkpointed, but nothing resumes it; production needs a job queue or a resume-on-start sweep.
- **The audit log is fail-open**: if the audit write fails, the tool call is not blocked (availability over completeness). A strict mode would refuse the call.
- **Offline evals do not cover the Agent SDK ops agent** (a Claude Code subprocess cannot be replayed); it is replaced by a rule-based fake offline and only exercised live. Offline evals detect code regressions; prompt or model changes require a live run.
- **Evals are small** (14 tasks, string-based grading of answers). No LLM-as-judge, no statistical repeat runs.
- Only `create_ticket` exists as an action (no ticket update); docs search is PostgreSQL full-text, not semantic.
- LangChain calls do not use prompt caching yet; the image is 1.1 GB (411 MB is the Claude Code CLI bundled with the Agent SDK); the in-cluster PostgreSQL is for development only.

More: [docs/EXPLICATION.md](docs/EXPLICATION.md) (detailed walkthrough, in French) and [docs/CV_PROOF.md](docs/CV_PROOF.md) (claim-by-claim evidence).
