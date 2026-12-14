"""The event hub: every unit of the harness emits into it, and `harness.events.record()` reads it back (F15)."""

from collections.abc import Callable

from agent_core.contracts.events import Event


class EventHub:
    """An `EventSink` that keeps each event of the harness in the order it was emitted, and gives it to each listener."""

    def __init__(self) -> None:
        self._events: list[Event] = []
        self._listeners: list[Callable[[Event], None]] = []

    def emit(self, event: Event) -> None:
        self._events.append(event)
        for listener in self._listeners:
            listener(event)

    def listen(self, callback: Callable[[Event], None]) -> None:
        """Each event emitted from now on is also given to `callback`, as it is emitted."""
        self._listeners.append(callback)

    def record(self) -> tuple[Event, ...]:
        return tuple(self._events)
