"""GET /api/menu serves the shared catalog, identical to the frontend menu except price units."""

import json
import shutil
import subprocess
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import BACKEND_DIR
from app.main import create_app
from app.models import MenuItem
from app.seed import CATALOG_VERSION, MENU_SEED

from .support import SettingsFactory

FRONTEND_MENU_SCRIPT = BACKEND_DIR / "scripts" / "frontend_menu.mjs"
PRESENTATION_FIELDS = {
    "id",
    "name",
    "description",
    "category",
    "foodType",
    "image",
    "thumbnail",
    "preparationTime",
    "servingUnit",
    "piecesPerServing",
    "pieceName",
    "isBestSeller",
    "isAvailable",
    "tags",
    "spiceLevel",
}


def frontend_menu() -> list[dict[str, Any]]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed; the frontend parity check needs it")
    result = subprocess.run(
        [node, "--no-warnings", str(FRONTEND_MENU_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"could not export the frontend menu: {result.stderr[-500:]}"
    return json.loads(result.stdout)


def test_menu_lists_all_36_dishes_in_order(client: TestClient) -> None:
    response = client.get("/api/menu")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"catalogVersion", "currency", "items"}
    assert body["catalogVersion"] == CATALOG_VERSION
    assert body["currency"] == "INR"
    assert [item["id"] for item in body["items"]] == [seed.id for seed in MENU_SEED]
    assert len(body["items"]) == 36
    for item in body["items"]:
        assert set(item) == PRESENTATION_FIELDS | {"pricePaise"}
        assert type(item["pricePaise"]) is int
        assert item["pricePaise"] > 0
        assert item["pricePaise"] % 100 == 0  # whole rupees, as on the frontend


def test_menu_matches_the_frontend_exactly(client: TestClient) -> None:
    frontend = frontend_menu()
    backend = client.get("/api/menu").json()["items"]

    assert [item["id"] for item in backend] == [item["id"] for item in frontend]
    for served, shown in zip(backend, frontend, strict=True):
        assert set(shown) == PRESENTATION_FIELDS | {"price"}, shown["id"]
        assert served["pricePaise"] == shown["price"] * 100, shown["id"]
        for field in PRESENTATION_FIELDS:
            assert served[field] == shown[field], f"{shown['id']}.{field}"


def test_idli_example_from_the_specification(client: TestClient) -> None:
    idli = next(item for item in client.get("/api/menu").json()["items"] if item["id"] == "idli")

    assert idli["pricePaise"] == 3000
    assert idli["servingUnit"] == "Plate of 2"
    assert idli["piecesPerServing"] == 2
    assert idli["pieceName"] == {"one": "idli", "many": "idlis"}


def test_no_ingredient_or_allergen_claims_are_added(client: TestClient) -> None:
    item = client.get("/api/menu").json()["items"][0]
    columns = set(MenuItem.__table__.columns.keys())

    for name in [*item, *columns]:
        assert "ingredient" not in name.lower()
        assert "allergen" not in name.lower()


def test_catalog_version_is_stable_across_restarts(make_settings: SettingsFactory) -> None:
    settings = make_settings()
    versions = []
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            versions.append(client.get("/api/menu").json()["catalogVersion"])

    assert versions == [CATALOG_VERSION, CATALOG_VERSION]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_the_catalog_cannot_be_changed_through_the_api(client: TestClient, method: str) -> None:
    response = client.request(method, "/api/menu", json={"items": []})

    assert response.status_code == 405
    assert client.get("/api/menu").json()["items"][0]["pricePaise"] == 3000


def test_menu_is_unavailable_before_startup(make_settings: SettingsFactory) -> None:
    client = TestClient(create_app(make_settings()))  # no `with`: the lifespan never runs

    response = client.get("/api/menu")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
