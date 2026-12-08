"""Records in structured documents: keyed collections a tool reads and changes, the domain's types as the schema.

A `DocumentStore` is the documents saved together. Its `load` returns each document's value (a dataclass or a
mapping), its `save` writes the changed ones, and its `rules` are the domain's checks, run only by `validate`.
A collection is named `<document>.<path>` and a record in it by its key: a field or a tuple of fields of the record
in a list, the mapping key in a mapping. Records are built and read through a codec, the type's own by default.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
        if isinstance(key, (list, tuple)) and len(key) == len(fields):
            return tuple(key)
    elif isinstance(key, str):
        return key
    raise ValueError(f"{name}: a key is {', '.join(fields) or 'a string'}")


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
        keyed.append((data[fields[0]] if len(fields) == 1 else tuple(data[f] for f in fields), record))
    return keyed
