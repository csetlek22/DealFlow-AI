"""Tests for the Settings API endpoints (T12 / spec #26).

Seams under test:
- GET /api/settings returns current settings (model provider, extension config, playbook defaults)
- PUT /api/settings updates settings
- GET /api/settings/extension-config returns DOM selectors as JSON
- PUT /api/settings/extension-config updates DOM selectors
"""

import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.db import connect
from storage.migrations_runner import apply_migrations

REAL_MIGRATIONS = SRC / "storage" / "migrations"


@pytest.fixture
def conn(tmp_path):
    """Open a migrated database in a temp directory."""
    c = sqlite3.connect(
        str(tmp_path / "dealflow.db"),
        check_same_thread=False,
    )
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA journal_mode = WAL")
    apply_migrations(c, REAL_MIGRATIONS)
    yield c
    c.close()


@pytest.fixture
def client(conn):
    """Return a FastAPI TestClient wired to the migrated database."""
    from api.app import create_app

    app = create_app(conn)
    from fastapi.testclient import TestClient

    return TestClient(app)


# --- GET /api/settings ---


def test_get_settings_empty_db(client, conn):
    """Settings endpoint returns defaults when no config exists."""
    response = client.get("/api/settings")
    assert response.status_code == 200
    body = response.json()

    assert "model_provider" in body
    assert body["model_provider"]["provider"] == "deepseek"
    assert "extension_config" in body
    assert "playbook_defaults" in body


def test_get_settings_with_existing_config(client, conn):
    """Settings endpoint returns existing config from database."""
    from storage.ids import new_ulid, now_iso

    # Seed extension config
    ts = now_iso()
    conn.execute(
        "INSERT INTO extension_config (id, key, selectors_json, version, updated_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (new_ulid(), "default", '{"name": ".test-selector"}', 1, ts, ts),
    )
    conn.commit()

    response = client.get("/api/settings")
    assert response.status_code == 200
    body = response.json()

    assert body["extension_config"]["selectors"]["name"] == ".test-selector"
    assert body["extension_config"]["version"] == 1


# --- PUT /api/settings ---


def test_update_settings_model_provider(client, conn):
    """Update settings acknowledges model provider configuration.

    Note: Model provider config is currently env-based and not persisted to DB.
    The update is acknowledged but values come from environment variables.
    """
    update_data = {
        "model_provider": {
            "provider": "deepseek",
            "api_key": "test-key-123",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
        }
    }

    response = client.put("/api/settings", json=update_data)
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True


# --- GET /api/settings/extension-config ---


def test_get_extension_config_empty(client, conn):
    """Extension config endpoint returns empty when no config exists."""
    response = client.get("/api/settings/extension-config")
    assert response.status_code == 200
    body = response.json()

    assert body["selectors"] == {}
    assert body["version"] == 1


def test_get_extension_config_with_data(client, conn):
    """Extension config endpoint returns existing selectors."""
    from storage.ids import new_ulid, now_iso

    ts = now_iso()
    conn.execute(
        "INSERT INTO extension_config (id, key, selectors_json, version, updated_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (new_ulid(), "default", '{"conversation": ".msg-list"}', 2, ts, ts),
    )
    conn.commit()

    response = client.get("/api/settings/extension-config")
    assert response.status_code == 200
    body = response.json()

    assert body["selectors"]["conversation"] == ".msg-list"
    assert body["version"] == 2


# --- PUT /api/settings/extension-config ---


def test_update_extension_config(client, conn):
    """Update extension config saves new selectors and increments version."""
    from storage.ids import new_ulid, now_iso

    # Seed initial config
    ts = now_iso()
    conn.execute(
        "INSERT INTO extension_config (id, key, selectors_json, version, updated_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (new_ulid(), "default", '{"name": ".old"}', 1, ts, ts),
    )
    conn.commit()

    new_selectors = {
        "name": ".new-name-selector",
        "message": ".new-msg-selector",
    }

    response = client.put(
        "/api/settings/extension-config",
        json={"selectors": new_selectors},
    )
    assert response.status_code == 200
    body = response.json()

    assert body["selectors"]["name"] == ".new-name-selector"
    assert body["selectors"]["message"] == ".new-msg-selector"
    assert body["version"] == 2  # incremented


def test_create_extension_config(client, conn):
    """Update extension config creates row when none exists."""
    new_selectors = {
        "conversation": ".conv-selector",
    }

    response = client.put(
        "/api/settings/extension-config",
        json={"selectors": new_selectors},
    )
    assert response.status_code == 200
    body = response.json()

    assert body["selectors"]["conversation"] == ".conv-selector"
    assert body["version"] == 1

    # Verify persistence
    response = client.get("/api/settings/extension-config")
    assert response.status_code == 200
    assert response.json()["selectors"]["conversation"] == ".conv-selector"
