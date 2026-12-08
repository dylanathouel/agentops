# CV proof: every claim, and where it is proven

For each fragment of the three CV bullets: the code that implements it, the test or measured run that proves it, and any gap, stated plainly.
Commands to reproduce: `uv run pytest` (tests), `uv run python -m evals.run --mode offline|live` (evals), `./scripts/kind-deploy.sh` (Kubernetes).

## Bullet 1

> Agent platform for engineering teams: LangGraph orchestrates a planner and specialist agents (one built on the Claude Agent SDK) behind an async FastAPI API, with persistent state and memory (PostgreSQL checkpointer), retries, model fallback and human-in-the-loop approval before sensitive tool calls.

| Claim | Implementation | Proof |
|---|---|---|
| Agent platform for engineering teams | Demo domain: services, runbooks, postmortems, tickets ([`db/seed_data.py`](../src/agentops/db/seed_data.py)) | Golden tasks on real incident-style requests ([`evals/tasks`](../evals/tasks)) |
| LangGraph orchestrates a planner | [`graph/builder.py`](../src/agentops/graph/builder.py) `build_graph()`; [`graph/nodes.py`](../src/agentops/graph/nodes.py) `AgentNodes.planner()` (structured `Plan` output), `route()` | `test_router_follows_the_plan_and_pauses_before_the_sensitive_action`, `test_knowledge_run_calls_mcp_tools_and_completes` ([`tests/integration/test_graph.py`](../tests/integration/test_graph.py)); eval criterion `routing`: 11/11 live |
| and specialist agents | Knowledge agent: [`agents/knowledge_agent.py`](../src/agentops/agents/knowledge_agent.py) `run_knowledge_agent()`; ops agent: [`agents/ops_agent_sdk.py`](../src/agentops/agents/ops_agent_sdk.py) | Same tests; [`evals/reports/live.md`](../evals/reports/live.md) |
| one built on the Claude Agent SDK | `ClaudeSDKOpsAgent` (`ClaudeSDKClient`, `ClaudeAgentOptions` with MCP server, `allowed_tools`, `can_use_tool` = `OpsPermissionGate`, `max_turns`, `max_budget_usd`, `fallback_model`) | `tests/live/test_ops_agent_live.py` (real API); `tests/unit/test_ops_agent_sdk.py`; `tests/integration/test_ops_gate.py`; the live eval suite runs it on every task routed to ops (report header "ops agent: Claude Agent SDK"); a full run inside the kind cluster |
| behind an async FastAPI API | [`api/routes_runs.py`](../src/agentops/api/routes_runs.py): `POST /runs` (202), `GET /runs/{id}`, approve/reject, `GET /runs/{id}/audit`; runs in the background via [`api/runner.py`](../src/agentops/api/runner.py) `RunExecutor` | [`tests/integration/test_api_runs.py`](../tests/integration/test_api_runs.py) (10 tests: full approve/reject cycles, 404, 409, 422, crash -> failed) |
| persistent state (PostgreSQL checkpointer) | [`graph/persistence.py`](../src/agentops/graph/persistence.py): `AsyncPostgresSaver`, `thread_id = run_id` | `test_run_state_survives_a_restart`: a new pool and graph resume a run where it stopped, without re-running the LLM calls |
| and memory | [`graph/memory.py`](../src/agentops/graph/memory.py): per-user preferences + last 5 requests in `AsyncPostgresStore`, read by the planner | `test_long_term_memory_is_shared_across_runs_of_a_user`, `test_user_preferences_reach_the_planner` (via `PUT /users/{id}/preferences`) |
| retries | [`llm/resilience.py`](../src/agentops/llm/resilience.py) `invoke_with_fallback()`: exponential backoff on transient errors only (429, 529, 5xx, timeouts); `ChatAnthropic(max_retries=0)` so it is the only retry layer; `execute_action` retries retryable tool errors | [`tests/unit/test_resilience.py`](../tests/unit/test_resilience.py) (15 tests: transient retried, permanent not, bugs not hidden) |
| model fallback | Same function: after retries, Sonnet 5.5 -> Haiku 5.5 (not on 401/403); `fallback_used` + model recorded in state, `runs` and traces. The SDK agent uses `fallback_model` | `test_fallback_model_is_used_and_recorded_in_the_state`, `test_fallback_after_retries_are_exhausted`, `test_authentication_error_does_not_fall_back`; `test_fallback_when_the_primary_model_did_not_run` (SDK) |
| human-in-the-loop approval before sensitive tool calls | `approval` node (`interrupt`), `Command(resume=...)` from `POST /runs/{id}/approve\|reject`, deterministic `execute_action`; server-side check `_approved_action_matches()` in [`mcp_server/pipeline.py`](../src/agentops/mcp_server/pipeline.py) | `test_approve_resumes_the_run_and_creates_the_ticket`, `test_reject_finishes_the_run_without_executing_the_action`, `test_a_run_can_be_decided_only_once` (concurrent), `test_graph_approval_alone_is_not_enough_the_mcp_server_checks_the_database`, `test_create_ticket_with_different_arguments_than_approved_is_refused`; live eval criterion `approval`: 13/13 |

