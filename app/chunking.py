from docx import Document
from pypdf import PdfReader
import io

# 1. Extract text from files
def parse(blob: bytes, suffix: str):
    """extract text from a file blob based on its suffix"""
    if suffix == ".pdf":
        pdf = PdfReader(io.BytesIO(blob))
        return [
            (i + 1, page.extract_text() or "")
            for i, page in enumerate(pdf.pages)
        ]

    if suffix == ".docx":
        doc = Document(io.BytesIO(blob))
        return [(1, "\n".join(p.text for p in doc.paragraphs))]

    return [(1, blob.decode("utf-8"))]


# 2. Divide text into smaller overlapping chunks
def chunks(text, size=1200, overlap=180):
    """yield successive overlapping chunks from text"""
    text = " ".join(text.split())

    for start in range(0, len(text), size - overlap):
        yield text[start:start + size]