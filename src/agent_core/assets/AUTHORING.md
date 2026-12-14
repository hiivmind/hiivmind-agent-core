# Writing a node's procedure

This guide is for authors of an instance's nodes, and for a lint of procedure text when one is built. No model is sent it. A model running a node gets `PROCEDURES.md` instead: one line per form, saying only what it must do. The pseudocode is meant to explain itself, so the explanation lives here, where it sets the conventions and keeps procedures consistent. The core owns both documents (P10). An instance writes procedures with these forms and does not add forms of its own.

A form's line in `PROCEDURES.md` and its section below change together: a test checks that each line has a section and each section a line.

## The forms

### CALL

Calls a tool the node declares in `allowed-tools`, with the arguments the step gives. A step that names a tool is a call. Write the arguments in the step, so the model has nothing to guess. A step is done once, and the model is told not to call again when the conversation shows the call and its result: that is how a node continued after an interruption does not repeat its work.

```text
3. CALL `tools__shell` with the command `echo updating` followed by the sources.
```

Not this: "Call the shell if needed." A call the step does not name is a judgement the procedure left to the model.

### ASK

Puts a question to the person with the `ask` verb, in the words given. Write the question in full, in quotes, and say what to do with the answer. Ask only where a step says so: a model left to decide when to ask asks too often in a session and stops a job.

```text
2. ASK "Which sources should I update?" When the person answers, STATE.set `sources` to the answer.
```

Not this: `ASK` for an input the node could be given. Declare it as an input and test it with `IF "<its label>" is not given`.

### STATE.set / STATE.get

Records a fact with `state_set` and reads one with `state_get`. Use it for a value something other than the model reads: a check, a tool, a later node, or the record. The name decides where the value goes: an input's name replaces the input, an output's name records the output, any other name is a working value of the node.

```text
5. STATE.set `branch` to `refresh/alpha`.
```

Not this: `STATE.set` a counter, a position, or the node's progress through its items. See *Where a value is kept*.

### TODO

Keeps the node's todo list with the `todo` verb: `TODO.set` replaces the list, `TODO.add` appends items, `TODO.update` changes items by id. A node uses it only with `todo: true` in its front matter, which is what offers the verb and sends the model these lines. Each item has an `id`, a `content` and a status (`pending`, `in_progress`, `done`, `failed` or `skipped`), and may have a `note` and `data`. One item is in progress at a time. Write `TODO.set` where the items become known, and `TODO.update` as each starts and ends.

```text
4. TODO.set: one item for each source chosen in step 3.
5. FOR EACH source IN the todo list: steps 6-8.
8. TODO.update the source to done, failed or skipped, with a note saying why.
```

Not this: a todo list for a node that makes one call. A list earns its place when the node works through items one by one and an interruption would otherwise lose its place.

### EXIT

Finishes the node with one of its declared outcomes and the outputs the step names. An output recorded earlier with `STATE.set` need not be given again. Every path through the procedure ends in an `EXIT`; a reply in plain text does not finish a node.

```text
9. EXIT `done` with outputs `sources_updated` and `branch`.
10. EXIT `failed` with output `reason` saying what went wrong.
```

Not this: an outcome the node does not declare in `exits`, or a `failed` exit with no `reason`.

### ask, enter and exit alone

`ask`, `enter` and `exit` each go alone in a response, because each ends or suspends the model's turn: a call beside one would run against a state that no longer holds. The harness refuses a response that breaks this, and none of its calls runs. Write the calls before an `EXIT` as steps of their own. `ENTER <node>` starts another node and is offered only to a session's routing run, so a node's procedure has no such step.

Not this: "STATE.set `note` and EXIT `done`" as one action. Write two steps, or give `note` at the exit.

### IF … OTHERWISE

Branches on a value the model checks, not judges. Name the value, then use one of the fixed tests: `is given`, `is not given`, `is true`, `is false`, `is empty`, `is <literal>`, `is above <n>`, `is an error`. Write `OTHERWISE` where not holding changes the path; leave it out where the procedure simply goes on.

