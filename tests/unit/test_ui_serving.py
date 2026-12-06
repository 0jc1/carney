from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from carney.api.app import create_app
from carney.config import Settings


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    build = tmp_path / "build"
    (build / "_app" / "immutable").mkdir(parents=True)
    (build / "index.html").write_text("<html>spa</html>")
    (build / "_app" / "immutable" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("outside the build dir")
    settings = Settings(_env_file=None, server={"static_dir": build})
    return TestClient(create_app(settings))


def test_client_routes_fall_back_to_index(client: TestClient) -> None:
    for path in ("/", "/feed", "/company/320193"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.text == "<html>spa</html>"
        assert response.headers["cache-control"] == "no-cache"


def test_hashed_assets_are_cached_forever(client: TestClient) -> None:
    response = client.get("/_app/immutable/app.js")
    assert response.status_code == 200
    assert "immutable" in response.headers["cache-control"]


def test_path_traversal_is_not_served(client: TestClient) -> None:
    response = client.get("/..%2Fsecret.txt")
    assert "outside the build dir" not in response.text


def test_unknown_api_paths_are_json_404(client: TestClient) -> None:
    response = client.get("/api/nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}


def test_missing_build_explains_itself(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, server={"static_dir": tmp_path / "missing"})
    response = TestClient(create_app(settings)).get("/")
    assert response.status_code == 503
    assert "npm run build" in response.text
