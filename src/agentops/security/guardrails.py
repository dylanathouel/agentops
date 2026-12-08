"""Input guardrails applied before any tool runs.

Field-level rules (max lengths, ID formats, enums) live in the Pydantic input
models (mcp_server/schemas.py). This module adds the checks that apply to every
tool, whatever its schema.
"""

import json
import re
from typing import Any

# Hard cap on the size of a tool call's arguments, checked before parsing them.
MAX_ARGUMENTS_BYTES = 8_000

# ASCII control characters except tab and newline: they have no business in a
# ticket or a search query and can be used to hide content from humans.
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class GuardrailViolation(ValueError):
    pass


def check_arguments(arguments: dict[str, Any]) -> None:
    size = len(json.dumps(arguments, default=str).encode())
    if size > MAX_ARGUMENTS_BYTES:
        raise GuardrailViolation(f"arguments too large: {size} bytes (max {MAX_ARGUMENTS_BYTES})")
    for key, value in arguments.items():
        if isinstance(value, str) and CONTROL_CHARS.search(value):
            raise GuardrailViolation(f"argument '{key}' contains control characters")
