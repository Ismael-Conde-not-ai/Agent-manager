"""Memory reaching the planner: context builder and planner prompts."""

import unittest
from unittest.mock import patch

from agents.planner_agent import PlannerAgent
from memory.memory_context_builder import MemoryContextBuilder
from memory_test_support import MemoryTestCase

GOAL = "Prepare a factual summary explaining how AI agents use planning."
LESSON = (
    "For factual summaries, use search_knowledge before work. "
    "Base the summary on retrieved evidence and avoid unsupported claims."
)
PLAN = """[
    {"step": 1, "action": "search_knowledge", "description": "Research first."},
    {"step": 2, "action": "work", "description": "Write the summary."}
]"""


class TestContextBuilder(MemoryTestCase):

    def test_experiences_and_persistent_memories(self):
        self.manager.record_experience({
            "goal": "Research RAG architecture", "action": "search_knowledge",
            "success": True, "result": "Found relevant documents",
            "lesson": "Search the knowledge base before answering",
        })
        self.manager.remember_persistently("preferred_language", "English")

        context = MemoryContextBuilder(
            self.manager, prompt_keys=["preferred_language"]
        ).build("Research RAG architecture")

        self.assertIn("Relevant past experiences:", context)
        self.assertIn("search_knowledge", context)
        self.assertIn("Lesson: Search the knowledge base", context)
        self.assertIn("Persistent memories:", context)
        self.assertIn("preferred_language", context)

    def test_character_limit_and_empty_goal(self):
        for i in range(10):
            self.manager.record_experience({"goal": "Research AI planning", "action": "work",
                                            "success": True, "result": "x" * 100})

        builder = MemoryContextBuilder(self.manager, max_experiences=3, max_chars=250)

        self.assertLessEqual(len(builder.build("Research AI planning")), 250)
        self.assertEqual(builder.build(""), "")

    def test_invalid_settings(self):
        with self.assertRaises(ValueError):
            MemoryContextBuilder(self.manager, max_experiences=-1)
        with self.assertRaises(ValueError):
            MemoryContextBuilder(self.manager, max_chars=0)


class TestPlannerLearns(MemoryTestCase):

    def record_failure(self, manager):
        manager.record_experience({
            "goal": GOAL, "action": "work", "success": False,
            "result": "The summary contained unsupported claims.",
            "error": "Research was skipped before writing.",
            "lesson": LESSON,
        })

    def test_failed_experience_reaches_the_prompt(self):
        self.record_failure(self.manager)
        planner = PlannerAgent(memory_manager=self.manager)

        with patch("agents.planner_agent.geminiAI", return_value=PLAN) as llm:
            plan = planner.parse_plan(planner.create_plan(GOAL))

        prompt = llm.call_args.args[0]
        self.assertIn(LESSON, prompt)
        self.assertIn("Success: False", prompt)
        self.assertIn("Research was skipped before writing.", prompt)
        self.assertEqual([step["action"] for step in plan], ["search_knowledge", "work"])

    def test_lesson_survives_a_restart_into_the_prompt(self):
        self.record_failure(self.manager)

        restarted = self.make_manager()
        planner = PlannerAgent(memory_manager=restarted)
        with patch("agents.planner_agent.geminiAI", return_value=PLAN) as llm:
            planner.create_plan(GOAL)

        self.assertIs(planner.memory_manager, restarted)
        self.assertIn(LESSON, planner.memory_context_builder.build(GOAL))
        self.assertIn(LESSON, llm.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
