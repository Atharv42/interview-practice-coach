"""Tests for backend foundation, health checks, and API docs."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root_endpoint():
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "message" in data
    assert data["version"] == "0.1.0"
    assert data["docs_url"] == "/docs"


def test_health_check_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["version"] == "0.1.0"
    assert "service" in data


def test_openapi_documentation_accessible():
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert "paths" in schema
    assert "/" in schema["paths"]
    assert "/health" in schema["paths"]


def test_custom_404_handler():
    response = client.get("/nonexistent-endpoint")
    assert response.status_code == 404
    data = response.json()
    assert data["error"] == "HTTP Error"


def test_request_id_generated_when_absent():
    response = client.get("/health")
    assert len(response.headers["X-Request-ID"]) == 32


def test_request_id_reused_when_safe_and_replaced_when_unsafe():
    safe = client.get("/health", headers={"X-Request-ID": "abc12345-req"})
    assert safe.headers["X-Request-ID"] == "abc12345-req"
    unsafe = client.get("/health", headers={"X-Request-ID": "bad id\r\ninjected"})
    assert unsafe.headers["X-Request-ID"] != "bad id\r\ninjected"
    assert len(unsafe.headers["X-Request-ID"]) == 32


def test_migration_registry_records_every_version():
    from app.storage.database import CURRENT_SCHEMA_VERSION, MIGRATIONS, Database

    db = Database(":memory:")
    with db.connection() as conn:
        rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    assert [r["version"] for r in rows] == [v for v, _ in MIGRATIONS]
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION
    db.close()
