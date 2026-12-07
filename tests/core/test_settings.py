import itertools
import sys
import types
from dataclasses import replace

import pytest
from mountainash_settings import MountainAshBaseSettings, SettingsParameters, get_settings
from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

from agent_core.core.settings import SettingsError, build_recipe, check_params, instance_class, retrieve


def alpha(instance):
    return instance.root / "config" / "alpha.yaml"


def fresh(tmp_path):
    """An empty settings file of this test's own: a recipe holding it is captured afresh (SET-7a)."""
    path = tmp_path / "fresh.yaml"
    path.write_text("{}\n")
    return path


def load(instance, files=(), params=None):
    return retrieve(build_recipe(instance, files, params or {}), instance_class(instance))


class Aliased(MountainAshBaseSettings):
    model_config = SettingsConfigDict(env_prefix="ALIASED_")
    SCRIPTS: str | None = Field(None, validation_alias=AliasChoices("SCRIPTS", "AGENT_CORE_SCRIPTED_SCRIPTS"))


_count = itertools.count()


class Derived(MountainAshBaseSettings):
    model_config = SettingsConfigDict(env_prefix="DERIVED_")
    NAME: str
    BRANCH: str | None = None

    def post_init(self, template_settings_parameters=None, reinitialise=False):
        self.BRANCH = self.init_setting_from_template(f"automated/{{NAME}}-{next(_count)}", self.BRANCH, reinitialise)


def test_missing_required_setting_stops_and_names_the_field(instance):
    with pytest.raises(SettingsError) as e:
        load(instance)
    assert "CORPUS_REPO" in str(e.value) and "base" not in str(e.value)     # the field, not the other values


def test_settings_file_layers_over_the_instances_own(instance):
    s = load(instance, [alpha(instance)])
    assert (s.CORPUS_NAME, s.BRANCH_PREFIX, s.CORPUS_REPO) == ("alpha", "automated/refresh-base", "example/corpus-alpha")


def test_environment_beats_files_and_param_beats_environment(instance, monkeypatch, tmp_path):
    monkeypatch.setenv("SPIKE_CORPUS_REPO", "env/repo")
    assert load(instance, [alpha(instance), fresh(tmp_path)]).CORPUS_REPO == "env/repo"
    assert load(instance, [alpha(instance), fresh(tmp_path)], {"CORPUS_REPO": "cli/repo"}).CORPUS_REPO == "cli/repo"


def test_the_prefix_comes_from_the_class(instance, monkeypatch, tmp_path):            # SET-2
    assert "env_prefix" not in instance.settings
    monkeypatch.setenv("SPIKE_CORPUS_REPO", "env/repo")
    assert load(instance, [alpha(instance), fresh(tmp_path)]).CORPUS_REPO == "env/repo"


def test_an_instance_without_settings_has_no_class(instance):
    assert instance_class(replace(instance, settings=None)) is None


def test_the_error_names_every_missing_field_and_no_value(instance, monkeypatch, tmp_path):
    monkeypatch.setenv("SPIKE_CORPUS_NAME", "secret-name-value")
    monkeypatch.setenv("SPIKE_CORPUS_PATH", "/secret/path/value")
    with pytest.raises(SettingsError) as e:
        load(instance, [fresh(tmp_path)])
    assert "CORPUS_REPO" in str(e.value)
    assert "secret" not in str(e.value) and "CORPUS_NAME" not in str(e.value)


def test_two_instances_each_get_their_own_settings_class_in_any_order(instance, tmp_path):
    def instance_with_class(name):
        root = tmp_path / name
        root.mkdir()
        (root / "settings.py").write_text(
            "from mountainash_settings import MountainAshBaseSettings\n"
            f"class Mine(MountainAshBaseSettings):\n    OWNER: str = {name!r}\n"
        )
        return replace(instance, root=root, settings={"class": "settings.Mine", "files": []})

    a, b = instance_with_class("a"), instance_with_class("b")
    assert [load(i).OWNER for i in (a, b, a)] == ["a", "b", "a"]


def test_loading_settings_leaves_other_modules_and_the_path_alone(instance, monkeypatch):
    before = list(sys.path)
    other = types.ModuleType("settings")
    monkeypatch.setitem(sys.modules, "settings", other)     # somebody else's `settings`
    load(instance, [alpha(instance)])
    assert sys.path == before and sys.modules["settings"] is other


