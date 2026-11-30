"""Hotfix: the Gemini client must stay alive for the whole call.

The google-genai Client closes its HTTP connection when the Client object
is garbage-collected. Phase 6 called `_gemini_client().models...` without
keeping the client, so every real call failed with "client has been
closed". These fakes behave the same way, so the test fails on that code.
"""

import gc
import unittest
from unittest.mock import patch

from api import api_client


class _Connection:
    closed = False


class _Models:
    def __init__(self, connection):
        self.connection = connection

    def generate_content(self, model, contents):
        gc.collect()  # what can happen at any point in a real call
        if self.connection.closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        return type("Response", (), {"text": f"reply to {contents}"})()


class FakeClient:
    """Closes its connection when garbage-collected, like genai.Client."""

    def __init__(self):
        self.connection = _Connection()
        self.models = _Models(self.connection)

    def __del__(self):
        self.connection.closed = True


class TestClientLifetime(unittest.TestCase):

    def test_call_succeeds_with_a_client_that_closes_on_collection(self):
        with patch.object(api_client, "_gemini_client", FakeClient):
            self.assertEqual(api_client.geminiAI("hi"), "reply to hi")

    def test_the_fake_reproduces_the_phase_6_failure(self):
        with self.assertRaisesRegex(RuntimeError, "client has been closed"):
            FakeClient().models.generate_content(model="m", contents="hi")


if __name__ == "__main__":
    unittest.main()
