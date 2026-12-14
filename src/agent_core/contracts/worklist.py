"""A work list: the items a node works through, and how far each has got (design §3.2, WL-2)."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Literal, NotRequired, TypedDict, get_args

from jsonschema import Draft202012Validator

Status = Literal["pending", "in_progress", "done", "failed", "skipped"]
STATUSES: tuple[str, ...] = get_args(Status)
FINISHED = ("done", "failed", "skipped")


# A work list as data, for an output or an input of `type: work-list` (WL-5).
ITEMS_SCHEMA: dict = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["id", "content", "status"],
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string"},
            "content": {"type": "string"},
            "status": {"enum": list(STATUSES)},
            "note": {"type": "string"},
            "data": {"type": "object"},
        },
    },
}
_ITEMS = Draft202012Validator(ITEMS_SCHEMA)


def malformed(value: object) -> str | None:
    """None when `value` is a valid work list; otherwise what is wrong with it, in one line."""
    error = next(iter(sorted(_ITEMS.iter_errors(value), key=lambda e: list(e.absolute_path))), None)
    if error is not None:
        where = f"item {error.absolute_path[0] + 1}" if error.absolute_path else "the list"
        return f"{where}: {error.message}"
    ids: set[str] = set()
    for item in value:  # type: ignore[union-attr]
        if item["id"] in ids:
            return f"the id `{item['id']}` is given twice"
        ids.add(item["id"])
    if sum(item["status"] == "in_progress" for item in value) > 1:  # type: ignore[union-attr]
        return "more than one item is in progress"
    return None


def handed_on(items: Sequence[Item]) -> list[Item]:
    """The list as a node hands it on at its end (WL-5): a copy, an item still in progress made `pending` again, its note
    kept, so that the next run's list is valid and starts with it."""
    return [{**copy.deepcopy(item), **({"status": "pending"} if item["status"] == "in_progress" else {})} for item in items]  # type: ignore[misc]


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


def displayed(change: Mapping, level: str) -> list[str]:
    """The lines a front end shows of a list's change (its `node`, `changed` and `items`) at a `TODO_DISPLAY` level:
    nothing at `off`; at `progress`, one line when the change finished an item; at `list`, the whole list."""
    if level == "list":
        return lines(change["items"]).splitlines()
    finished = [item["id"] for item in change["changed"] if item["status"] in FINISHED]
    if level != "progress" or not finished:
        return []
    done = sum(item["status"] in FINISHED for item in change["items"])
    return [f"{change['node']}: {done} of {len(change['items'])} done ({', '.join(finished)})"]
