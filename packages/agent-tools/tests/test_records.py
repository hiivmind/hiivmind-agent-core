"""Records in structured documents: a toy store of two documents, held in memory by the test."""

import ast
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import agent_tools.records as records
from agent_tools.records import Applied, Collection, DataclassCodec, Document, DocumentStore, Issue, Operation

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


def create_book(isbn="333", **values):
    return Operation("create", "shelf.books", isbn, {"title": "Ubik", **values})


def test_create_adds_a_record_and_saves_its_document_once(disk):
    result = store(disk).apply(ROOT, [create_book()])
    assert result == Applied(ok=True, applied=1, changed=("shelf",))
    assert len(disk.saves) == 1
    assert store(disk).get(ROOT, "shelf.books", "333") == {"isbn": "333", "title": "Ubik", "year": 0, "tags": ()}


def test_create_refuses_an_existing_key(disk):
    assert store(disk).apply(ROOT, [create_book("111")]) == Applied(ok=False, failed=0, reason="shelf.books: 111 exists")
    assert disk.saves == []


def test_update_changes_only_the_named_fields(disk):
    store(disk).apply(ROOT, [Operation("update", "shelf.books", "111", {"year": 1966})])
    assert store(disk).get(ROOT, "shelf.books", "111") == {"isbn": "111", "title": "Dune", "year": 1966, "tags": ("sf",)}


def test_update_and_delete_refuse_an_absent_key(disk):
    for op in ("update", "delete"):
        result = store(disk).apply(ROOT, [Operation(op, "shelf.books", "999", {"year": 1} if op == "update" else {})])
        assert result == Applied(ok=False, failed=0, reason="shelf.books: 999 is absent")
    assert disk.saves == []


def test_delete_removes_the_record(disk):
    assert store(disk).apply(ROOT, [Operation("delete", "shelf.links", ["111", "sequel", "222"])]).ok
    assert store(disk).list(ROOT, "shelf.links") == []


def test_a_refusal_writes_nothing_even_after_an_earlier_success(disk):
    result = store(disk).apply(ROOT, [
        Operation("create", "catalogue.genres", "crime", {"label": "Crime"}),
        Operation("update", "shelf.books", "999", {"year": 1}),
    ])
    assert result == Applied(ok=False, failed=1, reason="shelf.books: 999 is absent")
    assert disk.saves == []
    assert store(disk).get(ROOT, "catalogue.genres", "crime") is None


def test_a_later_operation_sees_an_earlier_one_in_the_same_batch(disk):
    result = store(disk).apply(ROOT, [create_book(), Operation("update", "shelf.books", "333", {"year": 1969})])
    assert result.ok
    assert store(disk).get(ROOT, "shelf.books", "333")["year"] == 1969


def test_two_documents_changed_are_saved_in_one_call(disk):
    result = store(disk).apply(ROOT, [create_book(), Operation("create", "catalogue.genres", "crime", {"label": "Crime"})])
    assert result == Applied(ok=True, applied=2, changed=("catalogue", "shelf"))
    assert len(disk.saves) == 1


def test_an_unknown_field_is_refused(disk):
    result = store(disk).apply(ROOT, [Operation("update", "shelf.books", "111", {"colour": "red"})])
    assert result == Applied(ok=False, failed=0, reason="shelf.books 111: unknown field colour")


def test_a_wrong_type_is_refused_with_the_codecs_message(disk):
    result = store(disk).apply(ROOT, [Operation("update", "shelf.books", "111", {"year": "late"})])
    assert not result.ok and result.reason.startswith("shelf.books 111: year: ")


def test_an_update_cannot_change_a_key_field(disk):
    result = store(disk).apply(ROOT, [Operation("update", "shelf.links", ["111", "sequel", "222"], {"kind": "prequel"})])
    assert result == Applied(ok=False, failed=0, reason="shelf.links: kind is part of the key; delete and create instead")


def test_a_create_whose_values_contradict_its_key_is_refused(disk):
    result = store(disk).apply(ROOT, [Operation("create", "shelf.books", "333", {"isbn": "222", "title": "Ubik"})])
    assert result == Applied(ok=False, failed=0, reason="shelf.books: isbn 222 does not match the key 333")


def test_create_sets_the_key_fields_from_the_key(disk):
    store(disk).apply(ROOT, [Operation("create", "shelf.links", ["222", "cites", "111"], {"note": "n"})])
    assert store(disk).get(ROOT, "shelf.links", ["222", "cites", "111"]) == {
        "from_id": "222", "kind": "cites", "to_id": "111", "note": "n"}


