from core.storage import atomic_write_json, project_path
from knowledge.bookkeeping import load_json_or_quarantine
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
        """Load from the JSON file; a damaged file is quarantined."""
        self.history = load_json_or_quarantine(self.path, dict, "document_history.json")

    def save(self):
        """Atomically save to the JSON file."""
        atomic_write_json(self.path, self.history)

    def add_version(self, source, file_hash, chunk_count):
        """Adds a new version entry for a document source."""
        if source not in self.history:
            self.history[source] = []

        versions = self.history[source]

        # Re-indexing unchanged content is not a new version.
        if versions and versions[-1].get("file_hash") == file_hash:
            return versions[-1]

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
                    