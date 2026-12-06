
import uuid
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.demo_context import principal, Principal
from app.aws import client
from app.config import settings
from app.db import connection, audit
from app.rag import chat
from app.guardrails import classify_input
from app.memory import history, save_turn, list_messages

from worker.ingest import process_s3_key


# =====================================================
# 1. APPLICATION SETUP
# =====================================================
BASE = Path(__file__).resolve().parent

app = FastAPI(
    title="MK Enterprise AI",
    docs_url="/api/docs"
)

app.mount(
    "/static",
    StaticFiles(directory=BASE / "static"),
    name="static"
)

templates = Jinja2Templates(directory=BASE / "templates")


# =====================================================
# 2. REQUEST MODELS
# =====================================================
class Upload(BaseModel):
    filename: str = Field(min_length=1, max_length=180)


class Ask(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    conversation_id: uuid.UUID | None = None


class Feedback(BaseModel):
    document_id: str | None = None
    rating: int = Field(ge=-1, le=1)
    note: str = Field(default="", max_length=500)


class CompleteUpload(BaseModel):
    document_id: uuid.UUID


class ApprovalDecision(BaseModel):
    approve: bool


# =====================================================
# 3. HELPER FUNCTIONS
# =====================================================

def require_admin(p: Principal):
    if not p.admin:
        raise HTTPException(403, "Admin only")


# =====================================================
# 4. HOME AND HEALTH CHECKS
# =====================================================

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "region": settings().aws_region,
            "mode": "single-workspace demo"
        }
    )


@app.get("/health/live")
def live():
    return {"status": "alive"}


@app.get("/health/ready")
def ready():
    try:
        with connection() as conn:
            conn.execute("SELECT 1").fetchone()

        return {"status": "ready"}

    except Exception as exc:
        raise HTTPException(503, "Database unavailable") from exc


# =====================================================
# 5. DOCUMENT MANAGEMENT
# =====================================================

# Request an S3 upload URL
@app.post("/api/documents/uploads")
def create_upload(body: Upload, p: Principal = Depends(principal)):

    suffix = Path(body.filename).suffix.lower()

    if suffix not in {".pdf", ".docx", ".txt", ".md"}:
        raise HTTPException(400, "Allowed types: PDF, DOCX, TXT, MD")

    doc_id = str(uuid.uuid4())
    key = f"tenants/{p.tenant}/incoming/{doc_id}/v1{suffix}"

    with connection() as conn:
        conn.execute(
            """
            INSERT INTO documents
                (id, tenant_id, title, owner_sub, allowed_groups,
                 s3_key, status, current_version)
            VALUES (%s, %s, %s, %s, %s, %s, 'pending', 1)
            """,
            (doc_id, p.tenant, body.filename, p.subject, ["workspace"], key)
        )

        audit(
            conn, p.subject, p.tenant,
            "upload_requested",
            {"document_id": doc_id}
        )

    # Generate temporary S3 upload URL
    url = client("s3").generate_presigned_url(
        "put_object",
        Params={
            "Bucket": settings().s3_bucket,
            "Key": key,
            "ContentType": "application/octet-stream"
        },
        ExpiresIn=300
    )

    return {
        "document_id": doc_id,
        "upload_url": url,
        "headers": {"Content-Type": "application/octet-stream"}
    }


# Start document ingestion after S3 upload
@app.post("/api/documents/complete")
def complete_upload(body: CompleteUpload, p: Principal = Depends(principal)):

    with connection() as conn:
        doc = conn.execute(
            """
            SELECT s3_key, status
            FROM documents
            WHERE id = %s AND tenant_id = %s
            """,
            (body.document_id, p.tenant)
        ).fetchone()

    if not doc:
        raise HTTPException(404, "Document not found")

    if doc["status"] == "ready":
        return {"status": "ready"}

    if doc["status"] == "processing":
        raise HTTPException(409, "Already processing")

    try:
        process_s3_key(doc["s3_key"])

    except Exception as exc:
        raise HTTPException(
            502,
            "Ingestion failed. Check server logs and document status."
        ) from exc

    return {"status": "ready"}


# List accessible documents
@app.get("/api/documents")
def documents(p: Principal = Depends(principal)):

    with connection() as conn:
        rows = conn.execute(
            """
            SELECT id, title, status, current_version,
                   created_at, allowed_groups
            FROM documents
            WHERE tenant_id = %s
              AND (allowed_groups && %s::text[] OR owner_sub = %s)
            ORDER BY created_at DESC
            LIMIT 100
            """,
            (p.tenant, list(p.groups), p.subject)
        ).fetchall()

    return {"documents": rows}


# =====================================================
# 6. CHAT AND CONVERSATION MANAGEMENT
# =====================================================

