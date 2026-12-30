from __future__ import annotations

from collections.abc import Callable


class ExecutionFenceLost(RuntimeError):
    """Raised when a handler no longer owns the right to initiate a tool action."""


class ExecutionCancelled(ExecutionFenceLost):
    """Raised when an owner cancellation request reaches a cooperative boundary."""


class ExecutionTimedOut(ExecutionFenceLost):
    """Raised when a cooperative execution exceeds its configured time budget."""


ExecutionFence = Callable[[], None]
