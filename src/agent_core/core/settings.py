"""Settings through mountainash-settings' recipe (backlog 1, SET-7).

One `SettingsParameters`, the recipe, holds the instance's files, the `--settings` files and the `--param` values. Every
settings class (the instance's, each backend's) is retrieved from it with `get_settings`: each class takes its env prefix
from its own `model_config` and only the params it declares. The library captures a recipe's sources once per process,
so a value loaded from a file or the environment stays fixed for a run (SET-7a); a derived value is recomputed when a
class is retrieved with `reinitialise=True`.
"""

import json
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar, get_args

from mountainash_settings import MountainAshBaseSettings, SettingsParameters, get_settings
from pydantic import AliasChoices, AliasPath, SecretBytes, SecretStr, ValidationError
from pydantic.fields import FieldInfo

from agent_core.contracts.loading import load_module
from agent_core.core.instance import Instance

T = TypeVar("T", bound=MountainAshBaseSettings)

# Names the library takes as controls of the recipe itself, or refuses as schema controls, never as values (review A1,
# final review 3). With the leading underscore, they are refused before the library is asked.
RECIPE_CONTROLS = frozenset({"config_files", "settings_class", "env_prefix", "secrets_dir", "secret_store"})
SCHEMA_CONTROLS = frozenset({"extra", "arbitrary_types_allowed", "validate_default"})


class SettingsError(ValueError):
    """The message names the fields that are missing or invalid, never a value."""


def _one_line(e: Exception) -> str:
    return " ".join(f"{type(e).__name__}: {e}".split())


def instance_class(instance: Instance) -> type[MountainAshBaseSettings] | None:
    """The settings class `instance.yaml` names, or None when the instance has no `settings:` block."""
    if instance.settings is None:
        return None
    spec = instance.settings["class"]
    module_path, dot, class_name = spec.rpartition(".")
    if not dot:
        raise SettingsError(f"settings.class `{spec}` must be `module.Class`, e.g. `settings.MySettings`")
    try:
        return getattr(load_module(instance.root, module_path), class_name)
    except Exception as e:  # no such file, no such class, or the file does not load
        raise SettingsError(f"settings.class `{spec}`: {_one_line(e)}") from e


def check_params(params: Mapping[str, str], classes: Iterable[type[MountainAshBaseSettings]]) -> None:
    """Refuse the first param that no class takes, as the library classifies field names and aliases (SET-10, SET-10a).
    A name the library takes as a control of the recipe itself is never a value, so it is refused (review A1)."""
    asked = {k: v for k, v in params.items() if k not in RECIPE_CONTROLS | SCHEMA_CONTROLS and not k.startswith("_")}
    probe = SettingsParameters(kwargs=asked)
    taken: set[str] = set()
    for cls in classes:
        taken |= set(probe.get_attribute_settings_kwargs(cls))
    for name in params:
        if name not in taken:
            raise SettingsError(f"settings: no setting named `{name}`")


def _names(name: str, field: FieldInfo) -> set[str]:
    """The names a field is filled by: its own, and each string of its validation alias, the first key of a path too."""
    alias = field.validation_alias
    choices = alias.choices if isinstance(alias, AliasChoices) else [alias]
    firsts = [choice.path[0] if isinstance(choice, AliasPath) else choice for choice in choices]
    return {name} | {first for first in firsts if isinstance(first, str)}


def _is_secret(field: FieldInfo) -> bool:
    annotation = field.annotation
    return any(t in (SecretStr, SecretBytes) for t in (annotation, *get_args(annotation)))


def secret_params(params: Mapping[str, str], classes: Iterable[type[MountainAshBaseSettings]]) -> frozenset[str]:
    """The params that fill a secret field (`SecretStr`, `SecretBytes`, or optional of one) of any of `classes` (SET-11)."""
    secret = set()
    for cls in classes:
        for name, field in cls.model_fields.items():
            if _is_secret(field):
                secret |= _names(name, field)
    return frozenset(name for name in params if name in secret)


def build_recipe(instance: Instance, files: Sequence[str | Path], params: Mapping[str, str]) -> SettingsParameters:
    """The instance's settings files (against its root), then `files` (against the working directory), and `params`.
    Called after `check_params`."""
    own = instance.settings.get("files", []) if instance.settings is not None else []
    paths = [str(instance.root / f) for f in own] + [str(Path(f).resolve()) for f in files]
    values: dict[str, Any] = dict(params)   # field values only: `check_params` has refused the recipe controls
    return SettingsParameters.create(config_files=paths or None, **values)


def retrieve(recipe: SettingsParameters, cls: type[T]) -> T:
    """`cls` from the recipe, by `get_settings`; a failure is one line naming fields, never values."""
    try:
        return get_settings(recipe, settings_class=cls)
    except ValidationError as e:
        fields = dict.fromkeys(".".join(str(p) for p in error["loc"]) or "(settings)" for error in e.errors())
        raise SettingsError(f"settings: missing or invalid: {', '.join(fields)}") from None
    except Exception as e:  # a settings file that is missing or cannot be read
        raise SettingsError(f"settings: {_one_line(e)}") from e


RECIPE_FILE = "settings.json"   # the recipe a run or session keeps in its directory, for `--resume` (SET-12)


def keep_recipe(directory: Path, files: Sequence[str], params: Mapping[str, str]) -> None:
    """Write `{"files": [...], "params": {...}}` to `directory/settings.json`, whole: beside it, then renamed over it.
    The caller gives no secret param."""
    text = json.dumps({"files": list(files), "params": dict(params)}, indent=2)
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f"{RECIPE_FILE}.tmp"
    temporary.write_text(text)
    os.replace(temporary, directory / RECIPE_FILE)


def read_recipe(directory: Path) -> tuple[list[str], dict[str, str]] | None:
    """The files and params a run kept, or None when it kept none (an unknown id, or a run from before SET-12)."""
    file = directory / RECIPE_FILE
    if not file.is_file():
        return None
    data = json.loads(file.read_text())
    return list(data["files"]), dict(data["params"])
