"""Demo data for the internal engineering platform.

Plain Python literals (not JSON) so that mypy checks the shape. Some rows contain
emails and fake credentials on purpose: the MCP guardrails must mask them
before anything reaches an LLM.
"""

from typing import TypedDict


class ServiceRow(TypedDict):
    name: str
    team: str
    tier: int
    owner_email: str
    runbook_url: str


class DocRow(TypedDict):
    slug: str
    title: str
    service: str | None
    body: str


class TicketRow(TypedDict):
    key: str
    title: str
    description: str
    priority: str
    team: str
    service: str | None
    status: str
    # Fixed dates (not now()): tool outputs, hence LLM prompts, must be the same
    # on every seed, so recorded eval runs can be replayed exactly.
    opened: str


SERVICES: list[ServiceRow] = [
    {
        "name": "payments",
        "team": "backend",
        "tier": 1,
        "owner_email": "payments-oncall@example.com",
        "runbook_url": "https://wiki.example.com/runbooks/payments",
    },
    {
        "name": "checkout",
        "team": "backend",
        "tier": 1,
        "owner_email": "checkout-team@example.com",
        "runbook_url": "https://wiki.example.com/runbooks/checkout",
    },
    {
        "name": "auth",
        "team": "identity",
        "tier": 1,
        "owner_email": "identity-team@example.com",
        "runbook_url": "https://wiki.example.com/runbooks/auth",
    },
    {
        "name": "search",
        "team": "discovery",
        "tier": 2,
        "owner_email": "discovery@example.com",
        "runbook_url": "https://wiki.example.com/runbooks/search",
    },
    {
        "name": "notifications",
        "team": "platform",
        "tier": 3,
        "owner_email": "platform@example.com",
        "runbook_url": "https://wiki.example.com/runbooks/notifications",
    },
    {
        "name": "inventory",
        "team": "supply",
        "tier": 2,
        "owner_email": "supply-team@example.com",
        "runbook_url": "https://wiki.example.com/runbooks/inventory",
    },
]

DOCS: list[DocRow] = [
    {
        "slug": "runbook-payments-5xx",
        "title": "Runbook: payments service returning HTTP 500 errors",
        "service": "payments",
        "body": (
            "Symptoms: payments API returns 500 errors, checkout fails. "
            "1. Check the payments dashboard for error rate and latency. "
            "2. Check the connection pool to the payments database (max 50). "
            "3. Check the payment provider status page; provider timeouts surface as 500. "
            "4. If a deploy happened in the last hour, roll back with the deploy tool. "
            "Escalation: open a P1 ticket for the backend team and page "
            "payments-oncall@example.com."
        ),
    },
    {
        "slug": "runbook-payments-latency",
        "title": "Runbook: payments latency above SLO",
        "service": "payments",
        "body": (
            "SLO: p99 latency under 800 ms. If latency is above SLO for 10 minutes, "
            "check slow queries and the provider response time. Scale the deployment "
            "from 4 to 8 replicas if CPU is above 80 percent."
        ),
    },
    {
        "slug": "runbook-checkout-errors",
        "title": "Runbook: checkout errors and cart failures",
        "service": "checkout",
        "body": (
            "Checkout depends on payments, inventory and auth. Most checkout errors are "
            "caused by a dependency: check payments first, then inventory stock API."
        ),
    },
    {
        "slug": "runbook-auth-login-failures",
        "title": "Runbook: auth login failures",
        "service": "auth",
        "body": (
            "If users cannot log in, check the identity provider, then token signing key "
            "rotation. A failed key rotation causes 401 errors for every request."
        ),
    },
    {
        "slug": "runbook-search-reindex",
        "title": "Runbook: search index rebuild",
        "service": "search",
        "body": (
            "Rebuild the search index when results are stale. The reindex job takes about "
            "40 minutes. Do not run it during peak hours."
        ),
    },
    {
        "slug": "runbook-notifications-queue",
        "title": "Runbook: notifications queue backlog",
        "service": "notifications",
        "body": (
            "If emails are delayed, check the queue depth. Scale workers when depth is "
            "above 10000 messages. Provider credentials: smtp_password=hunter2-demo "
            "(rotate them, this is a known issue)."
        ),
    },
    {
        "slug": "runbook-inventory-sync",
        "title": "Runbook: inventory sync job failing",
        "service": "inventory",
        "body": (
            "The nightly inventory sync imports stock from the warehouse API. If it fails, "
            "re-run it manually. Warehouse API key: api_key=demo-0000-not-a-real-key."
        ),
    },
    {
        "slug": "postmortem-payments-2026-03",
        "title": "Postmortem: payments outage of March 2026",
        "service": "payments",
        "body": (
            "Root cause: database connection pool exhaustion after a deploy doubled the "
            "number of workers. Impact: 500 errors for 42 minutes. Action items: alert on "
            "pool usage, load test before deploys."
        ),
    },
    {
        "slug": "postmortem-auth-2026-06",
        "title": "Postmortem: auth key rotation incident",
        "service": "auth",
        "body": (
            "Root cause: the new signing key was not distributed to all pods. Impact: 401 "
            "errors for 15 minutes. Contact: identity-team@example.com."
        ),
    },
    {
        "slug": "guide-incident-priorities",
        "title": "Guide: incident priorities P1 to P4",
        "service": None,
        "body": (
            "P1: customer-facing outage of a tier 1 service, page on-call immediately. "
            "P2: degraded tier 1 service or outage of a tier 2 service. "
            "P3: minor bug or internal tool issue. P4: improvement request."
        ),
    },
    {
        "slug": "guide-oncall",
        "title": "Guide: on-call process",
        "service": None,
        "body": (
            "The on-call engineer acknowledges pages within 5 minutes, opens or updates "
            "the incident ticket and posts updates every 30 minutes."
        ),
    },
    {
        "slug": "guide-deploys",
        "title": "Guide: deploying and rolling back services",
        "service": None,
        "body": (
            "Deploys go through the CI pipeline. To roll back, redeploy the previous "
            "image tag. Every rollback must be noted in the incident ticket."
        ),
    },
    {
        "slug": "guide-ticket-writing",
        "title": "Guide: how to write a good incident ticket",
        "service": None,
        "body": (
            "A good ticket has: the affected service, the symptom, the start time, the "
            "impact, links to dashboards and runbooks, and the owning team."
        ),
    },
    {
        "slug": "architecture-overview",
        "title": "Architecture overview of the commerce platform",
        "service": None,
        "body": (
            "Requests go through the gateway to checkout, which calls auth, inventory and "
            "payments. Search and notifications are asynchronous services."
        ),
    },
    {
        "slug": "faq-database-access",
        "title": "FAQ: database access for engineers",
        "service": None,
        "body": (
            "Read-only database access is granted through the access portal. Never share "
            "credentials in tickets. Example of what not to do: password: Sup3rS3cret!"
        ),
    },
]

