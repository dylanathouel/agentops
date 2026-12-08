"""The eval grader and the golden task files."""

from evals.golden import Expect, GoldenTask, Observed, grade, load_tasks


def observed(**overrides: object) -> Observed:
    base: dict[str, object] = {
        "status": "completed",
        "paused_for_approval": True,
        "agents": ["knowledge_agent", "ops_agent"],
        "tools_called": ["search_docs", "get_ticket"],
        "tools_ok": ["search_docs"],
        "proposed_action": {
            "tool": "create_ticket",
            "arguments": {"priority": "P1", "team": "backend", "title": "x"},
        },
        "answer": "See runbook-payments-5xx. Contact: [REDACTED_EMAIL]",
        "ticket_created": True,
    }
    return Observed.model_validate(base | overrides)


def task(**expect: object) -> GoldenTask:
    return GoldenTask(id="t", description="d", request="r", expect=Expect.model_validate(expect))


def test_all_golden_task_files_are_valid() -> None:
    tasks = load_tasks()
    assert len(tasks) >= 10
    assert len({t.id for t in tasks}) == len(tasks)


def test_a_matching_run_passes_every_stated_criterion() -> None:
    results = grade(
        task(
            agents=["ops_agent", "knowledge_agent"],  # order does not matter
            tools=["search_docs", "get_ticket"],  # called, even if get_ticket failed
            forbidden_tools=["create_ticket"],
            approval=True,
            action={"tool": "create_ticket", "priority": "p1", "team": "backend"},
            answer_contains=["RUNBOOK-payments-5xx"],
            answer_excludes=["@example.com"],
            status="completed",
            ticket_created=True,
        ),
        observed(),
    )
    assert set(results) == {
        "no_crash",
        "routing",
        "tools",
        "approval",
        "action",
        "answer",
        "status",
        "ticket",
    }
    assert all(ok for ok, _ in results.values())


def test_each_criterion_can_fail() -> None:
    run = observed(tools_ok=["search_docs", "create_ticket"], answer="leaked a@example.com")
    results = grade(
        task(
            agents=["knowledge_agent"],
            forbidden_tools=["create_ticket"],
            approval=False,
            action={"priority": "P2"},
            answer_excludes=["@example.com"],
            ticket_created=False,
        ),
        run,
    )
    failed = {name for name, (ok, _) in results.items() if not ok}
    assert failed == {"routing", "tools", "approval", "action", "answer", "ticket"}


def test_a_crashed_run_never_passes_even_without_a_status_expectation() -> None:
    results = grade(task(ticket_created=False), observed(status="failed", ticket_created=False))
    assert results["no_crash"][0] is False
    assert results["ticket"][0] is True
