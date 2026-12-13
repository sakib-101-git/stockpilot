"""Chat endpoint for the AI assistant.

The dashboard used to import app.services.assistant straight into the
Streamlit process, which meant the dashboard needed the database URL, the
JWT secret and the Gemini key just to start a chat, and crashed on a
deployment that (correctly) only gives it the API's address. The assistant
now runs here, behind the same login as every other endpoint, and the
dashboard stays a thin client.

The API is stateless, so the client sends the earlier turns with each
question. The tenant always comes from the signed-in user, never from the
request body, so a conversation cannot reach another tenant's data.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import User

router = APIRouter(prefix="/assistant", tags=["assistant"])
logger = get_logger("stockpilot.assistant")

MAX_HISTORY_TURNS = 20


class ChatTurn(BaseModel):
    role: Literal["user", "model"]
    text: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=MAX_HISTORY_TURNS * 2)


class ChatResponse(BaseModel):
    answer: str


@router.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest, current_user: User = Depends(get_current_user)) -> ChatResponse:
    # A plain (sync) endpoint on purpose: FastAPI runs it in a worker thread,
    # where the assistant's tools can start their own event loop safely.
    if not settings.gemini_api_key:
        raise HTTPException(
            status_code=503, detail="the assistant is not configured on this deployment"
        )

    from app.services.assistant import Assistant

    history = [(turn.role, turn.text) for turn in body.history[-MAX_HISTORY_TURNS * 2 :]]
    try:
        answer = Assistant(current_user.tenant_id, history=history).ask(body.message)
    except Exception:
        logger.exception("assistant call failed")
        raise HTTPException(
            status_code=502, detail="the assistant could not answer just now, try again"
        ) from None
    return ChatResponse(answer=answer or "I couldn't find an answer to that.")