```text
2. IF the result of step 1: exists is true: go to step 6. OTHERWISE: go on.
3. IF "Label" is not given: ASK "What is the concept called?" and STATE.set `label` to the answer.
```

Not this: `IF the content looks good`. That is a judgement: write a `DECIDE`.

### DECIDE

Asks the model for a judgement among outcomes the procedure lists, each with its action, and says what to do when none fits. Use it for what an answer means, or whether content qualifies.

```text
4. DECIDE what the answer means:
   - stop → EXIT `declined` with output `reason` saying so.
   - change → use what it says.
   - keep → go on.
   If it fits none, ASK again.
```

Not this: a `DECIDE` with no rule for "none fits". The model then invents an outcome.

### FOR EACH

Does a run of steps once for each item, in order. Over the node's work items, iterate the todo list, so the position survives an interruption. Over a value already in hand (a result's items, candidates shown together), iterate the value itself. Say what happens when an item fails; without a rule, the model goes on to the next item.

```text
7. FOR EACH source IN the todo list: steps 8-10.
3. FOR EACH candidate IN the result of step 2: steps 4-5.
```

Not this: a `FOR EACH` that only applies a rule needing no judgement. That is a tool, or a fan-out in the topology (P16).

### REPEAT

Does a run of steps again until a test holds, with a bound and what happens at the bound. The model counts the attempts from the conversation; if a count is lost to compaction it starts again, which is safe, because the bound only exists to stop the loop.

```text
5. REPEAT steps 2-3 UNTIL the label is new, AT MOST 3 times; then EXIT `declined`.
```

Not this: "try again until it works". Every repeat is bounded.

### go to step

Carries on from another step; the steps between are skipped. A step is done twice only when a `go to step` sends the model back to it. Prefer `IF … OTHERWISE` with `go to step` to prose such as "skip ahead".

```text
4. IF the check is an error: go to step 6.
5. EXIT `done`.
6. EXIT `failed` with output `reason`.
```

### DISPLAY

Says a text to the person, as written and once. Its template values (`{{ input.sources }}`, `{{ settings.NAME }}`) are filled when the run starts, so it can show an input or a setting, never a value produced during the run: the model reads that from the result of the call that produced it.

```text
1. DISPLAY "Updating {{ input.sources }} for {{ settings.TARGET_NAME }}."
```

Not this: a value computed during the run inside the template; it is not filled.

### VALIDATE

Checks a list of conditions against the values the node has. Say what to do when one fails; without that, the model exits `failed` naming the condition.

```text
3. VALIDATE: "Sources to update" is given; `branch` is not empty.
   If a condition fails, EXIT `failed` with output `reason` naming it.
```

### Error tables

A table at the end of a procedure, with the columns Error and Behaviour. When a call's result or a condition matches a row, the model does what the row says and nothing else. A situation with no row is handled as any `error:` result.

```text
| Error | Behaviour |
|-------|-----------|
| `error: no such file` | EXIT `failed` with output `reason` set to the error. |
```

### error: results

A result that begins with `error:` is a failed call. The model does not repeat it unless a step says to retry, does what the procedure says for it, and otherwise exits `failed` with the error as `reason`. Write the retry, its bound and its fallback where a call may fail for a reason that passes.

### not given and not set

`not given` is an input that was not given to the node; `not set` is a fact that has not been recorded. Test them with `IF "<its label>" is not given` and `IF <name> is not set`. The model never makes a value up, so a procedure that needs a value it may lack says where to get it.

### Phases

A long procedure may be divided into phases, each a heading `## Phase <n>: <name>` with a line `Outputs:` naming what it produces. The steps are numbered within a phase, and the model finishes one phase before the next. Use phases when the outputs of one part are what the next part reads.

```text
## Phase 2: Update
Outputs: `sources_updated`
1. CALL `tools__shell` with the command `echo updating`.
```

