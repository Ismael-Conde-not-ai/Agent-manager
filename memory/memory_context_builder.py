import json

from core.logger import logger
from core.storage import project_path


def load_prompt_keys(path):
    """The persistent memory keys allowed into prompts.

    The file looks like {"prompt_keys": ["preferred_language"]}. A missing
    or invalid file allows none (an invalid one is logged).
    """
    try:
        with open(path, "r", encoding="utf-8") as file:
            keys = json.load(file).get("prompt_keys")
    except FileNotFoundError:
        return set()
    except (OSError, ValueError, AttributeError) as error:
        logger.error("[MEMORY] Could not read %s (%s)", path, type(error).__name__)
        return set()
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        logger.error("[MEMORY] %s: 'prompt_keys' must be a list of strings", path)
        return set()
    return set(keys)


class MemoryContextBuilder:
    """Build a concise context from relevant agent memories.

    Relevant experiences always go in. Persistent memories go in only for
    keys listed in config/memory.json ("prompt_keys"), so stale or private
    keys never reach a prompt by default.
    """

    def __init__(
        self,
        memory_manager,
        max_experiences=3,
        max_chars=4000,
        prompt_keys=None,
        config_path=None,
    ):
        """
        prompt_keys: persistent keys allowed into the context; None reads
        them from config_path (default config/memory.json) on each build.
        """
        if max_experiences < 0:
            raise ValueError("max_experiences cannot be negative")

        if max_chars < 1:
            raise ValueError("max_chars must be positive")

        self.memory_manager = memory_manager
        self.max_experiences = max_experiences
        self.max_chars = max_chars
        self.prompt_keys = set(prompt_keys) if prompt_keys is not None else None
        self.config_path = (
            config_path
            if config_path is not None
            else project_path("config", "memory.json")
        )

    def build(self, goal):
        if not isinstance(goal, str) or not goal.strip():
            return ""

        lines = []

        experiences = self.memory_manager.search_experiences(
            query=goal,
            limit=self.max_experiences,
        )

        if experiences:
            lines.append("Relevant past experiences:")

            for experience in experiences:
                goal_text = experience.get("goal", "Unknown goal")
                action = experience.get("action", "Unknown action")
                success = experience.get("success", "Unknown")
                result = experience.get("result", "")
                error = experience.get("error", "")
                lesson = experience.get("lesson", "")
                source = experience.get("source")

                line = (
                    f"- Goal: {goal_text}; "
                    f"Action: {action}; "
                    f"Success: {success}; "
                    f"Result: {result}"
                )
                if source:
                    line += f"; Source: {source} tool"
                lines.append(line)

                if error:
                    lines.append(f"  Error: {error}")

                if lesson:
                    lines.append(f"  Lesson: {lesson}")

        allowed = (
            self.prompt_keys
            if self.prompt_keys is not None
            else load_prompt_keys(self.config_path)
        )
        persistent_memories = {
            key: value
            for key, value in self.memory_manager.get_persistent_memories().items()
            if key in allowed
        }

        if persistent_memories:
            lines.append("Persistent memories:")

            for key, value in persistent_memories.items():
                lines.append(f"- {key}: {value}")

        if not lines:
            return ""

        # Add complete lines while respecting the character limit.
        context_lines = []
        used_chars = 0

        for line in lines:
            extra_chars = len(line) + (1 if context_lines else 0)

            if used_chars + extra_chars > self.max_chars:
                break

            context_lines.append(line)
            used_chars += extra_chars

        return "\n".join(context_lines)

