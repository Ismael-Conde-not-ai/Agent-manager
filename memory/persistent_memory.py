import json
import os
import threading

from core.logger import logger
from core.storage import atomic_write_json, data_path, quarantine_file


class PersistentMemory:
    """
    A class that represents a persistent memory storage system.
    """
    def __init__(self, path=None):
        """
        Initializes the PersistentMemory instance with a specified file path.
        Args:
            path (str): The file path where the memory will be stored.
        """
        # The same file MemoryManager uses (memory.json was the legacy
        # AIagent file, which this class must never read).
        self.path = (
            path if path is not None else data_path("agent_persistent_memory.json")
        )
        self.memories = {}
        # One change-and-save at a time (the API runs sync routes in a
        # thread pool).
        self._lock = threading.RLock()

        self.load()

    def load(self):
        """
        Loads the memory from the specified file path.
        If the file does not exist, it initializes an empty memory.
        """
        if not os.path.exists(self.path):
            self.memories = {}
            return

        try:
            with open(self.path, "r", encoding="utf-8") as file:
                data = json.load(file)
            if not isinstance(data, dict):
                raise TypeError("Memory file must contain JSON object")
            self.memories = data
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
            # Keep the unreadable file for inspection and start empty, so a
            # damaged file cannot stop the application from starting.
            moved_to = quarantine_file(self.path)
            logger.warning(
                "[MEMORY] Invalid memory file moved to %s", moved_to
            )
            self.memories = {}

    def save(self):
        """
        Saves the current memory to the specified file path.
        """
        with self._lock:
            atomic_write_json(self.path, dict(self.memories))

    def remember(self, key, value):
        """
        Stores a key-value pair in the memory.
        """
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Memory key must be a non-empty string")

        with self._lock:
            self.memories[key] = value
            self.save()

        
    def recall(self, key):
        """
        Retrieves the value associated with a key from the memory.
        Returns None if the key does not exist.
        """
        return self.memories.get(key)
    
    def forget(self, key):
        """
        Removes a key-value pair from the memory.
        Returns True if the key exists and is removed, False otherwise.
        """
        with self._lock:
            if key not in self.memories:
                return False

            del self.memories[key]
            self.save()
            return True

    def get_all(self):
        """
        Returns a copy of all key-value pairs in the memory.
        """
        with self._lock:
            return self.memories.copy()

    def contains(self, key):
        """
        Checks if a key exists in the memory.
        Returns True if the key exists, False otherwise.
        """
        return key in self.memories

    def count(self):
        """
        Returns the number of key-value pairs in the memory.
        """
        return len(self.memories)