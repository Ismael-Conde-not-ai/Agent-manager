import datetime
import json
import os
import re
import threading
from uuid import uuid4

from core.limits import memory_max_age_days
from core.logger import logger
from core.storage import atomic_write_json, data_path, quarantine_file

# Oldest experiences are dropped beyond this many entries.
DEFAULT_MAX_EXPERIENCES = 1000
# Longest result, error or lesson stored; longer text is cut.
MAX_FIELD_CHARS = 500
# A failure older than this counts half when ranking: the cause (a server
# that was down, a bug since fixed) has likely changed.
STALE_FAILURE_DAYS = 30
STALE_FAILURE_WEIGHT = 0.5
# Fields that make two experiences the same for search results.
_CONTENT_FIELDS = ("goal", "action", "success", "result", "error", "lesson")

# The fields an experience may have, and the longest goal/action/id kept.
_TEXT_FIELDS = ("result", "error", "lesson")
_ALLOWED_FIELDS = {
    "goal", "action", "success", "result", "error", "lesson",
    "energy", "source", "agent", "workflow_id",
}
_SHORT_LIMITS = {"goal": 2000, "action": 200, "agent": 100, "workflow_id": 100}


def _cut(text, limit):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + " [truncated]"


def validate_experience(experience):
    """Return a checked copy of an experience, or raise ValueError.

    `action` (non-empty text) and `success` (a bool) are required. Unknown
    fields are refused. result, error and lesson are cut to
    MAX_FIELD_CHARS; `source` is "local" or "mcp".
    """
    if not isinstance(experience, dict):
        raise TypeError("Experience must be a dictionary")
    unknown = set(experience) - _ALLOWED_FIELDS
    if unknown:
        raise ValueError(f"Unknown experience fields: {sorted(unknown)}")

    entry = {}
    action = experience.get("action")
    if not isinstance(action, str) or not action.strip():
        raise ValueError("Experience 'action' must be non-empty text")
    if not isinstance(experience.get("success"), bool):
        raise ValueError("Experience 'success' must be true or false")

    for key, value in experience.items():
        if value is None:
            continue
        if key in _TEXT_FIELDS:
            entry[key] = _cut(value, MAX_FIELD_CHARS)
        elif key in _SHORT_LIMITS:
            if not isinstance(value, str):
                raise ValueError(f"Experience '{key}' must be text")
            entry[key] = _cut(value, _SHORT_LIMITS[key])
        elif key == "energy":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("Experience 'energy' must be a number")
            entry[key] = value
        elif key == "source":
            if value not in ("local", "mcp"):
                raise ValueError("Experience 'source' must be 'local' or 'mcp'")
            entry[key] = value
        else:
            entry[key] = value
    return entry


def _older_than(experience, cutoff):
    try:
        created = datetime.datetime.fromisoformat(experience.get("created_at", ""))
    except (TypeError, ValueError):
        return False  # no usable date: keep it
    if created.tzinfo is None:
        created = created.replace(tzinfo=datetime.UTC)
    return created < cutoff


def _matches(experience, filters):
    for key, value in filters.items():
        if value is None:
            continue
        if key == "goal":
            if str(value).lower() not in str(experience.get("goal", "")).lower():
                return False
        elif experience.get(key) != value:
            return False
    return True