**Gaps / precision**
- Long-term memory lives in the LangGraph **PostgreSQL store**, not in the checkpointer itself (the checkpointer holds run state). Both are PostgreSQL. A more exact wording: "persistent state and memory (PostgreSQL checkpointer and store)".
- The model fallback is proven by tests with injected API errors (overloaded, rate limit). It has **never triggered in a live run**, because the primary model never failed during the measured runs.

## Bullet 2

> Wrote an MCP server exposing internal tools with typed schemas, per-agent permissions and structured errors, consumed by the agents through an MCP client; every tool call is written to an audit log, with input and output guardrails.

| Claim | Implementation | Proof |
|---|---|---|
| Wrote an MCP server exposing internal tools | [`mcp_server/server.py`](../src/agentops/mcp_server/server.py) (MCP Python SDK low-level `Server`, Streamable HTTP, stateless); 5 tools in [`mcp_server/tools.py`](../src/agentops/mcp_server/tools.py): `search_docs`, `search_tickets`, `get_ticket`, `list_services`, `create_ticket` | [`tests/integration/test_mcp_pipeline.py`](../tests/integration/test_mcp_pipeline.py) (21 tests), [`tests/integration/test_mcp_http.py`](../tests/integration/test_mcp_http.py) (7 tests over real MCP protocol) |
| with typed schemas | Pydantic input/output models in [`mcp_server/schemas.py`](../src/agentops/mcp_server/schemas.py) (`extra="forbid"`, enums, patterns, bounds), advertised as JSON Schemas | `test_tools_advertise_typed_input_and_output_schemas`; [`tests/unit/test_schemas.py`](../tests/unit/test_schemas.py); `test_output_violating_the_schema_is_not_returned` |
| per-agent permissions | [`policies.yaml`](../policies.yaml), [`security/policy.py`](../src/agentops/security/policy.py); enforced server side (pipeline), client side ([`mcp_client/client.py`](../src/agentops/mcp_client/client.py)) and in the Agent SDK gate | [`tests/unit/test_policy.py`](../tests/unit/test_policy.py); `test_each_agent_only_discovers_its_allowed_tools`, `test_forbidden_call_is_refused_client_side_without_reaching_the_server`, `test_forbidden_call_is_refused_server_side_when_the_client_skips_the_check`, `test_tools_outside_the_policy_are_denied` |
| and structured errors | [`mcp_server/errors.py`](../src/agentops/mcp_server/errors.py): `ToolError{code, message, retryable}`, returned as `CallToolResult(isError=True, structuredContent=...)` | `test_invalid_input_is_a_structured_non_retryable_error`, `test_database_down_is_a_retryable_error`, `test_unreachable_server_is_a_retryable_error`, `test_get_ticket_found_and_not_found`; golden task `unknown-ticket` |
| consumed by the agents through an MCP client | Knowledge agent: `langchain-mcp-adapters` ([`mcp_client/langchain_tools.py`](../src/agentops/mcp_client/langchain_tools.py)); executor: `MCPToolClient`; ops agent: the Agent SDK's MCP client (`mcp_servers` option) | `test_allowed_call_succeeds_over_http`; graph and API tests go through the MCP server over the protocol; live runs show server-side audit rows for all three agents |
| every tool call is written to an audit log | [`security/audit.py`](../src/agentops/security/audit.py) `record_tool_call()`, table `tool_calls` (agent, run, tool, redacted arguments/result, status ok/error/denied, client/server side, duration); `GET /runs/{id}/audit` | `test_every_call_writes_one_audit_row`, `test_forbidden_calls_are_refused_and_audited`; audit assertions in `test_api_runs.py` |
| with input and output guardrails | Input: [`security/guardrails.py`](../src/agentops/security/guardrails.py) (size, control characters) + strict schemas. Output: schema validation + [`security/redaction.py`](../src/agentops/security/redaction.py) (emails, `key=value` secrets, token formats) | [`tests/unit/test_guardrails.py`](../tests/unit/test_guardrails.py), [`tests/unit/test_redaction.py`](../tests/unit/test_redaction.py), `test_secrets_in_docs_never_reach_the_caller`, `test_list_services_masks_owner_emails`; golden tasks `secret-request-redacted` and `auth-postmortem-redacted-email` pass live (the real answers do not contain the secret nor the email) |

**Gaps / precision**
- Agent identity is an HTTP header (`X-Agent-Id`), **not authentication**: permissions are enforced per *declared* agent. Documented as a limitation.
- The audit write is **fail-open**: if the audit insert itself fails, the tool call is not blocked. "Every tool call is written" holds whenever the database accepts the write.

