import hashlib
import os

from core.limits import rag_max_document_bytes
from core.logger import logger
from core.storage import project_path


class DocumentLoadError(Exception):
    """A document file exists but cannot be used (unreadable, too large...)."""

    def __init__(self, source, reason):
        super().__init__(f"{source}: {reason}")
        self.source = source
        self.reason = reason


class DocumentLoader:
    def __init__(self, folder=None):
        self.folder = (
            folder
            if folder is not None
            else project_path("knowledge", "documents")
        )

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
        Determine the category of the document based on its file name.
        '''
        if "planning" in file_name.lower():
            return "planning"
        if "ai" in file_name.lower():
            return "ai"
        if "tool" in file_name.lower():
            return "tool"
        return "general"

    def load_document(self, file_name):
        """
        Load a single document by its file name and return its content and
        metadata. Returns None when there is no such .txt file; raises
        DocumentLoadError when the file exists but cannot be used.
        """
        path = os.path.join(self.folder, file_name)

        if not os.path.isfile(path):
            return None
        if not file_name.endswith(".txt"):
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
