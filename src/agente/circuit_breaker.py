"""Circuit breaker in-memory (three-state) — adaptado do duquexpress.

Protege contra martelar o LLM quando ele está fora: após N falhas consecutivas
a porta abre e `allow()` recusa rápido (sem tocar a rede) por `open_seconds`,
depois testa de novo (HALF_OPEN). threshold<=0 desliga o breaker.

Premissa: instância única por processo (o worker é single-process).
"""

from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field
from typing import Callable


class BreakerState(enum.StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(Exception):
    """Levantada (ou usada como causa) quando a porta está aberta."""


@dataclass
class CircuitBreaker:
    threshold: int
    open_seconds: float
    _clock: Callable[[], float] = field(default=time.monotonic)
    _state: BreakerState = field(default=BreakerState.CLOSED)
    _consecutive_failures: int = 0
    _opened_at: float = 0.0

    @property
    def disabled(self) -> bool:
        return self.threshold <= 0

    @property
    def state(self) -> BreakerState:
        if self._state == BreakerState.OPEN and self._open_expired():
            return BreakerState.HALF_OPEN
        return self._state

    def _open_expired(self) -> bool:
        return (self._clock() - self._opened_at) >= self.open_seconds

    def allow(self) -> bool:
        """True = pode tentar a chamada. False = porta aberta, recusa rápido."""
        if self.disabled:
            return True
        if self._state == BreakerState.OPEN:
            if self._open_expired():
                self._state = BreakerState.HALF_OPEN
                return True
            return False
        return True  # CLOSED ou HALF_OPEN

    def record_success(self) -> None:
        if self.disabled:
            return
        self._consecutive_failures = 0
        self._state = BreakerState.CLOSED

    def record_failure(self) -> None:
        if self.disabled:
            return
        # Falha no teste de HALF_OPEN reabre imediatamente.
        if self._state == BreakerState.HALF_OPEN:
            self._state = BreakerState.OPEN
            self._opened_at = self._clock()
            return
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.threshold:
            self._state = BreakerState.OPEN
            self._opened_at = self._clock()
