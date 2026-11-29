import chromadb

from core.storage import project_path


class VectorStore:
    
    """
    A vector store for managing documents and their embeddings.
    """

    def __init__(self, path=None, collection_name="agent_knowledge"):
        if path is None:
            path = project_path("data", "vector_db")
        self.path = path
        self.collection_name = collection_name
        # Chroma is opened on first use: opening it writes to its files,
        # so building the application must not touch the store.
        self.client = None
        self._collection = None

    @property
    def collection(self):
        if self._collection is None:
            self.client = chromadb.PersistentClient(path=self.path)
            self._collection = self.client.get_or_create_collection(
                name=self.collection_name
            )
        return self._collection

    def add_document(self, document_id, text, metadata=None):
        """
        Add a document to the vector store.
        """
        data = {
            "ids": [document_id],
            "documents": [text],
        }
        # Chromadb doesn't support passing an empty list for metadatas.
        if metadata:
            data["metadatas"] = [metadata]

        self.collection.upsert(**data)

    def search(self, query, limit=3, metadata_filter=None):
        """
        Search for documents in the vector store.
        """
        results = self.collection.query(
            query_texts=[query],
            n_results=limit,
            where=metadata_filter,
            include=[
                "documents",
                "metadatas",
                "distances"
            ]
        )
        return results

    def count(self):
        """
        Count the number of documents in the vector store.
        """
        return self.collection.count()

    def delete_document(self, document_id):
        """
        Delete a document from the vector store.
        """
        self.collection.delete(
            ids=[document_id]
        )

    def delete_by_source(self, source):
        """
        Delete documents from the vector store by source.
        """
        self.collection.delete(
            where={"source": source}
        )

    def get_sources(self):
        """
        Get a set of all sources in the vector store.
        """
        results = self.collection.get(include=["metadatas"])
        metadatas = results.get("metadatas", [])
        sources = set()

        for metadata in metadatas:
            if metadata and "source" in metadata:
                sources.add(metadata["source"])

        return sources

    def get_index_summary(self):
        """What the store actually holds, per source.

        Returns ({source: {"chunks": n, "hashes": {file_hash, ...}}},
        unlabeled_ids) where unlabeled_ids are chunks without a source.
        """
        results = self.collection.get(include=["metadatas"])
        summary = {}
        unlabeled = []
        for chunk_id, metadata in zip(
            results.get("ids", []), results.get("metadatas", [])
        ):
            source = (metadata or {}).get("source")
            if not source:
                unlabeled.append(chunk_id)
                continue
            entry = summary.setdefault(source, {"chunks": 0, "hashes": set()})
            entry["chunks"] += 1
            entry["hashes"].add((metadata or {}).get("file_hash"))
        return summary, unlabeled

    def delete_ids(self, ids):
        """Delete chunks by id."""
        if ids:
            self.collection.delete(ids=list(ids))

    def get_document_hash(self, source):
        """
        Get the hash of a document by its source.
        """
        results = self.collection.get(
            where={"source": source},
            include=["metadatas"]
        )
        metadatas = results.get("metadatas", [])

        if not metadatas:
            return None
        metadata = metadatas[0]
        if not metadata:
            return None
        
        return metadata.get("file_hash")

    def get_chunk_count(self, source):
        """
        Get the number of chunks for a document by its source.
        """
        results = self.collection.get(
            where={"source": source},
            include=["metadatas"]
        )
        metadatas = results.get("metadatas", [])

        return len(metadatas)

    def close(self):
        """
        Close the vector store client.
        """
        if self.client is not None:
            self.client.close()
            self.client = None
        self._collection = None