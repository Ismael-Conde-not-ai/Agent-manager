"""Phase 5 step 3: one valid, traceable record per step (M5, M7, M10)."""

import asyncio
import unittest
from unittest.mock import Mock

from agents.agent import AIagent
from agents.executor_agent import ExecutorAgent
from core.contracts import EvaluationResult
from core.orchestrator import Orchestrator
from core.workflow_context import current_workflow_id, workflow_scope
from integrations.execution_service import ToolExecutionService
from memory.agent_memory import agent_memory_file
from memory.experience_memory import MAX_FIELD_CHARS, validate_experience
from memory_test_support import MemoryTestCase
from tools.registry import ToolRegistry
from tools.rest import rest

VALID = {"goal": "g", "action": "work", "success": True}


class TestValidation(unittest.TestCase):

    def test_required_fields(self):
        for broken in ({"success": True}, {"action": "", "success": True},
                       {"action": "work"}, {"action": "work", "success": "maybe"},
                       {"action": "work", "success": 1}):
            with self.subTest(experience=broken):
                with self.assertRaises(ValueError):
                    validate_experience(broken)

    def test_unknown_fields_are_refused(self):
        with self.assertRaisesRegex(ValueError, "Unknown experience fields"):
            validate_experience({**VALID, "password": "x"})

    def test_long_text_is_cut(self):
        entry = validate_experience({**VALID, "result": "R" * 200_000, "lesson": "L" * 1000})

        self.assertEqual(len(entry["result"]), MAX_FIELD_CHARS + len(" [truncated]"))
        self.assertTrue(entry["lesson"].endswith(" [truncated]"))

    def test_typed_fields(self):
        for broken in ({"source": "web"}, {"energy": True}, {"energy": "high"},
                       {"agent": 5}, {"goal": ["list"]}):
            with self.subTest(field=broken):
                with self.assertRaises(ValueError):
                    validate_experience({**VALID, **broken})

    def test_none_values_are_left_out(self):
        self.assertNotIn("error", validate_experience({**VALID, "error": None}))



class TestRecord(MemoryTestCase):

    def test_record_refuses_invalid_experiences(self):
        with self.assertRaises(ValueError):
            self.manager.record_experience({"action": "work", "success": "maybe"})

        self.assertEqual(self.manager.experience.count(), 0)


class LegacyAgentCase(MemoryTestCase):

    def make_agent(self, executor=None):
        registry = ToolRegistry()
        registry.register("rest", rest)
        agent = AIagent(
            "Alpha", "rest well", 50, "idle",
            knowledge_base=Mock(), memory_manager=self.manager,
            tool_registry=registry, executor_agent=executor,
            memory_path=agent_memory_file("Alpha", data_dir=str(self.dir)),
        )
        agent.reflect_on_action = lambda memory: "Rest when energy is low."
        return agent, registry


class TestOneRecordPerStep(LegacyAgentCase):

    def test_with_the_executor(self):
        registry = ToolRegistry()
        registry.register("rest", rest)
        executor = ExecutorAgent(tool_execution_service=ToolExecutionService(registry, None))
        agent, _ = self.make_agent(executor)

        agent.execute_tool("rest")

        experiences = self.manager.get_experiences()
        self.assertEqual(len(experiences), 1)
        self.assertEqual(experiences[0]["lesson"], "Rest when energy is low.")
        self.assertEqual(experiences[0]["source"], "local")
        self.assertEqual(experiences[0]["agent"], "Alpha")

    def test_without_the_executor(self):
        agent, _ = self.make_agent()

        agent.execute_tool("rest")

        experiences = self.manager.get_experiences()
        self.assertEqual(len(experiences), 1)
        self.assertEqual(experiences[0]["action"], "rest")


class TestTraceability(MemoryTestCase):

    def executor(self):
        registry = ToolRegistry()
        registry.register("rest", rest)
        return ExecutorAgent(tool_execution_service=ToolExecutionService(registry, None))

    def agent(self):
        agent = Mock()
        agent.name = "Alpha"
        agent.goal = "rest well"
        agent.energy = 50
        agent.memory_manager = self.manager
        return agent

    def test_executor_records_agent_and_workflow(self):
        async def run():
            with workflow_scope("wf-1"):
                await self.executor().execute_step({"step": 1, "action": "rest"}, self.agent())
            await self.executor().execute_step({"step": 1, "action": "rest"}, self.agent())

        asyncio.run(run())

        inside, outside = self.manager.get_experiences()
        self.assertEqual((inside["agent"], inside["workflow_id"]), ("Alpha", "wf-1"))
        self.assertNotIn("workflow_id", outside)
        self.assertIsNone(current_workflow_id())

    def make_orchestrator(self):
        research = Mock()
        research.research.return_value = "evidence"
        planner = Mock()
        planner.create_plan.return_value = "plan"
        planner.parse_plan.return_value = [{"step": 1, "action": "rest", "description": "rest"}]
        planner.validate_plan.return_value = (True, None)
        evaluator = Mock()
        evaluator.evaluate.return_value = EvaluationResult(success=True, evaluation="ok")
        return Orchestrator(agents={
            "ResearchAgent": research, "PlannerAgent": planner,
            "ExecutorAgent": self.executor(), "EvaluatorAgent": evaluator,
        })

    def test_workflow_result_and_its_experiences_share_an_id(self):
        orchestrator = self.make_orchestrator()

        async def run_two():
            return await asyncio.gather(
                orchestrator.run("goal one", self.agent(), max_retries=0),
                orchestrator.run("goal two", self.agent(), max_retries=0),
            )

        first, second = asyncio.run(run_two())

        self.assertNotEqual(first.workflow_id, second.workflow_id)
        by_goal = {e["goal"]: e["workflow_id"] for e in self.manager.get_experiences()}
        self.assertEqual(by_goal, {"goal one": first.workflow_id, "goal two": second.workflow_id})


if __name__ == "__main__":
    unittest.main()
