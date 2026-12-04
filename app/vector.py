import logging
import time
from functools import lru_cache
from pinecone import Pinecone, ServerlessSpec
from app.config import settings

log = logging.getLogger(__name__)


def index():
    """Get or create the Pinecone index."""
    s = settings()

    if not s.pinecone_api_key or not s.pinecone_index_name:
        raise RuntimeError("Pinecone configuration missing in .env")

    pc = Pinecone(api_key=s.pinecone_api_key)
    name = s.pinecone_index_name

    # Get existing index or create a new one
    try:
        info = pc.describe_index(name)

    except Exception as e:
        if getattr(e, "status", None) != 404:
            raise

        log.info("Creating Pinecone index: %s", name)

        try:
            pc.create_index(
                name=name,
                dimension=s.embed_dim,
                metric="cosine",
                spec=ServerlessSpec(
                    cloud=s.pinecone_cloud,
                    region=s.pinecone_region
                )
            )
        except Exception as create_exc:
            if getattr(create_exc, "status", None) != 409:
                raise

        info = pc.describe_index(name)

    # Verify configuration
    if info.dimension != s.embed_dim or info.metric != "cosine":
        raise ValueError("Pinecone index configuration mismatch")

    # Wait until index is ready (with timeout)
    deadline = time.monotonic() + s.pinecone_ready_timeout

    while not pc.describe_index(name).status["ready"]:
        if time.monotonic() >= deadline:
            raise TimeoutError("Pinecone index readiness timeout")

        time.sleep(3)

    log.info("Pinecone index %s ready", name)

    return pc.Index(name)

# tenants are to separate the data of different organizations inside the same index.
# A Pinecone namespace is a logical partition inside a Pinecone index that separates your vector records into isolated groups
def namespace(tenant):
    """Get the Pinecone namespace for a specific tenant."""
    return 'tenant-' + tenant

def upsert(tenant, records):
    """Upsert a list of records into the Pinecone index for a specific tenant."""
    return index().upsert(vectors=records, namespace=namespace(tenant))

def search(tenant, vector, groups, owner, limit=5):
    """Search the Pinecone index for a specific tenant."""
    acl = {
        '$or': [
            {'allowed_groups': {'$in': list(groups)}},
            {'owner_sub': {'$eq': owner}}
        ]
    }
    result = index().query(
        vector=vector, 
        top_k=limit, 
        include_metadata=True,
        namespace=namespace(tenant), filter=acl
    )
    return [{'id': m.id, 'score': m.score, 'metadata': m.metadata or {}} for m in result.matches]

def delete_document(tenant, ids):
    if ids:
        index().delete(ids=ids, namespace=namespace(tenant))