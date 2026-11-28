from api_test_support import TEST_API_KEY, make_client  # noqa: I001

import os
import unittest
from unittest.mock import patch

from api.server import app


class TestApiKeyAuthentication(unittest.TestCase):

    def setUp(self):
        self.client = make_client(app)
        self.anonymous = make_client(app, headers={})

    def test_public_routes_need_no_key(self):
        for path in ("/", "/status", "/system/health"):
            with self.subTest(path=path):
                self.assertEqual(self.anonymous.get(path).status_code, 200)

    def test_protected_route_rejects_missing_key(self):
        response = self.anonymous.get("/agents")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "X-API-Key")

    def test_protected_route_rejects_wrong_key(self):
        response = self.anonymous.get(
            "/agents",
            headers={"X-API-Key": TEST_API_KEY + "-wrong"},
        )

        self.assertEqual(response.status_code, 401)

    def test_protected_route_accepts_valid_key(self):
        self.assertEqual(self.client.get("/agents").status_code, 200)

    def test_missing_server_key_fails_closed(self):
        with patch.dict(os.environ, {"AGENT_API_KEY": ""}):
            response = self.client.get("/agents")

        self.assertEqual(response.status_code, 503)

    def test_every_route_except_public_ones_is_protected(self):
        public = {"/", "/status", "/system/health"}
        docs = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
        for route in app.routes:
            path = getattr(route, "path", None)
            if path in public or path in docs:
                continue
            for method in sorted(getattr(route, "methods", set()) - {"HEAD"}):
                with self.subTest(method=method, path=path):
                    concrete = path.replace("{tool_name}", "any.tool")
                    response = self.anonymous.request(method, concrete)
                    self.assertEqual(response.status_code, 401)

    def test_cross_site_simple_request_is_rejected(self):
        response = self.anonymous.post(
            "/workflow/full",
            params={"goal": "anything"},
            headers={"Origin": "https://evil.example"},
        )

        self.assertEqual(response.status_code, 401)


class TestTrustedHost(unittest.TestCase):

    def test_unknown_host_is_rejected(self):
        client = make_client(app, base_url="http://evil.example")

        self.assertEqual(client.get("/").status_code, 400)

    def test_local_host_is_accepted(self):
        client = make_client(app, base_url="http://127.0.0.1")

        self.assertEqual(client.get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main()