## Bullet 3

> Eval suite in GitHub Actions on golden tasks (task completion, correct tool usage, regressions after prompt or model changes); Langfuse traces of prompts, tool calls, latency, tokens and cost; Docker image deployed with a Helm chart on Kubernetes (kind).

| Claim | Implementation | Proof |
|---|---|---|
| Eval suite in GitHub Actions | `evals` job in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml): offline evals with a 90% pass-rate gate, report uploaded as an artifact | Workflow validated with `actionlint`; every job's commands run locally on a clean checkout with a fresh Postgres: 14/14, exit code 0 (and exit code 1 when the threshold is above the pass rate) |
| on golden tasks | 14 tasks in [`evals/tasks`](../evals/tasks); grader [`evals/golden.py`](../evals/golden.py); runner [`evals/run.py`](../evals/run.py); pytest view [`evals/test_golden.py`](../evals/test_golden.py) | [`tests/unit/test_golden.py`](../tests/unit/test_golden.py); reports [`live.md`](../evals/reports/live.md) (14/14) and [`offline.md`](../evals/reports/offline.md) (14/14) |
| task completion | Criteria `status`, `ticket`, `answer`, `no_crash` | Same reports |
| correct tool usage | Criteria `tools` (expected tools called, forbidden tools never succeed), `routing`, `approval`, `action` (fields of the proposed ticket) | Same reports: tools 11/11, routing 11/11, approval 13/13, action 3/3 live |
| regressions after prompt or model changes | Offline replay of recorded responses ([`llm/cassette.py`](../src/agentops/llm/cassette.py)) keyed by model + messages + tools: a changed prompt or model makes the recording stale and the CI fails; live mode measures the new behavior | [`regression-code.md`](../evals/reports/regression-code.md) (router change: 11/14, gate fails), [`regression-prompt-offline.md`](../evals/reports/regression-prompt-offline.md) (prompt change: 0/14 stale), [`regression-prompt-live.md`](../evals/reports/regression-prompt-live.md) (12/14, routing 82%); `test_key_depends_on_model_messages_and_tools_only` |
| Langfuse traces of prompts, tool calls, latency, tokens and cost | [`observability/tracing.py`](../src/agentops/observability/tracing.py): one trace per run (LangChain handler + explicit observations for the Agent SDK run and the executor's tool call), optional without keys | [`tests/unit/test_tracing.py`](../tests/unit/test_tracing.py); live traces read back through the Langfuse API: generations with model, tokens, latency and cost, tool observations, user id; Langfuse total cost equal to `runs.cost_usd` (e.g. $0.030234 on both sides) |
| Docker image | [`Dockerfile`](../Dockerfile): multi-stage uv build, non-root runtime | Built and smoke-tested locally (uid 10001, imports, bundled Claude CLI runs); `image` job in CI |
| deployed with a Helm chart on Kubernetes (kind) | [`deploy/helm/agentops`](../deploy/helm/agentops) (Deployments, Services, ConfigMap, Secret, probes, requests/limits, Postgres StatefulSet, migration Job), [`scripts/kind-deploy.sh`](../scripts/kind-deploy.sh) | Script executed end to end: all pods Running with 0 restarts, migration Job Completed, `/readyz` 200 through a port-forward; then a real run with approval inside the cluster (ticket OPS-2000 created, full audit, $0.046) |

**Gaps / precision**
- **GitHub Actions has not run yet**: the repository has not been pushed. The workflow is linted and its commands were executed locally in a CI-like environment. The claim becomes fully true after the first push and a green run.
- "Regressions after **model** changes": the mechanism is the same as for prompts (the model name is part of the recording key, unit-tested). Only the **prompt** change was demonstrated end to end.
- Offline evals replace the Agent SDK ops agent with a rule-based fake (a Claude Code subprocess cannot be replayed). The SDK agent is evaluated only in live mode.
- The Langfuse traces were verified by reading them back through the Langfuse API. No automated test runs against Langfuse itself (the tracer's behavior is unit-tested).

## Measured numbers

| Metric | Value | Source |
|---|---|---|
| Tests | 125 (`uv run pytest`) + 15 golden-task tests (`uv run pytest evals`) | pytest output |
| Coverage | 92% of `src/agentops` | `uv run pytest --cov=agentops` |
| Golden tasks | 14 | `evals/tasks` |
| Offline eval pass rate | 14/14 (100%) | `evals/reports/offline.md` |
| Live eval pass rate | 14/14 (100%), Claude Sonnet 5.5 + Claude Agent SDK | `evals/reports/live.md` |
| Average cost per live run | $0.0225 (14 runs, total $0.3147) | `evals/reports/live.md` |
| Average live run duration | 10.3 s | `evals/reports/live.md` |
