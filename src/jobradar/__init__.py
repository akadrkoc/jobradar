"""JobRadar: find junior developer jobs in Norway from official job APIs."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("jobradar")
except PackageNotFoundError:  # pragma: no cover - only when not installed
    __version__ = "0.0.0"
