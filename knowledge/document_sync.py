class DocumentSync:
    def __init__(self, knowledge_base):
        self.knowledge_base = knowledge_base

    def sync(self):

        documents, skipped = (
            self.knowledge_base.document_loader.load_documents_with_errors()
        )
        # A file that exists but could not be read keeps its previous index,
        # so it is not treated as deleted.
        current_sources = {
            document["file_name"] for document in documents
        } | {item["source"] for item in skipped}

        indexed_sources = set(self.knowledge_base.registry.documents.keys())

        added = []
        updated = []
        deleted = []

        #NEW AND MODIFIED DOCUMENTS
        for document in documents:
            source = document["file_name"]

            new_hash = document["metadata"]["file_hash"]
            existing = (self.knowledge_base.registry.get(source))
            #new
            if existing is None:
                self.knowledge_base.index_document(document)
                added.append(source)
            #modified (content, or its category in the category map)
            elif (
                new_hash != existing.get("file_hash")
                or document["metadata"]["category"] != existing.get("category")
            ):
                self.knowledge_base.delete_document(source)
                self.knowledge_base.index_document(document)
                updated.append(source)

        #DELETED DOCUMENTS
        deleted_sources = indexed_sources - current_sources
        for source in deleted_sources:
            self.knowledge_base.delete_document(source)
            deleted.append(source)

        #REPAIR INCONSISTENCIES
        inconsistencies = (self.knowledge_base.check_consistency())

        repaired = []

        skipped_sources = {item["source"] for item in skipped}
        for item in inconsistencies:
            if item["source"] in skipped_sources:
                continue
            # Orphan chunks of deleted files are removed; orphans whose file
            # still exists (registry lost) are indexed again.
            repaired.append(self.knowledge_base.repair_item(item))

        # Return a summary of the synchronization process

        return {
            "added": added,
            "updated": updated,
            "deleted": deleted,
            "repaired": repaired,
            "skipped": skipped,
        }
        