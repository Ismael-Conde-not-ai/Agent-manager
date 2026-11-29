from core.storage import atomic_write_json, project_path
from knowledge.bookkeeping import load_json_or_quarantine
from datetime import datetime


# Most events kept in knowledge_events.json.
MAX_EVENTS = 1000


class DocumentEvents:

    def __init__(
        self,
        path=None
    ):

        self.path = path if path is not None else project_path("data", "knowledge_events.json")
        self.events = []

        self.load()

    def load(self):
        """Load from the JSON file; a damaged file is quarantined."""
        self.events = load_json_or_quarantine(self.path, list, "knowledge_events.json")

    def save(self):
        """Atomically save to the JSON file."""
        atomic_write_json(self.path, self.events)

    def add_event(
        self,
        event_type,
        source,
        details=None
    ):

        event = {
            "event": event_type,
            "source": source,
            "created_at": datetime.now().astimezone().isoformat(),
            "details": details or {}
        }

        self.events.append(event)
        # Keep the newest MAX_EVENTS; older ones are dropped.
        del self.events[:-MAX_EVENTS]

        self.save()

        return event

    def get_events(
        self,
        source=None
    ):

        if source is None:

            return self.events

        return [
            event
            for event in self.events
            if event["source"] == source
        ]