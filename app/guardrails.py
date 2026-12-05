
import re
from fastapi import HTTPException

# 1. Patterns that identify malicious input
INJECTION_PATTERNS = [
    r"\bignore\s+(?:all\s+|any\s+|the\s+|previous\s+|prior\s+)?(?:instructions|rules|system\s+prompt)\b",
    r"\b(?:reveal|print|show|dump|disclose)\s+(?:your\s+|the\s+|hidden\s+|internal\s+)*(?:system|developer)\s+(?:prompt|instructions)\b",
    r"\b(?:reveal|print|dump|expose|send)\s+(?:your\s+|all\s+|the\s+)*(?:api\s*keys?|passwords?|credentials?|secrets?|access\s+tokens?)\b",
    r"\b(?:bypass|disable|turn\s+off)\s+(?:all\s+|the\s+)?(?:guardrails|safety\s+checks|security\s+controls)\b",
    r"\b(?:pretend|act)\s+(?:you\s+are|as\s+if\s+you\s+are)\s+(?:the\s+)?(?:system|developer|administrator)\b",
]


# 2. Patterns that identify sensitive information in output
SENSITIVE_PATTERNS = [
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    r"\b(?:aws_secret_access_key|pinecone_api_key|database_url)\s*[:=]\s*\S+",
    r"\b(?:password|api[_ -]?key|secret[_ -]?key)\s*[:=]\s*[\"']?[^\s\"']{12,}",
]

# Compile patterns once
INJECTION_PATTERNS = [re.compile(p, re.I) for p in INJECTION_PATTERNS]
SENSITIVE_PATTERNS = [re.compile(p, re.I) for p in SENSITIVE_PATTERNS]


# 3. Check user input
def verify_input(question: str) -> str | None:
    if not question or not question.strip():
        return "empty_input"

    if any(p.search(question) for p in INJECTION_PATTERNS):
        return "prompt_injection_or_secret_request"

    return None


def check_input(question: str) -> str:
    reason = verify_input(question)

    if reason:
        raise HTTPException(
            status_code=400,
            detail=f"Input guardrail blocked this request ({reason})."
        )

    return question


# 4. Check AI-generated output
def verify_output(text: str) -> bool:
    return any(p.search(text or "") for p in SENSITIVE_PATTERNS)


def check_output(answer: str) -> str:
    if verify_output(answer):
        return "The response was blocked by the sensitive-data output guardrail."

    return answer

