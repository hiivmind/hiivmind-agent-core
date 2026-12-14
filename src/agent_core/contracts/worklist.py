"""A work list: the items a node works through, and how far each has got (design §3.2, WL-2)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, NotRequired, TypedDict, get_args

Status = Literal["pending", "in_progress", "done", "failed", "skipped"]
STATUSES: tuple[str, ...] = get_args(Status)
FINISHED = ("done", "failed", "skipped")


class Item(TypedDict):
    id: str
    content: str
    status: str
    note: NotRequired[str]
    data: NotRequired[dict]


def counts(items: Sequence[Item]) -> dict[str, int]:
    """How many items have each status."""
    return {status: sum(item["status"] == status for item in items) for status in STATUSES}


def lines(items: Sequence[Item]) -> str:
    """The list as the model and a person read it: a heading with how many are finished, then one line per item."""
    if not items:
        return "todo list: empty"
    finished = sum(item["status"] in FINISHED for item in items)
    rows = [f"todo list ({finished} of {len(items)} done):"]
    for item in items:
        note = f" — {item['note']}" if "note" in item and item["note"] else ""
        rows.append(f"[{item['status'].replace('_', ' ')}] {item['id']}: {item['content']}{note}")
    return "\n".join(rows)
