"""Spending cap for model calls (defense in depth behind the Anthropic
workspace spend limit).

Two caps, both checked before every model call:
- a weekly dollar cap (default $1.00), reset each ISO week (Monday, UTC)
- a daily call cap (default 20), to stop runaway loops even on a free local model

Cost is estimated from token counts and per-million-token prices set in .env,
so the price list is config, not code. Local models (Ollama) cost $0.

In-memory: resets when the server restarts. On Azure this state moves to the
audit database so it survives restarts and is shared across replicas.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime


def _week_of(d: date) -> tuple[int, int]:
    year, week, _ = d.isocalendar()
    return year, week


class SpendBudget:
    """Track model spend per week and calls per day; refuse calls past either cap.

    Args:
        weekly_usd: Most estimated dollars allowed per ISO week.
        daily_calls: Most model calls allowed per UTC day.
        today: Returns the current UTC date. Tests pass a fake.
    """

    def __init__(
        self,
        weekly_usd: float,
        daily_calls: int,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        self.weekly_usd = weekly_usd
        self.daily_calls = daily_calls
        self._today = today
        self._day = today()
        self._week = _week_of(self._day)
        self.calls_today = 0
        self.spent_this_week = 0.0

    def _roll_over(self) -> None:
        day = self._today()
        if day != self._day:
            self._day, self.calls_today = day, 0
        if _week_of(day) != self._week:
            self._week, self.spent_this_week = _week_of(day), 0.0

    def allow(self) -> tuple[bool, str]:
        """Check before a model call. Returns (allowed, reason)."""
        self._roll_over()
        if self.spent_this_week >= self.weekly_usd:
            return False, (
                f"weekly spend cap reached (${self.spent_this_week:.4f} of ${self.weekly_usd:.2f})"
            )
        if self.calls_today >= self.daily_calls:
            return False, f"daily call cap reached ({self.daily_calls})"
        return True, "ok"

    def record(self, cost_usd: float) -> None:
        """Count a completed model call and its estimated cost."""
        self._roll_over()
        self.calls_today += 1
        self.spent_this_week += cost_usd


def estimate_cost(
    input_tokens: int, output_tokens: int, input_per_mtok: float, output_per_mtok: float
) -> float:
    """Dollar cost of one call from token counts and per-million-token prices."""
    return (input_tokens * input_per_mtok + output_tokens * output_per_mtok) / 1_000_000
