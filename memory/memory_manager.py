from memory.experience_memory import ExperienceMemory
from memory.persistent_memory import PersistentMemory
from memory.working_memory import WorkingMemory
import os

from core.storage import data_path


class MemoryManager:
    """
    A class that manages different types of memory: working, persistent, and experience.
    """
    def __init__(self, persistent=None, experience=None, data_dir=None):
        """
        persistent, experience: the stores to use. Defaults live in data_dir,
        or in data/ (AGENT_DATA_DIR when set). Tests pass a temp data_dir.
        """
        def path(name):
            return os.path.join(data_dir, name) if data_dir else data_path(name)

        self.working = WorkingMemory()
        self.persistent =  (
            persistent
            if persistent is not None
            else PersistentMemory(path=path("agent_persistent_memory.json"))
        )
        self.experience = (
            experience
            if experience is not None
            else ExperienceMemory(path=path("agent_experience_memory.json"))
        )

    def remember(self, content):
        """
        Store content in working memory...
        """
        self.working.add(content)

    def get_working_memory(self):
        """
        Retrieve all items from working memory...
        """
        return self.working.get_all()

    def clear_working_memory(self):
        """
        Clear all items from working memory...
        """
        self.working.clear()

    def remember_persistently(self, key, value):
        """
        Store a key-value pair in persistent memory...
        """
        self.persistent.remember(key, value)

    def recall_persistently(self, key):
        """
        Retrieve a value from persistent memory by key...
        """
        return self.persistent.recall(key)

    def forget_persistently(self, key):
        """
        Remove a key-value pair from persistent memory...
        """
        return self.persistent.forget(key)

    def get_persistent_memories(self):
        """
        Retrieve all items from persistent memory...
        """
        return self.persistent.get_all()

    def persistent_memory_count(self):
        """
        Get the count of items in persistent memory...
        """
        return self.persistent.count()

    def record_experience(self, experience):
        """
        Store an experience in experience memory...
        """
        return self.experience.record(experience)

    def search_experiences(self, query="", limit=5, success=None, action=None):
        """
        Search for experiences in experience memory based on a query...
        """
        return self.experience.search(query=query, limit=limit, success=success, action=action)

    def list_experiences(self, limit=100, offset=0, **filters):
        """(total, page) of experiences matching the filters, newest first."""
        return self.experience.find(limit=limit, offset=offset, **filters)

    def delete_experience(self, experience_id):
        return self.experience.delete(experience_id)

    def delete_experiences(self, **filters):
        return self.experience.delete_where(**filters)

    def get_experiences(self):
        """
        Retrieve all experiences from experience memory...
        """
        return self.experience.get_all()