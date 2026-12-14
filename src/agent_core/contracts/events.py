from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from .values import HarnessReason, Message, ModelResponse, ToolCall
from .worklist import Item


@dataclass(frozen=True)
class RequestPart:
    kind: Literal["instructions", "tools", "hand-over", "conversation"]
    messages: tuple[Message, ...] = ()
    text: str = ""   # tools as their JSON in `text`


@dataclass(frozen=True)
class NodeStarted:
    label: str
    node: str
    parts: tuple[tuple[str, int], ...]
    tools: tuple[str, ...]


@dataclass(frozen=True)
class ModelRequested:
    label: str
    parts: tuple[RequestPart, ...]


@dataclass(frozen=True)
class ModelResponded:
    label: str
    response: ModelResponse


@dataclass(frozen=True)
class ToolReturned:
    label: str
    call: ToolCall
    text: str
    error: bool


@dataclass(frozen=True)
class NodeEnded:
    label: str
    node: str
    exit: str
    reason: HarnessReason | None
    todos: tuple[Item, ...] | None = None   # the node run's todo list as it ended; None if it kept none


@dataclass(frozen=True)
class WorkListChanged:
    """A work list changed (WL-9): emitted by each call that changed it, after the change."""

    label: str
    node: str
    list: str                     # "todo": the node's own list
    counts: dict[str, int]        # how many items have each status, after the change
    changed: tuple[Item, ...]     # the items the call gave, as they now are
    items: tuple[Item, ...]       # the whole list, after the change
    op: str                       # "<thread>/<call id>": the same call, replayed, has the same op


Event = NodeStarted | ModelRequested | ModelResponded | ToolReturned | NodeEnded | WorkListChanged


class EventSink(Protocol):
    def emit(self, event: Event) -> None: ...
