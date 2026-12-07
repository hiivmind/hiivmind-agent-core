"""Settings through mountainash-settings' recipe (backlog 1, SET-7).

One `SettingsParameters`, the recipe, holds the instance's files, the `--settings` files and the `--param` values. Every
settings class (the instance's, each backend's) is retrieved from it with `get_settings`: each class takes its env prefix
from its own `model_config` and only the params it declares. The library captures a recipe's sources once per process,
so a value loaded from a file or the environment stays fixed for a run (SET-7a); a derived value is recomputed when a
class is retrieved with `reinitialise=True`.
"""

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

from mountainash_settings import MountainAshBaseSettings, SettingsParameters, get_settings
from pydantic import ValidationError

from agent_core.contracts.loading import load_module
from agent_core.core.instance import Instance

T = TypeVar("T", bound=MountainAshBaseSettings)

# Names the library takes as controls of the recipe itself, not as values (review A1).
RECIPE_CONTROLS = frozenset({"config_files", "settings_class", "env_prefix", "secrets_dir", "secret_store"})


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
    A name the library would take as a recipe control is refused unless a class declares it as a field."""
    classes = list(classes)
    probe = SettingsParameters(kwargs={k: v for k, v in params.items() if k not in RECIPE_CONTROLS})
    taken: set[str] = set()
    for cls in classes:
        taken |= set(probe.get_attribute_settings_kwargs(cls))
        taken |= RECIPE_CONTROLS & set(cls.model_fields)
    for name in params:
        if name not in taken:
            raise SettingsError(f"settings: no setting named `{name}`")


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


def load_settings(instance: Instance, extra_files: Sequence[Path] = (), params: Mapping[str, str] | None = None) -> object | None:
    """The instance's settings from the recipe; None without a settings class. Kept until the harness holds the recipe."""
    params = dict(params or {})
    cls = instance_class(instance)
    check_params(params, [cls] if cls is not None else [])
    return retrieve(build_recipe(instance, extra_files, params), cls) if cls is not None else None
