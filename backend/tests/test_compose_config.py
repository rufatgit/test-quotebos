from pathlib import Path

import yaml


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def _compose(name):
    with (REPOSITORY_ROOT / name).open(encoding="utf-8") as compose_file:
        return yaml.safe_load(compose_file)


def test_development_published_ports_are_loopback_only():
    services = _compose("docker-compose.yml")["services"]
    assert services["postgres-db"]["ports"] == ["127.0.0.1:5432:5432"]
    assert services["backend"]["ports"] == ["127.0.0.1:8000:8000"]
    assert services["frontend"]["ports"] == ["127.0.0.1:5173:5173"]


def test_production_compose_keeps_database_private_and_separates_api_credentials():
    services = _compose("docker-compose.prod.yml")["services"]
    assert "ports" not in services["postgres-db"]
    assert "ports" not in services["backend"]
    assert services["backend"]["environment"]["DATABASE_URL"].startswith(
        "${API_DATABASE_URL:"
    )
    assert "MIGRATION_DATABASE_URL" not in services["backend"]["environment"]
    assert services["migrate"]["environment"]["API_DATABASE_URL"].startswith(
        "${API_DATABASE_URL:"
    )
    assert services["migrate"]["environment"]["DATABASE_URL"].startswith(
        "${MIGRATION_DATABASE_URL:"
    )