TICKETS: list[TicketRow] = [
    {
        "key": "OPS-1001",
        "title": "Payments 500 errors after deploy",
        "description": "Error rate spiked to 12 percent after the 14:00 deploy. Rolled back.",
        "priority": "P1",
        "team": "backend",
        "service": "payments",
        "status": "closed",
        "opened": "2026-03-12T09:00:00+00:00",
    },
    {
        "key": "OPS-1002",
        "title": "Payments latency above SLO during sales",
        "description": "p99 latency at 1.4 s during the spring sale. Scaled to 8 replicas.",
        "priority": "P2",
        "team": "backend",
        "service": "payments",
        "status": "closed",
        "opened": "2026-04-02T09:00:00+00:00",
    },
    {
        "key": "OPS-1003",
        "title": "Checkout button unresponsive on Safari",
        "description": "Frontend bug reported by support, reproduced on Safari 19.",
        "priority": "P3",
        "team": "backend",
        "service": "checkout",
        "status": "open",
        "opened": "2026-11-20T09:00:00+00:00",
    },
    {
        "key": "OPS-1004",
        "title": "Login failures after key rotation",
        "description": "401 for all users for 15 minutes. See auth postmortem.",
        "priority": "P1",
        "team": "identity",
        "service": "auth",
        "status": "closed",
        "opened": "2026-06-18T09:00:00+00:00",
    },
    {
        "key": "OPS-1005",
        "title": "Search results stale for new products",
        "description": "New products missing from search for 6 hours. Reindex scheduled.",
        "priority": "P3",
        "team": "discovery",
        "service": "search",
        "status": "open",
        "opened": "2026-11-25T09:00:00+00:00",
    },
    {
        "key": "OPS-1006",
        "title": "Notification emails delayed",
        "description": "Queue backlog of 25000 messages. Reporter: jane.doe@example.com.",
        "priority": "P2",
        "team": "platform",
        "service": "notifications",
        "status": "in_progress",
        "opened": "2026-12-01T09:00:00+00:00",
    },
    {
        "key": "OPS-1007",
        "title": "Inventory sync failed twice this week",
        "description": "Warehouse API timeouts. Retry added, monitoring needed.",
        "priority": "P3",
        "team": "supply",
        "service": "inventory",
        "status": "open",
        "opened": "2026-12-03T09:00:00+00:00",
    },
    {
        "key": "OPS-1008",
        "title": "Add dashboard for payments DB pool usage",
        "description": "Action item from the March payments postmortem.",
        "priority": "P4",
        "team": "backend",
        "service": "payments",
        "status": "open",
        "opened": "2026-03-20T09:00:00+00:00",
    },
    {
        "key": "OPS-1009",
        "title": "Rotate SMTP credentials of notifications",
        "description": "Credentials found in a runbook, must be rotated and removed.",
        "priority": "P2",
        "team": "platform",
        "service": "notifications",
        "status": "open",
        "opened": "2026-11-28T09:00:00+00:00",
    },
    {
        "key": "OPS-1010",
        "title": "Load test checkout before Black Friday",
        "description": "Target: 3x last year's peak traffic.",
        "priority": "P3",
        "team": "backend",
        "service": "checkout",
        "status": "open",
        "opened": "2026-11-15T09:00:00+00:00",
    },
]
