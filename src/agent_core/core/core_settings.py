"""The core's own settings: those of every run, whatever its instance and backend (WL-9)."""

from typing import Literal

from mountainash_settings import MountainAshBaseSettings
from pydantic_settings import SettingsConfigDict


class CoreSettings(MountainAshBaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_CORE_")

    TODO_DISPLAY: Literal["off", "progress", "list"] = "off"   # how much a front end shows of a node's todo list
