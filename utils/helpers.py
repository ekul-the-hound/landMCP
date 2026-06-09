"""General-purpose utility helpers."""

from __future__ import annotations

import asyncio
import re
from typing import Awaitable, Callable, List, Type, TypeVar

import structlog
from pydantic import BaseModel, ValidationError

logger = structlog.get_logger(__name__)

T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)

_DEFAULT_DELAYS = [1.0, 2.0, 4.0]


async def async_retry(
    func: Callable[[], Awaitable[T]],
    attempts: int = 3,
    delays: List[float] | None = None,
) -> T:
    """Run an async callable with retries and backoff.

    Args:
        func: Zero-arg coroutine factory (e.g. ``lambda: do_thing(x)``).
        attempts: Maximum number of attempts.
        delays: Per-attempt sleep before the *next* try. If shorter than
            ``attempts - 1``, the last delay is reused.
    Returns:
        The awaited result of ``func``.
    Raises:
        The last exception if all attempts fail.
    """
    delays = delays or _DEFAULT_DELAYS
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return await func()
        except Exception as exc:  # noqa: BLE001 - retry is intentionally broad
            last_exc = exc
            if attempt < attempts:
                delay = delays[min(attempt - 1, len(delays) - 1)]
                logger.warning(
                    "async_retry",
                    attempt=attempt,
                    of=attempts,
                    wait=delay,
                    error=str(exc),
                )
                await asyncio.sleep(delay)
            else:
                logger.error("async_retry_exhausted", attempts=attempts)
    assert last_exc is not None
    raise last_exc


def json_serialize(obj: BaseModel) -> str:
    """Serialize a Pydantic model to a JSON string."""
    if not isinstance(obj, BaseModel):
        raise TypeError(f"json_serialize expects a BaseModel, got {type(obj)}")
    return obj.model_dump_json()


def json_deserialize(data: str, model: Type[M]) -> M:
    """Parse a JSON string into a Pydantic model instance.

    Raises:
        ValueError: if the JSON does not validate against ``model``.
    """
    try:
        return model.model_validate_json(data)
    except ValidationError as exc:
        raise ValueError(f"Could not parse into {model.__name__}: {exc}") from exc


def format_currency(amount: float) -> str:
    """Format a number as US currency without decimals (e.g. ``$123,456``)."""
    return f"${amount:,.0f}"


def format_acres(acres: float) -> str:
    """Format an acreage value (e.g. ``12.5 acres`` / ``1 acre``)."""
    # Trim trailing zeros: 12.0 -> "12", 12.5 -> "12.5".
    text = f"{acres:.2f}".rstrip("0").rstrip(".")
    unit = "acre" if acres == 1 else "acres"
    return f"{text} {unit}"


def sanitize_query(query: str) -> str:
    """Strip characters unsafe for URLs/queries, collapse whitespace.

    Keeps letters, digits, spaces, commas, and hyphens; drops the rest.
    """
    cleaned = re.sub(r"[^\w\s,\-]", "", query, flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned
