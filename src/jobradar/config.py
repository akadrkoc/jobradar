"""Application configuration.

For now this module only reads secrets from environment variables.
YAML-based preferences are added in a later phase.
"""

import os
from collections.abc import Mapping


class ConfigError(Exception):
    """Raised when required configuration is missing or invalid."""


def get_required_env(name: str, environ: Mapping[str, str] | None = None) -> str:
    """Return the value of a required environment variable.

    Args:
        name: Name of the environment variable, for example ``"NAV_TOKEN"``.
        environ: Mapping to read from. Defaults to ``os.environ``; tests pass
            their own dictionary so they never depend on the real environment.

    Raises:
        ConfigError: If the variable is missing or empty. The error message
            names the variable but never contains its value.
    """
    env = os.environ if environ is None else environ
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"Environment variable {name} is not set. See .env.example for help."
        )
    return value
