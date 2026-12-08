"""Block until the database accepts connections (Kubernetes initContainer).

Usage:  python -m agentops.db.wait_for_db [timeout_seconds]

Without it, the API and the MCP server would crash-loop while Postgres starts
(their startup needs the database), and Kubernetes' growing restart back-off
would slow down every rollout.
"""

import asyncio
import sys
import time

from agentops.config import get_settings
from agentops.db.engine import create_engine, database_is_ready


async def wait(timeout_s: float) -> bool:
    engine = create_engine(get_settings())
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline:
            if await database_is_ready(engine):
                return True
            print("waiting for the database...", flush=True)
            await asyncio.sleep(2)
        return False
    finally:
        await engine.dispose()


def main() -> None:
    timeout_s = float(sys.argv[1]) if len(sys.argv) > 1 else 120.0
    if not asyncio.run(wait(timeout_s)):
        sys.exit(f"database not reachable after {timeout_s:.0f}s")
    print("database is ready")


if __name__ == "__main__":
    main()
