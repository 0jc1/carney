"""The ``carney ingest`` commands choose their pipelines by ``--source``."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from carney import cli
from carney.config import Settings
from tests.support import VALID_UA


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    found = Settings(_env_file=None, sec={"user_agent": VALID_UA})
    monkeypatch.setattr(cli, "_settings", lambda: found)
    return found


def labels(source: cli.Source) -> list[str]:
    return [p.label for p in cli._pipelines(source)]


def test_sources(settings: Settings) -> None:
    assert labels(cli.Source.all) == [
        "Forms 3, 4, 5",
        "Form 13F",
        "Schedules 13D/G",
        "Form 144",
        "House PTRs",
    ]
    assert labels(cli.Source.schedule13) == ["Schedules 13D/G"]
    assert labels(cli.Source.form144) == ["Form 144"]
    assert labels(cli.Source.insider) == ["Forms 3, 4, 5"]
    assert labels(cli.Source.form13f) == ["Form 13F"]
    assert labels(cli.Source.house) == ["House PTRs"]
    # The Senate is off unless turned on, but runs when asked for by name.
    assert labels(cli.Source.senate) == ["Senate PTRs"]


def test_all_includes_the_senate_when_on(settings: Settings) -> None:
    settings.congress.senate = True
    assert labels(cli.Source.all)[-1] == "Senate PTRs"


@pytest.mark.parametrize("off", ["enabled", "house"])
def test_all_leaves_out_the_house_when_off(settings: Settings, off: str) -> None:
    setattr(settings.congress, off, False)
    assert labels(cli.Source.all) == ["Forms 3, 4, 5", "Form 13F", "Schedules 13D/G", "Form 144"]
    assert labels(cli.Source.house) == ["House PTRs"]


def test_all_leaves_out_13f_when_disabled(settings: Settings) -> None:
    settings.form13f.enabled = False
    assert labels(cli.Source.all) == ["Forms 3, 4, 5", "Schedules 13D/G", "Form 144", "House PTRs"]
    # Asked for by name, it still runs.
    assert labels(cli.Source.form13f) == ["Form 13F"]


def test_queueing_each_source(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    queued = []
    monkeypatch.setattr(cli, "_enqueue", lambda task, **kwargs: queued.append((task, kwargs)))
    result = CliRunner().invoke(cli.app, ["ingest", "backfill", "--since", "2024-01-01", "--queue"])
    assert result.exit_code == 0, result.output
    args = {"since": "2024-01-01", "until": None, "force": False}
    assert queued == [
        ("carney.sec.insider_backfill", args),
        ("carney.sec.form13f_backfill", args),
        ("carney.congress.house_backfill", args),
    ]

    queued.clear()
    result = CliRunner().invoke(
        cli.app, ["ingest", "bootstrap", "--source", "13f", "--months", "3", "--queue"]
    )
    assert result.exit_code == 0, result.output
    assert queued == [("carney.sec.form13f_bootstrap", {"months": 3})]

    result = CliRunner().invoke(cli.app, ["ingest", "bootstrap", "--source", "all"])
    assert result.exit_code != 0


def test_queueing_a_13f_rebuild(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    queued = []
    monkeypatch.setattr(cli, "_enqueue", lambda task, **kwargs: queued.append((task, kwargs)))
    result = CliRunner().invoke(
        cli.app, ["rebuild", "13f", "--quarter", "2026-02-14", "--quarter", "2025-12-31", "--queue"]
    )
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(cli.app, ["rebuild", "13f", "--all", "--queue"])
    assert result.exit_code == 0, result.output
    assert queued == [
        (
            "carney.sec.form13f_rebuild",
            {"quarters": ["2025-12-31", "2026-03-31"], "everything": False},
        ),
        ("carney.sec.form13f_rebuild", {"quarters": None, "everything": True}),
    ]