def test_a_class_value_without_a_dot_is_a_settings_error_naming_it(instance):
    with pytest.raises(SettingsError, match="MySettings"):
        instance_class(replace(instance, settings={"class": "MySettings", "files": []}))


def test_a_param_that_names_no_setting_is_an_error(instance):                                  # review 2
    for name in ("CORPUS_REPOO", "corpus_repo"):
        with pytest.raises(SettingsError) as e:
            check_params({name: "x"}, [instance_class(instance)])
        assert str(e.value) == f"settings: no setting named `{name}`"


def test_any_param_is_an_error_when_no_class_takes_it():
    with pytest.raises(SettingsError, match="no setting named `PUSH`"):
        check_params({"PUSH": "false"}, [])


def test_a_param_is_accepted_by_any_class_alias_included(instance):                     # SET-10, E6
    check_params({"CORPUS_REPO": "x", "AGENT_CORE_SCRIPTED_SCRIPTS": "/s", "SCRIPTS": "/t"}, [instance_class(instance), Aliased])


@pytest.mark.parametrize("name", ["NOPE", "env_prefix", "config_files", "settings_class", "secrets_dir", "secret_store"])
def test_a_name_no_class_takes_is_refused(instance, name):                              # SET-10a, review A1
    with pytest.raises(SettingsError) as e:
        check_params({name: "x"}, [instance_class(instance)])
    assert str(e.value) == f"settings: no setting named `{name}`"


def test_the_recipe_holds_the_files_resolved_and_the_params(instance, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "extra.yaml").write_text("{}\n")
    recipe = build_recipe(instance, ["extra.yaml"], {"CORPUS_REPO": "x"})
    files = recipe.to_dict()["config_files"]
    assert files == [str(instance.root / "config" / "base.yaml"), str(tmp_path / "extra.yaml")]
    assert recipe.get_all_kwargs() == {"CORPUS_REPO": "x"} and recipe.env_prefix is None


def test_a_source_value_stays_fixed_for_the_same_files(instance, monkeypatch, tmp_path):   # SET-7a, E12
    recipe = build_recipe(instance, [alpha(instance), fresh(tmp_path)], {})
    monkeypatch.setenv("SPIKE_CORPUS_REPO", "first/repo")
    assert retrieve(recipe, instance_class(instance)).CORPUS_REPO == "first/repo"
    monkeypatch.setenv("SPIKE_CORPUS_REPO", "second/repo")
    assert retrieve(recipe, instance_class(instance)).CORPUS_REPO == "first/repo"


def test_a_derived_value_is_recomputed_with_reinitialise(tmp_path):                     # E12b
    file = tmp_path / "derived.yaml"
    file.write_text("NAME: polars\n")
    recipe = SettingsParameters.create(config_files=[str(file)])
    first = get_settings(recipe, settings_class=Derived)
    again = get_settings(recipe, settings_class=Derived)
    recomputed = get_settings(recipe, settings_class=Derived, reinitialise=True)
    assert first.BRANCH == again.BRANCH and first.BRANCH.startswith("automated/polars-")
    assert recomputed.NAME == "polars" and recomputed.BRANCH != first.BRANCH


def test_a_missing_settings_file_is_one_line(instance, tmp_path):
    with pytest.raises(SettingsError) as e:
        load(instance, [tmp_path / "gone.yaml"])
    assert str(e.value).startswith("settings: ") and "\n" not in str(e.value)


@pytest.mark.parametrize("name", ["_env_file", "extra", "arbitrary_types_allowed", "validate_default"])
def test_a_name_the_library_reserves_is_refused_in_one_line(instance, name):        # final review 3, SET-10a
    with pytest.raises(SettingsError) as e:
        check_params({name: "x"}, [instance_class(instance)])
    assert str(e.value) == f"settings: no setting named `{name}`"


def test_a_secret_filled_through_an_alias_path_is_masked():                          # final review 1, SET-11
    from pydantic import AliasPath, SecretStr

    from agent_core.core.settings import secret_params

    class ByPath(MountainAshBaseSettings):
        TOKEN: SecretStr | None = Field(None, validation_alias=AliasChoices(AliasPath("KEY"), "OTHER"))

    assert secret_params({"KEY": "s", "OTHER": "t", "NAME": "n"}, [ByPath]) == {"KEY", "OTHER"}
