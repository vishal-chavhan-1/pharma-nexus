"""Test setup.

Tests run against a real PostgreSQL database. Point TEST_DATABASE_URL at a
throwaway database (never production), for example after
`docker compose up -d db`:

    TEST_DATABASE_URL=postgresql://pharma:pharma_password@localhost:5432/pharma_nexus_test pytest

Each test session drops and recreates the public schema, then seeds demo data.
"""
import os
import re

import psycopg
import pytest

from pharma_nexus import create_app
from pharma_nexus.seed import seed

TEST_URL = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")


@pytest.fixture(scope="session")
def app():
    if not TEST_URL:
        pytest.skip("Set TEST_DATABASE_URL to a throwaway PostgreSQL database.")
    # Safety: refuse to wipe anything that does not look like a test database.
    if "test" not in TEST_URL:
        pytest.fail("TEST_DATABASE_URL must contain 'test' in the database name.")
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    application = create_app({
        "TESTING": True,
        "DATABASE_URL": TEST_URL,
        "SECRET_KEY": "test-secret",
    })
    with application.app_context():
        seed()
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


def csrf_from(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "csrf token not found in page"
    return match.group(1)


def login(client, email="admin@pharmanexus.demo", password="Demo@12345"):
    page = client.get("/login")
    token = csrf_from(page.get_data(as_text=True))
    return client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": token},
        follow_redirects=False,
    )


@pytest.fixture()
def admin_client(client):
    response = login(client)
    assert response.status_code == 302
    return client


def post_form(client, path, data):
    """POST a form with a fresh CSRF token taken from a page that has one."""
    page = client.get("/dashboard")
    token = csrf_from(page.get_data(as_text=True))
    return client.post(path, data={**data, "csrf_token": token})
