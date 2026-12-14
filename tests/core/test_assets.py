import dataclasses
from importlib.resources import files


def _doc(name):
    return files("agent_core.assets").joinpath(name).read_text()


def test_engine_document_is_self_contained_and_has_its_sections():                         # ENG-1, ENG-4
    text = _doc("ENGINE.md")
    assert "# Engine rules" in text and "## Inside a node" in text and "http" not in text
    assert text.count("<!-- verbs -->") == 1 and text.count("<!-- alone -->") == 1   # rendered from the verbs (CD-3)
    assert "does not change while the run lasts" in text      # the procedure is filled once (TPL-4)
    assert "### What you keep, and where" in text             # the three scopes, by who reads a value (WL-1)


def test_a_jobs_brief_offers_its_five_verbs_and_no_session_section(instance):                # NODE-6a
    from support import FolderSource

    from agent_core.core.brief import make_brief

    text, _, parts = make_brief(
        instance, instance.nodes["plain"], inputs={}, session={}, values={}, settings=None,
        resources=FolderSource(instance.root), tools={},
    )
    assert "## Staying on the task" not in text and "## Routing" not in text and "## Diversions" not in text
    assert "`enter(" not in text and [source for source, _ in parts][:2] == ["engine: rules", "engine: inside a node"]


def test_engine_document_lists_each_instance_slot_and_what_an_absent_one_means():           # ENG-8
    text = _doc("ENGINE.md")
    slots = text[text.index("## Instance slots"):text.index("## Inside a node")]
    for slot in ("TOPOLOGY", "POLICY", "IMPROVISATION", "ROUTING_GUIDE", "CONFIRM"):
        assert f"`{slot}`" in slots
    for optional in ("IMPROVISATION", "ROUTING_GUIDE", "CONFIRM"):
        line = next(row for row in slots.splitlines() if f"`{optional}`" in row)
        assert "absent" in line, optional


# Each form of the legend, by its `###` section in AUTHORING.md, and the words that mark its line in PROCEDURES.md.
FORMS = {
    "CALL": "`CALL <tool>`", "ASK": "`ASK \"<question>\"`", "STATE.set / STATE.get": "`STATE.set <name>`",
    "TODO": "`TODO.set`", "EXIT": "`EXIT <outcome>`", "ask, enter and exit alone": "each go alone",
    "IF … OTHERWISE": "`IF <value> <test>: <action>. OTHERWISE: <action>.`", "DECIDE": "`DECIDE <what>:`",
    "FOR EACH": "`FOR EACH <name> IN <value>", "REPEAT": "`REPEAT steps <a>-<b> UNTIL <test>, AT MOST <n> times",
    "go to step": "`go to step <n>`", "DISPLAY": "`DISPLAY \"<text>\"`", "VALIDATE": "`VALIDATE: <conditions>`",
    "Error tables": "error table's row", "error: results": "begins with `error:`",
    "not given and not set": "`not given` is an input", "Phases": "`## Phase <n>`",
}


def test_procedure_conventions_name_each_convention():                                     # ENG-9a, WL-11
    text = _doc("PROCEDURES.md")
    for form, marker in FORMS.items():
        assert marker in text, form
    assert "The capitalised forms are not tools" in text
    assert "is not given" in text and "is above <n>" in text and "is an error" in text   # the fixed tests of IF


def test_procedures_is_a_legend_of_one_line_per_form():                                    # design §3.1
    text = _doc("PROCEDURES.md")
    bullets = [line for line in text.splitlines() if line.startswith("- ")]
    assert len(bullets) == len(FORMS) - 1   # phases are in the opening paragraph
    assert "```" not in text and len(text.split()) <= 500


def _sections(text: str, heading: str, level: str) -> list[str]:
    part = text[text.index(f"\n{heading}\n"):]
    end = part.find("\n## ", 1)
    return [line.removeprefix(level).strip() for line in part[:end if end != -1 else len(part)].splitlines()
            if line.startswith(level)]


def test_authoring_explains_each_form_of_the_legend():                                     # design §3.1
    assert _sections(_doc("AUTHORING.md"), "## The forms", "### ") == list(FORMS)


def test_no_brief_is_sent_the_authoring_guide(instance):                                  # design §3.1
    from support import FolderSource

    from agent_core.core.brief import make_brief, make_routing_brief

    guide = _doc("AUTHORING.md")
    kept = guide[guide.index("\n## Where a value is kept\n"):]
    lines = [line for line in kept[1:kept.find("\n## ", 1)].splitlines() if len(line) > 30]
    plain = instance.nodes["plain"]
    briefs = [
        make_brief(instance, node, inputs={}, session={}, values={}, settings=None, resources=FolderSource(instance.root), tools={})[0]
        for node in (plain, dataclasses.replace(plain, todo=True))
    ]
    briefs.append(make_routing_brief(instance, None)[0])
    assert lines and not any(line in text for line in lines for text in briefs)


def test_reads_not_given_is_gone():                                                        # backlog 56
    assert all('reads "not given"' not in _doc(name) for name in ("ENGINE.md", "PROCEDURES.md"))


def test_no_engine_document_calls_a_node_a_skill():                                          # LNG-1
    engine, procedures = _doc("ENGINE.md"), _doc("PROCEDURES.md")
    assert "skill" not in (engine + procedures).lower() and "fragment" not in procedures.lower()
