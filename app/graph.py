
from typing import TypedDict, Any

from langgraph.graph import StateGraph, START, END

from app.aws import embed, answer
from app.vector import search
from app.config import settings
from app.guardrails import check_input, check_output


# 1. Define shared graph state
class State(TypedDict, total=False):
    question: str
    principal: Any
    history: list
    passages: list
    sources: list
    answer: str
    status: str


# 2. Validate user input
def guard(state):
    return {"question": check_input(state["question"])}


# 3. Retrieve relevant documents
def retrieve(state):
    principal = state["principal"]

    # Include previous user question for follow-up queries
    previous = [
        msg["content"]
        for msg in state.get("history", [])
        if msg["role"] == "user"
    ]

    query = (
        previous[-1] + "\nFollow-up: " + state["question"]
        if previous else state["question"]
    )

    # Search Pinecone
    hits = search(
        principal.tenant,
        embed(query),
        principal.groups,
        principal.subject
    )

    # Remove irrelevant results
    hits = [
        hit for hit in hits
        if hit["score"] >= settings().min_relevance
    ]

    # Prepare source information
    sources = []

    for i, hit in enumerate(hits):
        metadata = hit["metadata"]

        sources.append({
            "index": i + 1,
            "document_id": metadata.get("document_id", ""),
            "title": metadata.get("title", ""),
            "page": metadata.get("page", 1),
            "excerpt": metadata.get("text", "")[:320]
        })

    return {
        "passages": hits,
        "sources": sources
    }


# 4. Decide whether documents were found
def route(state):
    return "generate" if state["passages"] else "no_evidence"


# 5. Handle cases where no relevant documents exist
def no_evidence(state):
    return {
        "answer": "I could not find supporting evidence in documents you are authorized to access.",
        "status": "no_evidence"
    }


# 6. Generate answer using AWS Bedrock
def generate(state):
    evidence = "\n\n".join(
        f'[{i+1}] {hit["metadata"].get("title", "Document")}, '
        f'page {hit["metadata"].get("page", 1)}: '
        f'{hit["metadata"].get("text", "")}'
        for i, hit in enumerate(state["passages"])
    )

    response = answer(
        state["question"],
        evidence,
        state.get("history", [])
    )

    return {
        "answer": response,
        "status": "answered"
    }


# 7. Validate AI-generated response
def validate(state):
    return {
        "answer": check_output(state["answer"])
    }


# 8. Build LangGraph workflow
def make_graph():
    graph = StateGraph(State)

    nodes = {
        "guard": guard,
        "retrieve": retrieve,
        "no_evidence": no_evidence,
        "generate": generate,
        "validate": validate
    }

    for name, function in nodes.items():
        graph.add_node(name, function)

    graph.add_edge(START, "guard")
    graph.add_edge("guard", "retrieve")

    graph.add_conditional_edges(
        "retrieve",
        route,
        {
            "generate": "generate",
            "no_evidence": "no_evidence"
        }
    )

    graph.add_edge("generate", "validate")
    graph.add_edge("validate", END)
    graph.add_edge("no_evidence", END)

    return graph.compile()


# Create graph once
graph = make_graph()


# 9. Main function called by API
def chat(principal, question, history=None):
    """Process a user question, retrieve relevant documents, generate an answer, and return the result."""
    result = graph.invoke({
        "principal": principal,
        "question": question,
        "history": history or []
    })

    return {
        "answer": result["answer"],
        "sources": result.get("sources", []),
        "status": result.get("status", "answered")
    }
