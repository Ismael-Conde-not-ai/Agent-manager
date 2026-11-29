import functools
import os
import threading
from datetime import datetime

from knowledge.context_builder import ContextBuilder
from knowledge.document_events import DocumentEvents
from knowledge.document_history import DocumentHistory
from knowledge.document_loader import DocumentLoader, DocumentLoadError
from knowledge.document_registry import DocumentRegistry
from knowledge.document_sync import DocumentSync
from knowledge.vector_store import VectorStore
from core.limits import rag_max_distance
from core.storage import data_path as default_data_path, project_path


def _locked(method):
    """Run a method that changes the index under the knowledge base lock."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class KnowledgeBase:
    ''' 
    A class that represents a knowledge base for an AI agent. It loads documents 
    from a specified folder, splits them into chunks, and stores them in a vector 
    store for efficient retrieval.
    '''
    
    def __init__(
        self,
        folder=None,
        data_dir=None,
        *,
        registry=None,
        history=None,
        events=None,
        vector_store=None,
        categories_path=None,
    ):
        """
        folder: the documents folder (default knowledge/documents).
        data_dir: where the registry, history, events and Chroma store live
        (default data/, or AGENT_DATA_DIR). Tests pass a temp dir here. Each store can also be
        passed in directly.
        categories_path: the file-name -> category map (default
        config/knowledge_categories.json).
        """
        self.folder = (
            folder
            if folder is not None
            else project_path("knowledge", "documents")
        )

        def data_path(*parts):
            if data_dir is None:
                return default_data_path(*parts)
            return os.path.join(data_dir, *parts)

        self.context_builder = ContextBuilder()
        self.document_loader = DocumentLoader(self.folder, categories_path)
        self.registry = (
            registry
            if registry is not None
            else DocumentRegistry(data_path("document_registry.json"))
        )
        self.document_sync = DocumentSync(self)
        self.vector_store = (
            vector_store
            if vector_store is not None
            else VectorStore(path=data_path("vector_db"))
        )
        self.history = (
            history
            if history is not None
            else DocumentHistory(data_path("document_history.json"))
        )
        self.events = (
            events
            if events is not None
            else DocumentEvents(data_path("knowledge_events.json"))
        )
        # One writer at a time: sync, updates and repairs share this lock
        # (re-entrant, since sync calls the others).
        self._lock = threading.RLock()
        self.syncing = False
        self.last_sync = None

    def close(self):
        """Release the vector store (needed before deleting its folder)."""
        self.vector_store.close()


    def load_documents(self):
        '''
        Load documents from the specified folder, split them into chunks, and add
        them to the vector store with metadata indicating the source file and chunk index.
        '''
        
        documents = self.document_loader.load_documents()

        for document in documents:
            self.index_document(document)
    

    def search (self, query, limit=3, max_distance=None,source=None,category=None):
        '''
        Search for relevant documents in the vector store based on the query.
        Returns a list of documents that match the query.
        '''
        metadata_filter = None
        if source is not None:
            metadata_filter = {"source": source}
        if category is not None:
            if metadata_filter is None:
                metadata_filter = {"category": category}
            else:
                metadata_filter = {
                    "$and": [
                        metadata_filter,
                        {"category": category}
                    ]
                }

        results = self.vector_store.search(query, limit, metadata_filter)

        documents = results.get("documents", [[]])
        metadatas = results.get("metadatas", [[]])
        ids = results.get("ids", [[]])
        distances = results.get("distances", [[]])

        if not documents or not documents[0]:
            return []

        results_list = []
        for index, document in enumerate(documents[0]):

            distance = distances[0][index]
            if max_distance is not None and distance > max_distance:
                continue

            results_list.append({
                "id": ids[0][index],
                "text": document,
                "metadata": metadatas[0][index],
                "distance": distances[0][index]
            })

        return results_list

    def chunk_text(self, text, chunk_size=500, overlap=50):
        """
        Split the text into chunks of a specified size.
        """
        if overlap >= chunk_size:
            raise ValueError("Overlap must be smaller than chunk size.")
        
        words = text.split()
        chunks = []
        start = 0

        while start < len(words):
            end = start + chunk_size
            chunk = " ".join(words[start:end])
            chunks.append(chunk)

            start += chunk_size - overlap
        return chunks

    def get_context(
        self,
        query,
        limit=3,
        max_characters=4000,
        max_distance=None,
        source=None,
        category=None,
    ):
        """
        Get a context string based on the search results for the given query.
        """
        return self.retrieve(
            query,
            limit=limit,
            max_characters=max_characters,
            max_distance=max_distance,
            source=source,
            category=category,
        )["context"]

    def retrieve(
        self,
        query,
        limit=3,
        max_characters=4000,
        max_distance=None,
        source=None,
        category=None,
    ):
        """
        Context for a prompt, and the sources it was built from.

        Chunks farther than max_distance (default AGENT_RAG_MAX_DISTANCE)
        are left out, so an unrelated question gets "No relevant knowledge
        found." instead of the nearest noise. Chunks with the same text are
        kept once. The context holds whole chunks only.

        Returns {"context": str, "sources": ["file#chunk@hash", ...],
        "results": [the search results used]}.
        """
        if max_distance is None:
            max_distance = rag_max_distance()

        # Ask for extra results so duplicates can be dropped.
        candidates = self.search(
            query, limit * 2, max_distance, source=source, category=category
        )
        unique = []
        seen = set()
        for result in candidates:
            key = " ".join(result["text"].split())
            if key in seen:
                continue
            seen.add(key)
            unique.append(result)
            if len(unique) == limit:
                break

        context, used = self.context_builder.build(unique, max_characters)
        return {
            "context": context,
            "sources": [self.source_label(result) for result in used],
            "results": used,
        }

    @staticmethod
    def source_label(result):
        """'planning.txt#0@e10a1670': file, chunk and file version."""
        metadata = result.get("metadata") or {}
        label = f"{metadata.get('source', 'unknown')}#{metadata.get('chunk_index', '?')}"
        file_hash = metadata.get("file_hash")
        return f"{label}@{file_hash[:8]}" if file_hash else label

    @_locked
    def delete_document(self, source):
        """
        Delete a document from the vector store by its source file name.
        """
        self.vector_store.delete_by_source(source)
        self.registry.delete(source)
        self.events.add_event("DELETE", source)

    @_locked
    def update_document(self, file_name):
        """
        Update a document in the vector store by reloading it from the file system.
        """
        document = self.document_loader.load_document(file_name)

        if document is None:
            return False

        self.delete_document(file_name)

        self.index_document(document)
        return True

    @_locked
    def index_document(self, document):
        """
        Index a single document in the vector store.
        """
        file_name = document["file_name"]
        content = document["content"]
        base_metadata = document["metadata"]

        chunks = self.chunk_text(content)
        total_chunks = len(chunks)

        # Drop whatever the store holds for this source first, so a shorter
        # new version never leaves old chunks behind.
        self.vector_store.delete_by_source(file_name)

        for index, chunk in enumerate(chunks):
            document_id = f"{file_name}_chunk_{index}"

            metadata = {
                **base_metadata,
                "chunk_index": index,
                "total_chunks": total_chunks
            }

            self.vector_store.add_document(
                document_id, 
                chunk,
                metadata
            )

        # Recorded once, after every chunk is stored, so the registry never
        # claims chunks that are not there yet. An empty file has 0 chunks.
        self.registry.set(file_name, {
            "source": file_name,
            "file_hash": base_metadata["file_hash"],
            "category": base_metadata["category"],
            "chunk_count": total_chunks
        })

        self.events.add_event(
            "INDEX",
            file_name,
            {
                "file_hash": base_metadata["file_hash"],
                "chunk_count": total_chunks,
            }
        )

        # Add the document version to the history
        self.history.add_version(
            file_name, 
            base_metadata["file_hash"], 
            total_chunks
        )

    @_locked
    def sync(self):
        """
        Synchronize the documents in the vector store with the documents in the folder.
        This will add new documents, update modified documents, and delete removed documents.
        """
        self.syncing = True
        try:
            result = self.document_sync.sync()
        except Exception as error:
            self.last_sync = {
                "finished_at": datetime.now().astimezone().isoformat(),
                "success": False,
                "error": type(error).__name__,
            }
            raise
        finally:
            self.syncing = False
        self.last_sync = {
            "finished_at": datetime.now().astimezone().isoformat(),
            "success": True,
            "result": result,
        }
        return result

    def status(self):
        """Index size, the last sync and the current consistency report."""
        summary, unlabeled = self.vector_store.get_index_summary()
        return {
            "documents": len(self.registry.documents),
            "chunks": sum(entry["chunks"] for entry in summary.values())
            + len(unlabeled),
            "syncing": self.syncing,
            "last_sync": self.last_sync,
            "inconsistencies": self.check_consistency(),
        }

    def get_document_status(self, source, summary=None):
        """Compare one source's registry entry with what the store holds."""
        if summary is None:
            summary, _ = self.vector_store.get_index_summary()
        stored = summary.get(source, {"chunks": 0, "hashes": set()})
        actual_chunks = stored["chunks"]

        registry_document = self.registry.get(source)

        if registry_document is None:
            return {
                "exists_in_registry": False,
                "exists_in_vector_store": actual_chunks > 0,
                "actual_chunks": actual_chunks,
                "consistent": False
            }

        expected_chunks = registry_document.get("chunk_count", 0)
        # Every stored chunk must come from the registered version.
        hash_matches = stored["hashes"] <= {registry_document.get("file_hash")}

        # An empty document is registered with 0 chunks and is consistent.
        consistent = expected_chunks == actual_chunks and hash_matches

        return {
            "exists_in_registry": True,
            "exists_in_vector_store": actual_chunks > 0,
            "expected_chunks": expected_chunks,
            "actual_chunks": actual_chunks,
            "hash_matches": hash_matches,
            "consistent": consistent
        }

    def check_consistency(self):
        """
        Compare the registry with what the vector store actually holds.

        Reports registered documents whose chunks are missing, extra or from
        another version, and orphans: chunks in the store for a source the
        registry does not know. Chunks with no source at all are reported
        once under source None.
        """
        summary, unlabeled = self.vector_store.get_index_summary()
        inconsistencies = []

        sources = sorted(set(self.registry.documents) | set(summary))

        for source in sources:
            status = self.get_document_status(source, summary)

            if not status["consistent"]:
                status["orphan"] = not status["exists_in_registry"]
                inconsistencies.append({
                    "source": source,
                    "status": status
                })

        if unlabeled:
            inconsistencies.append({
                "source": None,
                "status": {
                    "orphan": True,
                    "unlabeled_chunk_ids": unlabeled,
                    "consistent": False,
                },
            })
        return inconsistencies

    @_locked
    def repair_document(self, source):
        """
        Repair a single document in the vector store by reloading it from the file system.
        If the document does not exist in the file system, it will be deleted from the vector store.
        """
        try:
            document = self.document_loader.load_document(source)
        except DocumentLoadError as error:
            # Keep the previous index: the problem may be temporary (for
            # example a file locked by an editor).
            return {
                "source": source,
                "action": "skipped",
                "success": False,
                "reason": error.reason,
            }

        if document is None:
            self.delete_document(source)
            return {
                "source": source,
                "action": "deleted",
                "success": True
            }

        self.delete_document(source)
        self.index_document(document)
        self.events.add_event("REPAIR", source)

        return {
            "source": source,
            "action": "reindexed",
            "success": True
        }

    @_locked
    def repair_inconsistencies(self):
        """
        Repair all inconsistent documents in the vector store.
        """
        inconsistencies = self.check_consistency()

        repaired = []

        for item in inconsistencies:
            repaired.append(self.repair_item(item))

        return repaired

    @_locked
    def repair_item(self, item):
        """Repair one entry from check_consistency."""
        if item["source"] is None:
            ids = item["status"]["unlabeled_chunk_ids"]
            self.vector_store.delete_ids(ids)
            self.events.add_event("REPAIR", None, {"deleted_chunks": len(ids)})
            return {"source": None, "action": "deleted", "success": True}
        return self.repair_document(item["source"])