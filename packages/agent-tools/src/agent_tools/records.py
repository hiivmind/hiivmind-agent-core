"""Records in structured documents: keyed collections a tool reads and changes, the domain's types as the schema.

A `DocumentStore` is the documents saved together. Its `load` returns each document's value (a dataclass or a
mapping), its `save` writes the changed ones, and its `rules` are the domain's checks, run only by `validate`.
A collection is named `<document>.<path>` and a record in it by its key: a field or a tuple of fields of the record
in a list, the mapping key in a mapping. Records are built and read through a codec, the type's own by default.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import TypeAdapter, ValidationError

Key = str | tuple[str, ...]


class Codec(Protocol):
    """How a record becomes a plain mapping and back."""

    fields: frozenset[str]  # the keys a writer may name

    def to_data(self, record: Any) -> dict[str, Any]: ...

    def from_data(self, data: dict[str, Any], where: str) -> Any:
        """The record `data` describes; `ValueError` with the reason when it describes none."""


class DataclassCodec:
    """A dataclass's own codec: `dataclasses.asdict` out, Pydantic's validation in."""

    def __init__(self, type: type) -> None:
        self.fields = frozenset(f.name for f in dataclasses.fields(type))
        self._adapter = TypeAdapter(type)

    def to_data(self, record: Any) -> dict[str, Any]:
        return dataclasses.asdict(record)

    def from_data(self, data: dict[str, Any], where: str) -> Any:
        try:
            return self._adapter.validate_python(data)
        except ValidationError as error:
            first = error.errors()[0]
            raise ValueError(f"{'.'.join(str(part) for part in first['loc'])}: {first['msg']}") from None


@dataclass(frozen=True)
class Collection:
    """Records of one type at `path` in a document: a list keyed by `key`'s fields, or a mapping keyed by its keys."""

    path: str
    type: type
    key: str | tuple[str, ...] | None = None
    shape: Literal["list", "map"] = "list"
    codec: Codec = None  # type: ignore[assignment]  # None → DataclassCodec(type)
    derive: Callable[[dict[str, Any], Key, Path], dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        if (self.shape == "list") != (self.key is not None):
            raise ValueError(f"collection {self.path}: a list has a key, a mapping has none")
        if self.codec is None:
            object.__setattr__(self, "codec", DataclassCodec(self.type))

    @property
    def key_fields(self) -> tuple[str, ...]:
        return (self.key,) if isinstance(self.key, str) else (self.key or ())


@dataclass(frozen=True)
class Document:
    name: str
    collections: tuple[Collection, ...]


@dataclass(frozen=True)
class Issue:
    """What one of the store's rules found."""

    document: str
    rule: str
    severity: Literal["error", "warning"]
    detail: str


@dataclass(frozen=True)
class Operation:
    """One change: create a record from `values`, update the fields `values` names, or delete the record."""

    op: Literal["create", "update", "delete"]
    collection: str
    key: Key | list[str]
    values: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Applied:
    """What `apply` did: every operation and the names `save` wrote, or the first refused operation and why."""

    ok: bool
    applied: int = 0
    changed: tuple[str, ...] = ()
    failed: int | None = None
    reason: str | None = None


class _Refused(ValueError):
    """An operation refused, with the reason the caller is told."""


def _no_rules(root: Path) -> list[Issue]:
    return []


@dataclass(frozen=True)
class DocumentStore:
    documents: tuple[Document, ...]
    load: Callable[[Path], dict[str, Any]]
    save: Callable[[Path, dict[str, Any]], tuple[str, ...]]
    rules: Callable[[Path], list[Issue]] = _no_rules

    def get(self, root: Path, collection: str, key: Key | list[str]) -> dict[str, Any] | None:
        """The record at `key` as a plain mapping, or None when the collection has no such key."""
        document, found = self._collection(collection)
        wanted = _key(collection, found, key)
        for each, record in _records(found, _value(self.load(root)[document.name], found.path)):
            if each == wanted:
                return found.codec.to_data(record)
        return None

    def list(self, root: Path, collection: str) -> list[tuple[Key, dict[str, Any]]]:
        """Every record of the collection with its key, in the document's order."""
        document, found = self._collection(collection)
        value = _value(self.load(root)[document.name], found.path)
        return [(key, found.codec.to_data(record)) for key, record in _records(found, value)]

    def apply(self, root: Path, operations: Iterable[Operation | Mapping[str, Any]]) -> Applied:
        """Every operation in order, then one `save` of the changed documents; nothing saved if one is refused."""
        documents = dict(self.load(root))  # the store's own copy: a refused batch leaves what load returned as it was
        changed: set[str] = set()
        count = 0
        for count, raw in enumerate(operations, 1):
            try:
                operation = raw if isinstance(raw, Operation) else _operation(raw)
                try:
                    document, collection = self._collection(operation.collection)
                except KeyError as error:
                    raise _Refused(error.args[0]) from None
                value = documents[document.name]
                new = _change(root, operation, collection, _value(value, collection.path))
            except _Refused as refused:
                return Applied(ok=False, failed=count - 1, reason=str(refused))
            documents[document.name] = _with(value, collection.path, new)
            changed.add(document.name)
        names = self.save(root, {name: documents[name] for name in sorted(changed)}) if changed else ()
        return Applied(ok=True, applied=count, changed=tuple(names))

    def validate(self, root: Path) -> list[Issue]:
        """The issues the domain's rules find; the engine adds none."""
        return list(self.rules(root))

    def _collection(self, name: str) -> tuple[Document, Collection]:
        for document in self.documents:
            for collection in document.collections:
                if f"{document.name}.{collection.path}" == name:
                    return document, collection
        raise KeyError(f"no collection {name}")


def _key(name: str, collection: Collection, key: Key | list[str]) -> Key:
    """`key` as the collection's records carry it: a string, or a tuple as long as the key's fields."""
    fields = collection.key_fields
    if len(fields) > 1:
        if isinstance(key, (list, tuple)) and len(key) == len(fields) and all(isinstance(p, str) for p in key):
            return tuple(key)
    elif isinstance(key, str):
        return key
    raise _Refused(f"{name}: a key is {', '.join(fields) or 'a string'}")


def _value(document: Any, path: str) -> Any:
    return document.get(path) if isinstance(document, Mapping) else getattr(document, path)


def _records(collection: Collection, value: Any) -> list[tuple[Key, Any]]:
    """The collection's records with their keys; a collection that is None has none."""
    if value is None:
        return []
    if collection.shape == "map":
        return list(value.items())
    fields = collection.key_fields
    keyed = []
    for record in value:
        data = collection.codec.to_data(record)
        keyed.append((data.get(fields[0]) if len(fields) == 1 else tuple(data.get(f) for f in fields), record))
    return keyed


def _show(key: Key) -> str:
    return key if isinstance(key, str) else " ".join(key)


def _operation(raw: Mapping[str, Any]) -> Operation:
    try:
        return Operation(**raw)
    except TypeError:
        raise _Refused("an operation has op, collection, key and values") from None


def _change(root: Path, operation: Operation, collection: Collection, current: Any) -> Any:
    """The collection's new value after `operation`; `_Refused` if the operation cannot apply."""
    name, values, codec = operation.collection, operation.values, collection.codec
    if operation.op not in ("create", "update", "delete"):
        raise _Refused(f"{name}: no op {operation.op}")
    key = _key(name, collection, operation.key)
    records = _records(collection, current)
    existing = next((record for each, record in records if each == key), None)
    if operation.op == "create" and existing is not None:
        raise _Refused(f"{name}: {_show(key)} exists")
    if operation.op != "create" and existing is None:
        raise _Refused(f"{name}: {_show(key)} is absent")
    where = f"{name} {_show(key)}"
    if operation.op == "delete":
        return _rebuilt(collection, current, [(each, record) for each, record in records if each != key])
    if values is None:
        values = {}
    if not isinstance(values, Mapping) or not all(isinstance(field, str) for field in values):
        raise _Refused(f"{where}: values are a mapping of field names")
    if unknown := sorted(set(values) - codec.fields):
        raise _Refused(f"{where}: unknown field {', '.join(unknown)}")
    parts = dict(zip(collection.key_fields, (key,) if isinstance(key, str) else key))
    if operation.op == "update":
        data = codec.to_data(existing)
        for each, part in parts.items():
            if each in values and values[each] != part:
                raise _Refused(f"{name}: {each} is part of the key; delete and create instead")
        data.update(values)
    else:
        for each, part in parts.items():
            if each in values and values[each] != part:
                raise _Refused(f"{name}: {each} {values[each]} does not match the key {_show(key)}")
        data = {**values, **parts}
    try:
        if operation.op == "create" and collection.derive is not None:
            data = collection.derive(data, key, root)
        record = codec.from_data(data, where)
    except ValueError as error:
        raise _Refused(f"{where}: {error}") from None
    if existing is None:
        return _rebuilt(collection, current, [*records, (key, record)])
    return _rebuilt(collection, current, [(each, record if each == key else old) for each, old in records])


def _rebuilt(collection: Collection, current: Any, records: list[tuple[Key, Any]]) -> Any:
    if collection.shape == "map":
        return dict(records)
    return [record for _, record in records] if isinstance(current, list) else tuple(r for _, r in records)


def _with(document: Any, path: str, value: Any) -> Any:
    """`document` with its collection at `path` replaced, the document itself unchanged."""
    if isinstance(document, Mapping):
        return {**document, path: value}
    return dataclasses.replace(document, **{path: value})
