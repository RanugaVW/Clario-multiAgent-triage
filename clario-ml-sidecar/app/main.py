"""Standalone FastAPI interface for the ticket-orchestration graph."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.graph.graph_builder import build_graph
from app.graph.handoff_node import build_handoff_package

logger = logging.getLogger(__name__)
app = FastAPI(title="Clario Agent Orchestration")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
graph = build_graph()
_UI = Path(__file__).with_name("static") / "index.html"


class TicketRequest(BaseModel):
    """Inbound ticket payload accepted by the standalone service."""

    ticket_id: str = Field(min_length=1)
    raw_text: str = Field(min_length=1)


class ApproveReviewRequest(BaseModel):
    """Payload for a human agent/admin approving an escalated ticket review."""

    ticket_id: str = Field(min_length=1)
    final_response: str = Field(min_length=1)
    reviewer_id: str | None = None
    original_draft: str | None = None


class MyTicketsRequest(BaseModel):
    """Payload requesting the ticket history for a given customer."""

    user_id: str = Field(min_length=1)


@app.get("/health")
async def health() -> dict[str, str]:
    """Report that the standalone orchestration service is ready."""
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
async def ticket_interface() -> FileResponse:
    """Serve the small local testing interface for ticket submission."""
    return FileResponse(_UI)


from supabase import create_client, Client
import os
from dotenv import load_dotenv

load_dotenv()

SUPABASE_URL = os.environ.get("SUPABASE_PROJECT_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_SECRET_API", "")
supabase_client: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

@app.post("/process_ticket")
async def process_ticket(ticket: TicketRequest) -> dict:
    """Process one ticket and return its final state plus its terminal payload."""
    initial_state = {
        "ticket_id": ticket.ticket_id,
        "raw_text": ticket.raw_text,
        "reflection_count": 0,
        "reflection_critiques": [],
        "reroute_attempted": False,
        "needs_reroute": False,
        "agent_drafts": {},
        "retrieved_context": {},
        "rag_top_score": {},
        "low_relevance_flags": {},
        "validation_result": {},
    }
    try:
        final_state = await graph.ainvoke(initial_state)
    except Exception as e:
        logger.exception("Ticket orchestration failed; state=%r", initial_state)
        # Mark as escalated on failure
        try:
            supabase_client.table("tickets").update({"status": "escalated"}).eq("id", ticket.ticket_id).execute()
        except:
            pass
        raise HTTPException(status_code=500, detail="Ticket processing failed safely.") from e
        
    is_escalated = final_state.get("escalation_triggered", False)
    status = "escalated" if is_escalated else "resolved"
    final_response = final_state.get("final_response")
    handoff = build_handoff_package(final_state) if is_escalated else None

    try:
        # Update Ticket Status
        supabase_client.table("tickets").update({"status": status}).eq("id", ticket.ticket_id).execute()
        
        # Save Classifications
        classification_payload = {
            "ticket_id": ticket.ticket_id,
            "category": final_state.get("category"),
            "priority": final_state.get("priority"),
            "sentiment": final_state.get("sentiment"),
            "confidence": final_state.get("classification_confidence"),
            "source": "gemini"
        }
        supabase_client.table("ticket_classifications").insert(classification_payload).execute()
        
        
        
        # Save Resolution if resolved (resolved_by is NULL — no FK issue since column allows NULL)
        if not is_escalated and final_response:
            resolution_payload = {
                "ticket_id": ticket.ticket_id,
                "final_response": final_response,
                "escalated": False,
                "reasoning_summary": "Resolved automatically"
            }
            supabase_client.table("resolutions").insert(resolution_payload).execute()

        agent_drafts = final_state.get("agent_drafts", {})
        # Save to human_reviews if escalated
        if is_escalated:
            escalation_reasons = final_state.get("escalation_reasons", [])
            agent_drafts = final_state.get("agent_drafts", {})

            best_draft = next(iter(agent_drafts.values()), None)

            supabase_client.table("resolutions").insert({
                "ticket_id": ticket.ticket_id,
                "final_response": best_draft or "Escalated to human review.",
                "escalated": True,
                "reasoning_summary": ", ".join(escalation_reasons)
            }).execute()

        elif final_response:
            supabase_client.table("resolutions").insert({
                "ticket_id": ticket.ticket_id,
                "final_response": final_response,
                "escalated": False,
                "reasoning_summary": "Automatically resolved"
            }).execute()
            
    except Exception as e:
        logger.error(f"Failed to save to Supabase: {e}")

    if is_escalated:
        return {"state": final_state, "handoff_package": handoff}
    return {"state": final_state, "final_response": final_response}


@app.post("/approve_review")
async def approve_review(payload: ApproveReviewRequest) -> dict:
    """Approve a human-review ticket: mark it resolved and persist the final response.

    Uses the service-role key so the write is allowed regardless of client-side RLS
    policies on the public tables.
    """
    now = datetime.now(timezone.utc).isoformat()
    try:
        # 1. Mark the ticket resolved
        supabase_client.table("tickets").update(
            {"status": "resolved", "updated_at": now}
        ).eq("id", payload.ticket_id).execute()

        # 2. Flip every escalated resolution for this ticket to resolved
        result = (
            supabase_client.table("resolutions")
            .update(
                {
                    "final_response": payload.final_response,
                    "escalated": False,
                    "resolved_by": payload.reviewer_id,
                    "resolved_at": now,
                }
            )
            .eq("ticket_id", payload.ticket_id)
            .eq("escalated", True)
            .select("id")
            .execute()
        )

        # 3. If no escalated resolution existed, record the approved response
        if not (result.data or []):
            supabase_client.table("resolutions").insert(
                {
                    "ticket_id": payload.ticket_id,
                    "final_response": payload.final_response,
                    "escalated": False,
                    "resolved_by": payload.reviewer_id,
                    "resolved_at": now,
                }
            ).execute()

        # 4. Record the human review decision
        supabase_client.table("human_reviews").insert(
            {
                "ticket_id": payload.ticket_id,
                "reviewer_id": payload.reviewer_id,
                "original_draft": payload.original_draft,
                "final_draft": payload.final_response,
                "decision": "approved",
                "reviewed_at": now,
            }
        ).execute()

        return {"ok": True, "ticket_id": payload.ticket_id}
    except Exception as e:
        logger.exception(
            "Failed to approve review for ticket %s", payload.ticket_id
        )
        raise HTTPException(
            status_code=500,
            detail=f"Approve failed: {e}",
        ) from e


@app.post("/my_tickets")
async def my_tickets(payload: MyTicketsRequest) -> dict:
    """Return a customer's ticket history including resolutions.

    Uses the service-role key so the joined resolutions are readable regardless
    of client-side RLS policies on the public tables.
    """
    try:
        response = (
            supabase_client.table("tickets")
            .select(
                "id, raw_text, subject, status, customer_email, created_at, "
                "resolutions (*)"
            )
            .eq("user_id", payload.user_id)
            .order("created_at", desc=True)
            .execute()
        )
        return {"tickets": response.data or []}
    except Exception as e:
        logger.exception("Failed to load tickets for user %s", payload.user_id)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to load tickets: {e}",
        ) from e
