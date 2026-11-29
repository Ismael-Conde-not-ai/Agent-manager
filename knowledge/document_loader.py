import hashlib
import json
import os
import re

from core.limits import rag_max_document_bytes
from core.logger import logger
from core.storage import project_path


class DocumentLoadError(Exception):
    """A document file exists but cannot be used (unreadable, too large...)."""

    def __init__(self, source, reason):
        super().__init__(f"{source}: {reason}")
        self.source = source
        self.reason = reason


DEFAULT_CATEGORY = "general"
_CATEGORY_PATTERN = re.compile(r"[a-z0-9_-]{1,32}")


def load_categories(path):
    """Read the file-name -> category map.

    The file looks like {"categories": {"planning.txt": "planning"}}.
    A missing file means every document is "general"; a malformed one
    raises ValueError naming the problem.
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"{path}: not valid JSON ({type(error).__name__})") from None

    categories = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(categories, dict):
        raise ValueError(f"{path}: 'categories' must be an object")
    for file_name, category in categories.items():
        if not isinstance(category, str) or not _CATEGORY_PATTERN.fullmatch(category):
            raise ValueError(
                f"{path}: category for '{file_name}' must be 1-32 characters "
                "of a-z, 0-9, _ or -"
            )
    return dict(categories)


class DocumentLoader:
    def __init__(self, folder=None, categories_path=None):
        """
        folder: the documents folder (default knowledge/documents).
        categories_path: the category map (default
        config/knowledge_categories.json), read on each load so edits apply
        on the next sync.
        """
        self.folder = (
            folder
            if folder is not None
            else project_path("knowledge", "documents")
        )
        self.categories_path = (
            categories_path
            if categories_path is not None
            else project_path("config", "knowledge_categories.json")
        )
        self._categories = None

    def load_documents(self):
        '''
        Load every usable document in the folder. Files that cannot be
        loaded are skipped (see load_documents_with_errors).
        '''
        documents, _ = self.load_documents_with_errors()
        return documents

    def load_documents_with_errors(self):
        '''
        Load every document in the folder.

        Returns (documents, skipped): skipped lists {"source", "reason"} for
        each file that could not be loaded. One bad file never stops the
        others. A missing folder means no documents.
        '''
        documents = []
        skipped = []
        # Re-read the category map once per load.
        self._categories = load_categories(self.categories_path)

        try:
            file_names = sorted(os.listdir(self.folder))
        except FileNotFoundError:
            logger.warning("Knowledge folder not found: %s", self.folder)
            return [], []

        for file_name in file_names:
            try:
                document = self.load_document(file_name)
            except DocumentLoadError as error:
                logger.warning("Skipping knowledge document %s", error)
                skipped.append({"source": error.source, "reason": error.reason})
                continue
            if document is not None:
                documents.append(document)

        return documents, skipped

    def get_category(self, file_name):
        '''
        The document's category from the category map; "general" when the
        file is not listed.
        '''
        if self._categories is None:
            self._categories = load_categories(self.categories_path)
        return self._categories.get(file_name, DEFAULT_CATEGORY)

    def load_document(self, file_name):
        """
        Load a single document by its file name and return its content and
        metadata. Returns None when there is no such .txt file; raises
        DocumentLoadError when the file exists but cannot be used.
        """
        path = os.path.join(self.folder, file_name)

        # Only plain names of files directly in the folder: nothing like
        # "../secret.txt" or "sub/doc.txt".
        folder = os.path.abspath(self.folder)
        if os.path.dirname(os.path.abspath(path)) != folder:
            return None
        if not file_name.endswith(".txt"):
            return None
        if os.path.islink(path):
            raise DocumentLoadError(file_name, "symbolic links are not indexed")
        if not os.path.isfile(path):
            return None

        limit = rag_max_document_bytes()
        try:
            size = os.path.getsize(path)
            if size > limit:
                raise DocumentLoadError(
                    file_name, f"file is {size} bytes; the limit is {limit}"
                )
            with open(path, "r", encoding="utf-8") as file:
                content = file.read()
        except UnicodeDecodeError:
            raise DocumentLoadError(file_name, "file is not valid UTF-8") from None
        except OSError as error:
            raise DocumentLoadError(
                file_name, f"file could not be read ({type(error).__name__})"
            ) from None

        category = self.get_category(file_name)
        file_hash = self.get_document_hash(content)

        return {
            "file_name": file_name,
            "content": content,
            "metadata": {
                "source": file_name,
                "category": category,
                "file_hash": file_hash
            }
        }

    def get_document_hash(self, content):
        """
        Generate a md5_hash for the given content.
        """
        return hashlib.md5(content.encode('utf-8')).hexdigest()
