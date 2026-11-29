"""The sidebar polls /ollama-status every 30 seconds. Once the session has
timed out, fetch() would follow the login redirect and hand the script a 200
login page it can't parse, so the sidebar showed the LLM as offline. A request
without a session now gets a 401 and the page reloads to the login page.
"""
from unittest import mock

from werkzeug.test import Client
from werkzeug.wrappers import Response

from aggregator.app import create_app


def _client(public_read):
    app = create_app()
    app.config["PUBLIC_READ_ACCESS"] = public_read
    return Client(app, Response)


def test_signed_out_gets_401_not_the_login_page():
    response = _client(False).get("/ollama-status", base_url="http://localhost")
    assert response.status_code == 401
    assert "Location" not in response.headers


def test_public_read_access_needs_no_session():
    with mock.patch("news_fetcher.llm_client.llm_status_detail_public",
                    return_value={"providers": [], "online": True}):
        response = _client(True).get("/ollama-status", base_url="http://localhost")
    assert response.status_code == 200
