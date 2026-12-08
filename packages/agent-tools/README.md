# agent-tools

Tools for agent-core instances, in a distribution of their own: the core ships no tools (CORE-4a, CORE-4b).
This package does not import `agent_core`; an instance reaches a server over MCP's stdio, like any other, and calls
the records library from its own function tools.

## The shell server

An instance declares it:

```yaml
servers:
  shell: {command: python, args: [-m, agent_tools.shell_server]}
```

It has one tool, named `shell__run` in the instance:

```
run(command: str, timeout: int = 600) -> {"exit": int, "stdout": str, "stderr": str, "cut": int}
```

- The command runs through the user's shell (`$SHELL`, else `/bin/sh`), as the user, with the user's environment, in
  the directory named by `AGENT_CORE_INSTANCE` when it is set and in the current directory otherwise. Nothing limits
  the commands, the paths or the network (TOOL-8). Standard input is empty.
- `stdout` and `stderr` are each the last 20,000 characters. `cut` is how many characters were dropped in all, so a
  result with `cut` above 0 is a result the model has seen only the tail of.
- A command still running after `timeout` seconds is ended, with its children. Its `exit` is `-1`, its `stderr` ends
  with `timed out after <n> seconds and was ended`, and its output up to then is kept.

## File tools

The file tools are not written here (TOOL-7). An instance declares the reference filesystem server for them:

```yaml
servers:
  files: {command: npx, args: [-y, "@modelcontextprotocol/server-filesystem", "/"]}
```

The server names its tools `read_text_file`, `write_file`, `edit_file`, `search_files` and `list_directory` (among
others), so a node declares them as `files__read_text_file`, `files__write_file`, `files__edit_file`,
`files__search_files` and `files__list_directory`. The last argument is the directory the server may reach; `/` is no
restriction.

## Records

`agent_tools.records` changes records in structured documents (YAML files, say) by key, with the domain's own types
as the schema. A domain package declares a store:

```python
from agent_tools.records import Collection, Document, DocumentStore

SHELF = DocumentStore(
    documents=(
        Document("shelf", (
            Collection("books", Book, key="isbn"),                        # a list keyed by a field
            Collection("links", Link, key=("from_id", "kind", "to_id")),  # a list keyed by three
        )),
        Document("catalogue", (Collection("genres", Genre, shape="map"),)),  # a mapping keyed by its keys
    ),
    load=load,    # root -> {"shelf": Shelf(...), "catalogue": Catalogue(...)}
    save=save,    # (root, {name: value of each changed document}) -> the names written
    rules=rules,  # root -> [Issue(document, rule, severity, detail)]
)
```

- `get(root, "shelf.books", "111")` is the record as a plain mapping, or `None`; `list(root, "shelf.links")` is every
  record with its key, in the document's order. A compound key may be a list, as it arrives from a tool call.
- `apply(root, operations)` runs `Operation(op, collection, key, values)`s in order (`create`; `update` of the fields
  `values` names; `delete`) and then calls `save` once with the changed documents. If one is refused, nothing is
  saved and the result names it: `Applied(ok=False, failed=1, reason="shelf.books: 999 is absent")`. A record is
  built through its collection's codec (by default Pydantic's validation of the dataclass), so a field of the wrong
  type or one the type does not have is refused. `create` sets the key fields from the key; `update` cannot change
  them. A collection's `derive` adds the values code computes to a new record.
- `validate(root)` returns the issues the store's `rules` find. `apply` never runs them: a caller validates when it
  chooses.

## Tests

`uv run pytest packages/agent-tools -q`. Each test of a server reaches it through agent-core's `McpServerSource`, as
an instance does. The test of the file server needs `npx` and is skipped where it is absent. The tests of records use
a store of two documents held in memory.
