"""Records in structured documents: a toy store of two documents, held in memory by the test."""

import ast
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import agent_tools.records as records
from agent_tools.records import Collection, Document, DocumentStore

ROOT = Path("/the-store")


@dataclass(frozen=True)
class Book:
    isbn: str
    title: str
    year: int = 0
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Link:
    from_id: str
    kind: str
    to_id: str
    note: str = ""


@dataclass(frozen=True)
class Shelf:
    books: tuple[Book, ...] | None = None
    links: tuple[Link, ...] = ()


@dataclass(frozen=True)
class Genre:
    label: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Catalogue:
    genres: dict[str, Genre] | None = None


@dataclass
class Disk:
    """The documents as the store's load and save see them."""

    documents: dict = field(default_factory=dict)
    saves: list = field(default_factory=list)

    def load(self, root):
        return dict(self.documents)

    def save(self, root, changed):
        self.saves.append(changed)
        self.documents.update(changed)
        return tuple(sorted(changed))


def shelf():
    return Shelf(
        books=(Book("111", "Dune", 1965, ("sf",)), Book("222", "Emma", 1815)),
        links=(Link("111", "sequel", "222"),),
    )


def catalogue():
    return Catalogue(genres={"sf": Genre("Science fiction"), "classic": Genre("Classics")})


def store(disk, **collections):
    return DocumentStore(
        documents=(
            Document("shelf", (
                Collection("books", Book, key="isbn", **collections.get("books", {})),
                Collection("links", Link, key=("from_id", "kind", "to_id")),
            )),
            Document("catalogue", (Collection("genres", Genre, shape="map"),)),
        ),
        load=disk.load,
        save=disk.save,
        rules=collections.get("rules", lambda root: []),
    )


@pytest.fixture
def disk():
    return Disk({"shelf": shelf(), "catalogue": catalogue()})


def test_get_finds_a_record_by_its_key(disk):
    assert store(disk).get(ROOT, "shelf.books", "111") == {"isbn": "111", "title": "Dune", "year": 1965, "tags": ("sf",)}


def test_get_answers_none_for_an_absent_key(disk):
    assert store(disk).get(ROOT, "shelf.books", "999") is None


def test_get_finds_a_record_by_a_compound_key_given_as_a_list(disk):
    by_list = store(disk).get(ROOT, "shelf.links", ["111", "sequel", "222"])
    assert by_list == {"from_id": "111", "kind": "sequel", "to_id": "222", "note": ""}
    assert by_list == store(disk).get(ROOT, "shelf.links", ("111", "sequel", "222"))


def test_a_compound_key_with_the_wrong_number_of_parts_is_named(disk):
    with pytest.raises(ValueError, match="shelf.links: a key is from_id, kind, to_id"):
        store(disk).get(ROOT, "shelf.links", ["111", "sequel"])


def test_a_map_collection_is_keyed_by_its_mapping_key(disk):
    assert store(disk).get(ROOT, "catalogue.genres", "sf") == {"label": "Science fiction", "tags": ()}
    assert [key for key, _ in store(disk).list(ROOT, "catalogue.genres")] == ["sf", "classic"]


def test_a_collection_absent_from_its_document_lists_nothing():
    disk = Disk({"shelf": Shelf(books=None), "catalogue": Catalogue(genres=None)})
    assert store(disk).list(ROOT, "shelf.books") == []
    assert store(disk).get(ROOT, "catalogue.genres", "sf") is None


def test_list_returns_records_in_file_order(disk):
    listed = store(disk).list(ROOT, "shelf.links")
    assert listed == [(("111", "sequel", "222"), {"from_id": "111", "kind": "sequel", "to_id": "222", "note": ""})]
    assert [key for key, _ in store(disk).list(ROOT, "shelf.books")] == ["111", "222"]


def test_documents_may_be_mappings():
    disk = Disk({"shelf": {"books": (Book("111", "Dune"),)}, "catalogue": {}})
    assert store(disk).get(ROOT, "shelf.books", "111") == {"isbn": "111", "title": "Dune", "year": 0, "tags": ()}
    assert store(disk).list(ROOT, "catalogue.genres") == []


def test_an_unknown_collection_is_named(disk):
    with pytest.raises(KeyError, match="no collection shelf.nope"):
        store(disk).get(ROOT, "shelf.nope", "111")


def test_the_module_imports_nothing_from_agent_core():
    tree = ast.parse(Path(records.__file__).read_text())
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not [name for name in imported if name.split(".")[0] == "agent_core"]
