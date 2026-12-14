## Reading a procedure

A procedure is numbered steps. Do them in order, each once; a step is done again only when `go to step` sends you back to it. The capitalised forms are not tools: call only the tools you are offered. Under `## Phase <n>` headings, do the phases in order and finish each before the next.

- `CALL <tool>`: call it with the arguments the step gives. If the conversation already shows the call and its result, do not call it again.
- `ASK "<question>"`: call `ask` with those words; the reply is the answer. Ask only where a step says so.
- `STATE.set <name>` / `STATE.get <name>`: call `state_set` / `state_get`.
<!-- todo -->
- `TODO.set` / `TODO.add` / `TODO.update`: call `todo` with that `op`. An item's status is `pending`, `in_progress`, `done`, `failed` or `skipped`; one item is in progress at a time.
<!-- /todo -->
- `EXIT <outcome>`: call `exit` with the outputs named; an output recorded earlier need not be given again.
- `ask`, `enter` and `exit` each go alone in a response: finish the other calls and read their results first.
- `IF <value> <test>: <action>. OTHERWISE: <action>.`: check the named value, do not judge it. The tests are `is given`, `is not given`, `is true`, `is false`, `is empty`, `is <literal>`, `is above <n>` and `is an error`.
- `DECIDE <what>:`: choose one of the outcomes listed and do its action; if none fits, do what the step says.
- `FOR EACH <name> IN <value>: steps <a>-<b>`: do those steps once for each item, in order, then go on after step `<b>`. When an item fails and the step gives no rule, go on to the next item.
- `REPEAT steps <a>-<b> UNTIL <test>, AT MOST <n> times; then <action>`: count the times from what the conversation shows.
- `go to step <n>`: carry on from step `<n>`; the steps between are skipped.
- `DISPLAY "<text>"`: say the text as written, once. Its values were filled when the run started; read a value produced during the run from the result that produced it.
- `VALIDATE: <conditions>`: check each; when one fails, do what the step says, or `EXIT` `failed` naming it in `reason`.
- An error table's row: when a call's result or a condition matches it, do what the row says and nothing else.
- A result that begins with `error:` failed. Do not repeat the call unless a step says to retry. Do what the procedure says for it; otherwise `EXIT` `failed` with the error as `reason`.
- `not given` is an input that was not given; `not set` is a fact not recorded. Never make a value up.
