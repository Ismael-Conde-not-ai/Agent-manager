"""Phase 6 step 5: metrics and LLM call logging (O6, O7)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import asyncio
import threading
import unittest
from unittest.mock import Mock, patch

from api import api_client
from api.server import app
from core.exceptions import ToolExecutionError, ValidationError
from core.metrics import Metrics, metrics
from integrations.execution_service import ToolExecutionService
from test_log_correlation import orchestrator
from tools.registry import ToolRegistry


def series(name, **labels):
    """The snapshot entries of name whose labels include labels."""
    wanted = {k: str(v) for k, v in labels.items()}
    return [
        entry for entry in metrics.snapshot()["metrics"].get(name, [])
        if wanted.items() <= entry["labels"].items()
    ]


class MetricsTestCase(unittest.TestCase):

    def setUp(self):
        metrics.reset()


class TestRegistry(unittest.TestCase):

    def test_counts_and_percentiles(self):
        registry = Metrics(window=100)
        for value in range(1, 101):
            registry.observe("calls", value, outcome="ok")

        entry = registry.snapshot()["metrics"]["calls"][0]

        self.assertEqual(entry["labels"], {"outcome": "ok"})
        self.assertEqual(entry["count"], 100)
        self.assertEqual((entry["p50_ms"], entry["p95_ms"], entry["max_ms"]), (50.0, 95.0, 100.0))

    def test_window_bounds_memory_but_not_the_count(self):
        registry = Metrics(window=10)
        for value in range(1000):
            registry.observe("calls", value)

        entry = registry.snapshot()["metrics"]["calls"][0]
        self.assertEqual(entry["count"], 1000)
        self.assertGreaterEqual(entry["p50_ms"], 990)

    def test_timer_records_outcomes(self):
        registry = Metrics()
        with registry.timer("work"):
            pass
        with self.assertRaises(KeyError):
            with registry.timer("work"):
                raise KeyError("x")

        outcomes = {e["labels"]["outcome"] for e in registry.snapshot()["metrics"]["work"]}
        self.assertEqual(outcomes, {"ok", "error:KeyError"})

    def test_threads(self):
        registry = Metrics()
        threads = [threading.Thread(target=lambda: [registry.observe("x", 1) for _ in range(1000)])
                   for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(registry.snapshot()["metrics"]["x"][0]["count"], 8000)


class TestInstrumentation(MetricsTestCase):

    def test_http_requests_use_the_route_template(self):
        make_client(app).delete("/memory/experiences/some-specific-id")

        entries = series("http_requests", route="/memory/experiences/{experience_id}", status=404)
        self.assertEqual(entries[0]["count"], 1)
        self.assertFalse(series("http_requests", route="/memory/experiences/some-specific-id"))

    def test_workflows_by_outcome(self):
        asyncio.run(orchestrator(0).run("goal", Mock(), max_retries=0))

        self.assertEqual(series("workflows", outcome="success", error="-")[0]["count"], 1)

    def test_tool_calls_by_tool_and_outcome(self):
        registry = ToolRegistry()
        registry.register("rest", lambda agent: "rested")
        registry.register("broken", Mock(side_effect=RuntimeError("x")))
        service = ToolExecutionService(registry, None)

        async def run():
            await service.execute("rest", agent=Mock())
            with self.assertRaises(ToolExecutionError):
                await service.execute("broken", agent=Mock())
            with self.assertRaises(ValidationError):
                await service.execute("missing", agent=Mock())

        asyncio.run(run())

        self.assertEqual(series("tool_calls", tool="rest", source="local", outcome="ok")[0]["count"], 1)
        self.assertTrue(series("tool_calls", tool="broken", outcome="local_tool_failed"))
        self.assertTrue(series("tool_calls", tool="missing", source="unknown", outcome="unknown_tool"))


class TestLlmCalls(MetricsTestCase):

    def client(self, reply=None, error=None):
        client = Mock()
        if error:
            client.models.generate_content.side_effect = error
        else:
            client.models.generate_content.return_value = Mock(text=reply)
        return patch.object(api_client, "_gemini_client", return_value=client)

    def test_success_is_logged_and_counted(self):
        with self.client(reply="answer"), self.assertLogs("agent.llm", "INFO") as logs:
            self.assertEqual(api_client.geminiAI("secret prompt text"), "answer")

        self.assertIn("LLM call gemini gemini-3-flash-preview ok in", logs.output[0])
        self.assertIn("prompt 18 chars, reply 6 chars", logs.output[0])
        self.assertNotIn("secret prompt text", logs.output[0])
        self.assertEqual(series("llm_calls", provider="gemini", outcome="ok")[0]["count"], 1)

    def test_failure_is_logged_counted_and_raised(self):
        with self.client(error=TimeoutError("slow")), self.assertLogs("agent.llm", "WARNING") as logs:
            with self.assertRaises(TimeoutError):
                api_client.geminiAI("prompt")

        self.assertRegex(logs.output[0], r"failed after \d+ms: TimeoutError")
        self.assertTrue(series("llm_calls", outcome="error:TimeoutError"))


class TestStatsRoute(MetricsTestCase):

    def test_route(self):
        client = make_client(app)
        client.get("/")

        body = client.get("/system/stats").json()

        self.assertIn("since", body)
        self.assertTrue(any(e["labels"]["route"] == "/" for e in body["metrics"]["http_requests"]))
        self.assertEqual(make_client(app, headers={}).get("/system/stats").status_code, 401)


if __name__ == "__main__":
    unittest.main()
