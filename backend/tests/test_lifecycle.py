"""Cold start, restart, shutdown and failed startup of the SQLite lifecycle."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects.sqlite import insert

from app.database import SCHEMA_VERSION, AppMetadata, Database, DatabaseInitError
from app.main import create_app

from .support import SettingsFactory


def read_metadata(path: Path) -> dict[str, str]:
    with sqlite3.connect(path) as connection:
        return dict(connection.execute("SELECT key, value FROM app_metadata").fetchall())


def test_cold_start_creates_folders_and_database(
    make_settings: SettingsFactory, tmp_path: Path
) -> None:
    path = tmp_path / "empty-disk" / "nested" / "baratie.sqlite3"
    assert not path.parent.exists()

    with TestClient(create_app(make_settings(database_path=path))) as client:
        response = client.get("/api/ready")

    assert response.status_code == 200
    assert path.is_file()
    assert read_metadata(path) == {"schema_version": SCHEMA_VERSION}


def test_restart_reuses_the_existing_database(
    make_settings: SettingsFactory, database_path: Path
) -> None:
    settings = make_settings()

    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/ready").status_code == 200
        with app.state.database.engine.begin() as connection:
            connection.execute(insert(AppMetadata).values(key="marker", value="kept"))

    with TestClient(create_app(settings)) as client:
        assert client.get("/api/ready").status_code == 200

    assert read_metadata(database_path) == {"schema_version": SCHEMA_VERSION, "marker": "kept"}


def test_initialisation_is_repeatable(database_path: Path) -> None:
    database = Database(database_path)
    try:
        for _ in range(3):
            database.initialize()
        assert database.is_ready()
    finally:
        database.dispose()

    assert read_metadata(database_path) == {"schema_version": SCHEMA_VERSION}


def test_shutdown_closes_every_connection(
    make_settings: SettingsFactory, database_path: Path
) -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        assert client.get("/api/ready").status_code == 200
        pool = app.state.database.engine.pool
        assert pool.checkedin() >= 1

    assert app.state.database is None
    assert pool.checkedin() == 0
    assert pool.checkedout() == 0
    # SQLite removes the WAL file when the last connection closes cleanly.
    assert not database_path.with_name(database_path.name + "-wal").exists()


def test_startup_fails_and_disposes_when_the_folder_cannot_be_created(
    make_settings: SettingsFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file where the data folder should be", encoding="utf-8")
    disposed: list[Database] = []
    original_dispose = Database.dispose

    def spy_dispose(self: Database) -> None:
        disposed.append(self)
        original_dispose(self)

    monkeypatch.setattr(Database, "dispose", spy_dispose)
    app = create_app(make_settings(database_path=blocker / "baratie.sqlite3"))

    with pytest.raises(OSError), TestClient(app):
        pass

    assert len(disposed) == 1
    assert app.state.database is None


def test_startup_refuses_an_unexpected_schema_version(
    make_settings: SettingsFactory, database_path: Path
) -> None:
    database_path.parent.mkdir(parents=True)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "CREATE TABLE app_metadata (key VARCHAR(64) PRIMARY KEY, value VARCHAR(255))"
        )
        connection.execute("INSERT INTO app_metadata VALUES ('schema_version', '0')")
    connection.close()

    with pytest.raises(DatabaseInitError), TestClient(create_app(make_settings())):
        pass

    # The existing file is reported, never silently replaced.
    assert read_metadata(database_path) == {"schema_version": "0"}