class ExperienceMemory:
    """
    A class that represents an experience memory storage system.
    """
    def __init__(
        self,
        path=None,
        max_experiences=DEFAULT_MAX_EXPERIENCES,
        max_age_days=None,
    ):
        """
        max_age_days: experiences older than this are dropped on load
        (default AGENT_MEMORY_MAX_AGE_DAYS; off when unset or 0).
        """
        self.path = (
            path
            if path is not None
            else data_path("agent_experience_memory.json")
        )
        if max_experiences < 1:
            raise ValueError("max_experiences must be positive")
        self.max_experiences = max_experiences
        self.max_age_days = max_age_days
        self.experiences = []
        # One change-and-save at a time (the API runs sync routes in a
        # thread pool).
        self._lock = threading.RLock()

        self.load()

    def load(self):
        """
        Loads the experiences from the specified file path.
        If the file does not exist, it initializes an empty experience memory.
        """
        if not os.path.exists(self.path):
            self.experiences = []
            return

        # An empty file represents an empty experience history.
        if os.path.getsize(self.path) == 0:
            self.experiences = []
            self.save()
            return

        try:
            with open(self.path, "r", encoding="utf-8") as file:
                data = json.load(file)
            if not isinstance(data, list):
                raise TypeError("Experience memory file must contain a JSON list")
            self.experiences = data
            self._drop_expired()
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
            # Keep the unreadable file for inspection and start empty.
            moved_to = quarantine_file(self.path)
            logger.warning(
                "[MEMORY] Invalid experience file moved to %s", moved_to
            )
            self.experiences = []

    def _drop_expired(self):
        """Remove experiences older than the age limit, if one is set."""
        max_age = (
            self.max_age_days
            if self.max_age_days is not None
            else memory_max_age_days()
        )
        if not max_age:
            return
        cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=max_age)
        kept = [e for e in self.experiences if not _older_than(e, cutoff)]
        dropped = len(self.experiences) - len(kept)
        if dropped:
            self.experiences = kept
            self.save()
            logger.info(
                "[MEMORY] Dropped %d experiences older than %g days", dropped, max_age
            )

    def find(self, limit=100, offset=0, **filters):
        """Experiences matching every filter, newest first.

        Filters: goal (text contained, any case), action, source, success,
        agent, workflow_id. Returns (total matching, the requested page).
        """
        with self._lock:
            matching = [e.copy() for e in reversed(self.experiences) if _matches(e, filters)]
        return len(matching), matching[offset:offset + limit]

    def delete(self, experience_id):
        """Delete one experience by id. False if there is none."""
        with self._lock:
            for index, experience in enumerate(self.experiences):
                if experience.get("id") == experience_id:
                    del self.experiences[index]
                    self.save()
                    return True
        return False

    def delete_where(self, **filters):
        """Delete every experience matching all filters; returns how many.

        At least one filter is required, so nothing is wiped by mistake.
        """
        if not any(value is not None for value in filters.values()):
            raise ValueError("delete_where needs at least one filter")
        with self._lock:
            kept = [e for e in self.experiences if not _matches(e, filters)]
            deleted = len(self.experiences) - len(kept)
            if deleted:
                self.experiences = kept
                self.save()
        return deleted

    def save(self):
        """
        Saves the current experiences to the specified file path.
        """
        with self._lock:
            atomic_write_json(self.path, list(self.experiences))

    def record(self, experience):
        """
        Records a new experience in the memory.
        Each experience is stored as a dictionary with a unique ID and timestamp.
        """
        entry = validate_experience(experience)
        entry["id"] = str(uuid4())
        entry["created_at"] = datetime.datetime.now(datetime.UTC).isoformat()
        with self._lock:
            self.experiences.append(entry)
            if len(self.experiences) > self.max_experiences:
                del self.experiences[: len(self.experiences) - self.max_experiences]
            self.save()
        return entry
    
    def get_all(self):
        """
        Retrieves all recorded experiences.
        """
        with self._lock:
            return [experience.copy() for experience in self.experiences]

    
    def search(self, query="", limit=5, success=None, action=None):
        """
        Searches for experiences that match the given query.

        Ranked by the share of query words found; failures older than
        STALE_FAILURE_DAYS count half; ties go to the newest. Identical
        experiences are returned once (the newest).
        """
        if limit < 1:
            return []
        stale_before = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
            days=STALE_FAILURE_DAYS
        )

        stopwords = {
            "a", "an", "the", "about", "and", "or", "of",
            "to", "in", "on", "for", "with", "by", "from",
            "is", "are", "was", "were", "how", "what",
            "when", "where", "why", "who", "do", "does",
            "did", "can", "could", "should", "would",
            "i", "you", "we", "they", "it", "this", "that",
            "be", "as", "at", "before", "after"
        }

        def tokenize(text):
            words = re.findall(r"\b[a-z0-9]+\b", str(text).lower())
            return {
                word for word in words
                if word not in stopwords and len(word) > 1
            }

        query_terms = tokenize(query)
        matches = []
        with self._lock:
            snapshot = list(self.experiences)

        for index, experience in enumerate(snapshot):
            if success is not None and experience.get("success") != success:
                continue

            if action is not None and experience.get("action") != action:
                continue

            searchable_fields = [
                experience.get("goal", ""),
                experience.get("action", ""),
                experience.get("result", ""),
                experience.get("error", ""),
                experience.get("lesson", "")
            ]

            searchable_terms = tokenize(
                " ".join(str(value) for value in searchable_fields)
            )

            if query_terms:
                matched_terms = query_terms & searchable_terms
                score = len(matched_terms) / len(query_terms)

                # Exigir coincidencia suficiente para considerar
                # una experiencia relevante.
                if not matched_terms or score < 0.30:
                    continue
            else:
                score = 0

            if experience.get("success") is False and _older_than(experience, stale_before):
                score *= STALE_FAILURE_WEIGHT

            matches.append({
                "experience": experience,
                "score": score,
                "position": index
            })

        matches.sort(
            key=lambda item: (item["score"], item["position"]),
            reverse=True
        )

        results = []
        seen = set()
        for item in matches:
            content = tuple(str(item["experience"].get(f)) for f in _CONTENT_FIELDS)
            if content in seen:
                continue
            seen.add(content)
            results.append(item["experience"].copy())
            if len(results) == limit:
                break
        return results

    

    def count(self):
        """
        Returns the number of recorded experiences.
        """
        return len(self.experiences)