import json
import os

from core.storage import atomic_write_json, project_path
from datetime import datetime


class DocumentEvents:

    def __init__(
        self,
        path=None
    ):

        self.path = path if path is not None else project_path("data", "knowledge_events.json")
        self.events = []

        self.load()

    def load(self):

        if not os.path.exists(self.path):

            self.events = []

            return

        try:

            with open(
                self.path,
                "r",
                encoding="utf-8"
            ) as file:

                self.events = json.load(file)

        except Exception:

            self.events = []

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