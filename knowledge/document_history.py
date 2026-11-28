import json
import os

from core.storage import atomic_write_json, project_path
from datetime import datetime


class DocumentHistory:
    """
    A class to manage the history of document versions.
    """
    def __init__(self, path=None):
        self.path = path if path is not None else project_path("data", "document_history.json")
        self.history = {}

        self.load()

    def load(self):
        if not os.path.exists(self.path):                
            self.history = {}
            return

        try:
            with open(self.path, "r", encoding="utf-8") as file:
                self.history = json.load(file)
        except Exception:
            self.history = {}

    def save(self):
        """Atomically save to the JSON file."""
        atomic_write_json(self.path, self.history)

    def add_version(self, source, file_hash, chunk_count):
        """Adds a new version entry for a document source."""
        if source not in self.history:
            self.history[source] = []

        versions = self.history[source]

        version_number = len(versions) + 1

        version = {
            "version": version_number,
            "file_hash": file_hash,
            "chunk_count": chunk_count,
            "created_at": datetime.now().astimezone().isoformat()
        }

        versions.append(version)

        self.save()

        return version

    def get_history(self, source):
        """Returns the version history for a given document source."""
        return self.history.get(source, [])

    def get_latest_version(self, source):
        """Returns the latest version entry for a document source."""
        versions = self.get_history(source)
        if not versions:
            return None
        return versions[-1]
                    