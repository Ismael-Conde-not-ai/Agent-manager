"""Phase 6 step 2: request and workflow ids on every log line (O2)."""

from api_test_support import make_client  # noqa: I001  (must run before the app starts)

import asyncio
import io
import logging
import unittest
from unittest.mock import Mock, patch

from api.server import app, manager
from core.contracts import EvaluationResult
from core.logger import prepare_handler
from core.orchestrator import Orchestrator


class CapturedLog(unittest.TestCase):
    """Collects formatted lines from the "agent" logger, as the file gets them."""

    def setUp(self):
        self.stream = io.StringIO()
        handler = prepare_handler(logging.StreamHandler(self.stream))
        target = logging.getLogger("agent")
        old_level = target.level
        target.setLevel(logging.INFO)
        target.addHandler(handler)
        self.addCleanup(target.removeHandler, handler)
        self.addCleanup(target.setLevel, old_level)

    def lines(self, containing=""):
        return [line for line in self.stream.getvalue().splitlines() if containing in line]


def orchestrator(delay):
    research = Mock()
    research.research.return_value = "evidence"
    planner = Mock()
    planner.create_plan.return_value = "plan"
    planner.parse_plan.return_value = [{"step": 1, "action": "work", "description": "d"}]
    planner.validate_plan.return_value = (True, None)
    executor = Mock()

    async def execute_plan(plan, agent, goal=None):
        await asyncio.sleep(delay)
        return {"success": True, "results": []}

    executor.execute_plan.side_effect = execute_plan
    evaluator = Mock()
    evaluator.evaluate.return_value = EvaluationResult(success=True, evaluation="ok")
    return Orchestrator(agents={"ResearchAgent": research, "PlannerAgent": planner,
                                "ExecutorAgent": executor, "EvaluatorAgent": evaluator})


class TestWorkflowIds(CapturedLog):

    def test_concurrent_runs_can_be_told_apart(self):
        async def run_both():
            return await asyncio.gather(
                orchestrator(0.2).run("goal A", Mock(), max_retries=0),
                orchestrator(0.1).run("goal B", Mock(), max_retries=0),
            )

        first, second = asyncio.run(run_both())

        orchestrator_lines = self.lines("[ORCHESTRATOR]")
        self.assertTrue(orchestrator_lines)
        for result, goal in ((first, "goal A"), (second, "goal B")):
            own = [line for line in orchestrator_lines if f"wf={result.workflow_id}]" in line]
            self.assertTrue(any(f"Starting task: '{goal}'" in line for line in own))
            self.assertTrue(any("Goal achieved" in line for line in own))
        self.assertTrue(all(" wf=-]" not in line for line in orchestrator_lines))

    def test_lines_outside_a_workflow_say_so(self):
        logging.getLogger("agent").info("outside")

        self.assertIn("[req=- wf=-] outside", self.lines("outside")[0])


class TestRequestIds(CapturedLog):

    def request_line(self, request_id):
        return [line for line in self.lines("GET /") if f"[req={request_id} " in line]

    def test_client_id_is_used_and_returned(self):
        response = make_client(app).get("/", headers={"X-Request-ID": "abc-123"})

        self.assertEqual(response.headers["X-Request-ID"], "abc-123")
        self.assertEqual(len(self.request_line("abc-123")), 1)

    def test_missing_or_unsafe_ids_are_replaced(self):
        for header in ({}, {"X-Request-ID": "bad id with spaces"}, {"X-Request-ID": "x" * 65}):
            with self.subTest(header=header):
                returned = make_client(app).get("/", headers=header).headers["X-Request-ID"]
                self.assertRegex(returned, r"^[0-9a-f]{16}$")

    def test_lines_written_inside_the_request_carry_its_id(self):
        with patch.object(manager, "list_agents", side_effect=RuntimeError("boom")):
            response = make_client(app).get("/orchestrator/status")

        request_id = response.headers["X-Request-ID"]
        error_lines = self.lines("Unexpected error")
        self.assertEqual(len(error_lines), 1)
        self.assertIn(f"[req={request_id} ", error_lines[0])
        self.assertIn(response.json()["error"]["error_id"], error_lines[0])


if __name__ == "__main__":
    unittest.main()
