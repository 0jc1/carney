"""carney: collect, explore and backtest US public trading disclosures."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("carney")
except PackageNotFoundError:  # pragma: no cover - running from a source tree without install
    __version__ = "0.0.0"
