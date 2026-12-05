import logging
from pathlib import Path

from app.config import settings
from app.db import connection, audit

from app.chunking import parse, chunks
from app.aws import client, embed
from app.vector import upsert

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("atlas.worker")


def process_s3_key(key):
    """Process a document from S3, extract text, generate embeddings, and store them in Pinecone."""
    s = settings()

    # Get document from database
    with connection() as conn:
        doc = conn.execute(
            "SELECT * FROM documents WHERE s3_key=%s FOR UPDATE",
            (key,)
        ).fetchone()

        if not doc or doc["status"] in ("ready", "processing"):
            return

        if doc["status"] not in ("pending", "failed"):
            return

        conn.execute(
            "UPDATE documents SET status='processing' WHERE id=%s",
            (doc["id"],)
        )

    try:
        # Download file from S3
        obj = client("s3").get_object(
            Bucket=s.s3_bucket,
            Key=key
        )
        blob = obj["Body"].read(s.max_upload_bytes + 1)
        if len(blob) > s.max_upload_bytes:
            raise ValueError("Upload too large")

        # Validate PDF
        suffix = Path(key).suffix.lower()
        if suffix == ".pdf" and not blob.startswith(b"%PDF"):
            raise ValueError("Invalid PDF")

        # Extract text and create chunks
        pages = parse(blob, suffix)
        parts = [
            (page, chunk)
            for page, text in pages
            for chunk in chunks(text)
        ]

        if not parts:
            raise ValueError("No extractable text; scanned PDFs need Textract OCR")

        # Generate embeddings and prepare vectors
        vectors = []

        for i, (page, text) in enumerate(parts):
            vectors.append({
                "id": f'{doc["id"]}:{doc["current_version"]}:{i}',
                "values": embed(text),
                "metadata": {
                    "document_id": str(doc["id"]),
                    "title": doc["title"],
                    "page": page,
                    "text": text,
                    "owner_sub": doc["owner_sub"],
                    "allowed_groups": doc["allowed_groups"]
                }
            })

        # Upload vectors to Pinecone in batches of 50
        for i in range(0, len(vectors), 50):
            upsert(doc["tenant_id"], vectors[i:i + 50])

        # Mark document as ready
        with connection() as conn:
            conn.execute(
                "UPDATE documents SET status='ready' WHERE id=%s",
                (doc["id"],)
            )

            audit(
                conn,
                doc["owner_sub"],
                doc["tenant_id"],
                "ingest_ready",
                {
                    "document_id": str(doc["id"]),
                    "chunks": len(parts)
                }
            )

        log.info("Ingested document %s chunks=%d", doc["id"], len(parts))

    except Exception:
        log.exception("Ingestion failed for key %s", key)

        with connection() as conn:
            conn.execute(
                "UPDATE documents SET status='failed' WHERE id=%s",
                (doc["id"],)
            )

        raise