def test_derive_fills_values_on_create_only(disk):
    def untitled(values, key, root):
        return {"title": f"Untitled {key}", **values}

    s = store(disk, books={"derive": untitled})
    s.apply(ROOT, [Operation("create", "shelf.books", "333", {})])
    assert s.get(ROOT, "shelf.books", "333")["title"] == "Untitled 333"
    s.apply(ROOT, [Operation("update", "shelf.books", "111", {"year": 1})])
    assert s.get(ROOT, "shelf.books", "111")["title"] == "Dune"


def test_a_derive_that_cannot_derive_refuses(disk):
    def needs_title(values, key, root):
        raise ValueError("title is required")

    result = store(disk, books={"derive": needs_title}).apply(ROOT, [Operation("create", "shelf.books", "333", {})])
    assert result == Applied(ok=False, failed=0, reason="shelf.books 333: title is required")


def test_create_in_an_absent_collection_starts_it():
    disk = Disk({"shelf": Shelf(books=None), "catalogue": Catalogue(genres=None)})
    assert store(disk).apply(ROOT, [create_book(), Operation("create", "catalogue.genres", "sf", {"label": "SF"})]).ok
    assert [key for key, _ in store(disk).list(ROOT, "shelf.books")] == ["333"]
    assert store(disk).get(ROOT, "catalogue.genres", "sf") == {"label": "SF", "tags": ()}


def test_apply_does_not_run_the_rules(disk):
    def broken(root):
        raise AssertionError("apply ran the rules")

    assert store(disk, rules=broken).apply(ROOT, [create_book()]).ok


def test_operations_may_be_mappings(disk):
    result = store(disk).apply(ROOT, [{"op": "delete", "collection": "shelf.books", "key": "222"}])
    assert result == Applied(ok=True, applied=1, changed=("shelf",))


def test_a_malformed_operation_is_refused_not_raised(disk):
    for operation, reason in [
        ({"op": "rename", "collection": "shelf.books", "key": "111"}, "shelf.books: no op rename"),
        ({"op": "delete", "collection": "shelf.nope", "key": "111"}, "no collection shelf.nope"),
        ({"op": "delete", "collection": "shelf.links", "key": "111"}, "shelf.links: a key is from_id, kind, to_id"),
        ({"op": "delete", "key": "111"}, "an operation has op, collection, key and values"),
    ]:
        assert store(disk).apply(ROOT, [operation]) == Applied(ok=False, failed=0, reason=reason)


def test_validate_returns_the_rules_issues(disk):
    found = [Issue("shelf", "has-title", "error", "222 has no title"), Issue("catalogue", "used", "warning", "crime is unused")]
    assert store(disk, rules=lambda root: found).validate(ROOT) == found


@dataclass(frozen=True)
class Tag:
    name: str | None = None
    note: str = ""


class Sparse(DataclassCodec):
    """A codec that leaves out the fields that are None, as a YAML document's writer may."""

    def to_data(self, record):
        return {k: v for k, v in super().to_data(record).items() if v is not None}


def test_a_record_without_its_key_field_is_listed_under_none():
    s = DocumentStore((Document("d", (Collection("tags", Tag, key="name", codec=Sparse(Tag)),)),),
                      load=lambda root: {"d": {"tags": (Tag(None, "x"), Tag("a"))}}, save=Disk().save)
    assert s.list(ROOT, "d.tags") == [(None, {"note": "x"}), ("a", {"name": "a", "note": ""})]


def test_a_refused_batch_leaves_the_loaded_documents_as_they_were():
    held = {"shelf": shelf(), "catalogue": catalogue()}
    s = DocumentStore(store(Disk()).documents, load=lambda root: held, save=Disk().save)
    s.apply(ROOT, [Operation("create", "catalogue.genres", "crime", {"label": "Crime"}),
                   Operation("update", "shelf.books", "999", {"year": 1})])
    assert held == {"shelf": shelf(), "catalogue": catalogue()}


def test_values_that_are_not_a_mapping_are_refused(disk):
    for values in (42, False, [{"title": "X"}], {1: "x"}):
        result = store(disk).apply(ROOT, [{"op": "update", "collection": "shelf.books", "key": "111", "values": values}])
        assert result == Applied(ok=False, failed=0, reason="shelf.books 111: values are a mapping of field names")


def test_a_key_part_that_is_not_a_string_is_refused(disk):
    for key in (["111", "sequel", 7], ["111", None, "222"]):
        result = store(disk).apply(ROOT, [{"op": "create", "collection": "shelf.links", "key": key}])
        assert result == Applied(ok=False, failed=0, reason="shelf.links: a key is from_id, kind, to_id")
    assert store(disk).apply(ROOT, [{"op": "delete", "collection": "shelf.books", "key": 111}]) == Applied(
        ok=False, failed=0, reason="shelf.books: a key is isbn")
