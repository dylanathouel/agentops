"""Build real Anthropic SDK exceptions, as the API client would raise them."""

import anthropic
import httpx2

_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    response = httpx2.Response(status, request=_REQUEST)
    return cls(f"HTTP {status}", response=response, body=None)


def rate_limited() -> anthropic.APIStatusError:
    return status_error(anthropic.RateLimitError, 429)


def overloaded() -> anthropic.APIStatusError:
    return status_error(anthropic.OverloadedError, 529)


def bad_request() -> anthropic.APIStatusError:
    return status_error(anthropic.BadRequestError, 400)


def timeout() -> anthropic.APITimeoutError:
    return anthropic.APITimeoutError(request=_REQUEST)
