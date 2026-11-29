"""Loading the knowledge base's JSON bookkeeping files safely."""

import json
import os

from core.logger import logger
from core.storage import quarantine_file


def load_json_or_quarantine(path, expected_type, label):
    """Return the file's JSON, or an empty expected_type.

    A missing file is simply empty. A file that is not valid JSON, or not
    the expected type, is renamed to <name>.corrupt-<timestamp> so the next
    save cannot overwrite it, and the store starts empty; the next sync
    rebuilds it from the documents and the vector store.
    """
    if not os.path.exists(path):
        return expected_type()
    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
        if isinstance(data, expected_type):
            return data
        reason = f"expected a JSON {expected_type.__name__}"
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        reason = type(error).__name__
    except OSError as error:
        # Unreadable but maybe fine (locked): start empty, keep the file.
        logger.error("Could not read %s (%s); starting empty", label, type(error).__name__)
        return expected_type()

    target = quarantine_file(path)
    logger.error("%s was damaged (%s); moved to %s", label, reason, target.name)
    return expected_type()
