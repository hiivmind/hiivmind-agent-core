from pydantic import SecretStr

from mountainash_settings import MountainAshBaseSettings
from pydantic_settings import SettingsConfigDict


class SpikeSettings(MountainAshBaseSettings):
    model_config = SettingsConfigDict(env_prefix="SPIKE_")

    CORPUS_NAME: str
    CORPUS_PATH: str
    CORPUS_REPO: str
    BRANCH_PREFIX: str = "automated/refresh"
    GITHUB_TOKEN: SecretStr = SecretStr("not-a-real-token")