## Checks and judgements

A check is code-like: a value is compared with a test, and two readers get the same answer. A judgement needs the model's reading. Keep them apart, so that a reader of the procedure sees where the model decides.

- An `IF` names the value it tests: an input, by the label the procedure shows it under (`"Sources to update"`, from the line `Sources to update: {{input.sources}}.`), a fact (`branch`), or a field of a numbered step's result (`the result of step 2: exists`). Never "it" or "the result".
- An `IF` uses one of the eight tests. A test outside them is a judgement: write a `DECIDE`.
- A `DECIDE` lists every outcome, each with its action, and says what to do when none fits.
- Write `OTHERWISE` where not holding changes the path.

## Loops

- `FOR EACH` over the node's work items uses the todo list. `FOR EACH` over values in hand does not.
- Every repeat is bounded, and says what happens after the bound.
- A loop whose body needs no judgement is not pseudocode: it is one tool call that does the work, or a fan-out the topology declares (P16).

## Where a value is kept

Who reads a value decides where it is kept.

- **The harness reads it,** or a check, a tool, a later node or the record does: it is a fact. Record it with `STATE.set`, or give it as an output at `EXIT`.
- **The node works through items and must not lose its place:** that is its todo list, kept with `TODO`. The harness shows it to the person, records its last state, and keeps it with the node's checkpoint, but it is never a fact: no later node and no check can read it.
- **Only the model reads it** (a count, a position, a working thought): it is kept nowhere. If the model loses it, it works it out again from the conversation.

Never `STATE.set` a counter or the node's progress: it would sit among the values a check or a tool reads, and neither the person nor the record would see it as progress.

A procedure that says "Keep a list `X`, empty to begin with" mixes two of these. Split it:

- `X`, a declared output, stays the output: the procedure builds it up and gives it at `EXIT`, as before.
- The node's progress over its items becomes a todo list: `todo: true` in the front matter, a `TODO.set` where the items become known, and `TODO.update` as each starts and ends.

For example, `sources/update` keeps `sources_updated` as its output, and its todo list holds the sources chosen in step 4, its hand loop becoming `FOR EACH source IN the todo list`.

### Handing a list on

When one node finds the work and another does it, or when a node may be stopped part-way and carried on later, the list moves between them as a work list.

- **The type.** An output declared `files: {type: work-list, description: …}` is checked at `EXIT` against the item list's shape. An input declared the same way is checked when the node starts: a malformed one fails the node `invalid_input`, before any model call. The procedure shows it as the list's lines (`Files: {{input.files}}.`), as a `todo` result would.
- **The binding.** `todo: {from: files, to: files}` in the worker's front matter does two things:
  - its todo list starts as the input `files`;
  - when the run ends, whatever its outcome, the list is handed on in the output `files`, by code.

  The model never writes the output: a list the model gives is replaced by the harness's. An item still in progress is handed on as `pending`, so the next run starts with it. Either key may be left out: `from` alone starts from an input and hands nothing on; `to` alone starts empty.
- **Carrying on.** A later node, or a later run of the same node, given that output, starts with its finished items already marked. Its procedure works only what is left.

```yaml
# find: finds the work                        # work: does it
outputs:                                       inputs:
  files: {type: work-list}                       files: {type: work-list}
                                               outputs:
                                                 files: {type: work-list}
                                               todo: {from: files, to: files}
```

Not this: an output of `type: array` that the next node's procedure rebuilds into a todo list by hand. The model then copies every item through its context, and a run stopped part-way hands nothing on.

## The boundary

- The model follows the pseudocode; code does not parse it (P1). A form is a convention for the model, not syntax for an interpreter.
- A branch between nodes is the topology's, not a procedure's (P3): a procedure ends with an outcome, and the topology says what runs next.
- Work that needs no judgement is a tool's (P16), and a value a tool computed moves by code, not through the model (P17).