@app.post("/api/chat")
def ask(body: Ask, p: Principal = Depends(principal)):

    # Check for malicious input
    reason = classify_input(body.question)

    if reason:
        with connection() as conn:
            audit(
                conn, p.subject, p.tenant,
                "guardrail_input_blocked",
                {"reason": reason}
            )

        raise HTTPException(
            400,
            f"Input guardrail blocked this request ({reason})."
        )

    # Check whether administrator approval is required
    sensitive_actions = ("delete", "export", "send to", "update policy")

    if settings().hitl_enabled and any(
        action in body.question.lower()
        for action in sensitive_actions
    ):
        with connection() as conn:
            row = conn.execute(
                """
                INSERT INTO approvals
                    (tenant_id, requester, question, status)
                VALUES (%s, %s, %s, 'pending')
                RETURNING id
                """,
                (p.tenant, p.subject, body.question)
            ).fetchone()

            audit(
                conn, p.subject, p.tenant,
                "approval_requested",
                {"id": str(row["id"])}
            )

        return {
            "answer": "This request requires administrator approval before any action. Open the Approvals tab to review it.",
            "sources": [],
            "status": "pending_approval",
            "approval_id": str(row["id"])
        }

    # Get conversation history
    conversation_id = body.conversation_id or uuid.uuid4()

    prior = history(p.tenant, conversation_id)

    # Execute RAG workflow
    result = chat(p, body.question, prior)

    # Save user question and AI response
    save_turn(
        p.tenant,
        conversation_id,
        body.question,
        result["answer"]
    )

    # Audit blocked AI responses
    if result["answer"] == "The response was blocked by the sensitive-data output guardrail.":

        with connection() as conn:
            audit(
                conn, p.subject, p.tenant,
                "guardrail_output_blocked",
                {"conversation_id": str(conversation_id)}
            )

        result["status"] = "guardrail_blocked"
        result["sources"] = []

    return {
        **result,
        "conversation_id": str(conversation_id)
    }


# Get messages from a conversation
@app.get("/api/conversations/{conversation_id}/messages")
def conversation_messages(
    conversation_id: uuid.UUID,
    p: Principal = Depends(principal)
):
    return {
        "conversation_id": str(conversation_id),
        "messages": list_messages(p.tenant, conversation_id)
    }


# =====================================================
# 7. FEEDBACK AND METRICS
# =====================================================

@app.post("/api/feedback")
def feedback(body: Feedback, p: Principal = Depends(principal)):

    with connection() as conn:
        conn.execute(
            """
            INSERT INTO feedback (tenant_id, actor, rating, note)
            VALUES (%s, %s, %s, %s)
            """,
            (p.tenant, p.subject, body.rating, body.note)
        )

    return {"saved": True}


@app.get("/api/admin/metrics")
def metrics(p: Principal = Depends(principal)):

    with connection() as conn:

        documents = conn.execute(
            """
            SELECT status, COUNT(*) AS total
            FROM documents
            WHERE tenant_id = %s
            GROUP BY status
            """,
            (p.tenant,)
        ).fetchall()

        feedback = conn.execute(
            """
            SELECT rating, COUNT(*) AS total
            FROM feedback
            WHERE tenant_id = %s
            GROUP BY rating
            """,
            (p.tenant,)
        ).fetchall()

    return {
        "documents": documents,
        "feedback": feedback
    }


# =====================================================
# 8. ADMIN APPROVAL MANAGEMENT
# =====================================================

# View pending and previous approvals
@app.get("/api/approvals")
def list_approvals(p: Principal = Depends(principal)):

    require_admin(p)

    with connection() as conn:
        rows = conn.execute(
            """
            SELECT id, requester, question, status,
                   reviewer, created_at, reviewed_at
            FROM approvals
            WHERE tenant_id = %s
            ORDER BY created_at DESC
            LIMIT 100
            """,
            (p.tenant,)
        ).fetchall()

    return {"approvals": rows}


# Approve or reject a request
@app.post("/api/approvals/{approval_id}/decision")
def decide(
    approval_id: uuid.UUID,
    body: ApprovalDecision,
    p: Principal = Depends(principal)
):

    require_admin(p)

    status = "approved" if body.approve else "rejected"

    with connection() as conn:
        row = conn.execute(
            """
            UPDATE approvals
            SET status = %s, reviewer = %s, reviewed_at = now()
            WHERE id = %s
              AND tenant_id = %s
              AND status = 'pending'
            RETURNING id
            """,
            (status, p.subject, approval_id, p.tenant)
        ).fetchone()

        if not row:
            raise HTTPException(404, "Pending approval not found")

        audit(
            conn, p.subject, p.tenant,
            "approval_decided",
            {"id": str(approval_id), "approved": body.approve}
        )

    # Approval only records the decision; it doesn't execute the action.
    return {
        "status": status,
        "executed": False
    }


# =====================================================
# 9. ADMIN GUARDRAIL METRICS
# =====================================================

@app.get("/api/admin/guardrails")
def guardrail_metrics(p: Principal = Depends(principal)):

    require_admin(p)

    with connection() as conn:
        rows = conn.execute(
            """
            SELECT action, COUNT(*) AS total
            FROM audit_events
            WHERE tenant_id = %s
              AND action IN (
                  'guardrail_input_blocked',
                  'guardrail_output_blocked'
              )
            GROUP BY action
            ORDER BY action
            """,
            (p.tenant,)
        ).fetchall()

    return {
        "events": rows,
        "mode": "deterministic_demo",
        "managed_bedrock_guardrails": False
    }
