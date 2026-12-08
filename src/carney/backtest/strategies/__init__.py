"""The built-in strategy templates (BT-2). Importing this package registers them."""

from __future__ import annotations

import importlib
from collections.abc import Iterable

from carney.backtest.strategies import (  # noqa: F401 (registers its templates)
    congress,
    events,
    form13f,
    insider,
)


def load(extra_modules: Iterable[str] = ()) -> None:
    """Register the built-in templates and the user's strategy modules (BT-11)."""
    for module in extra_modules:
        importlib.import_module(module)
