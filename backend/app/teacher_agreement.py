"""Teacher agreement acceptance (ADR-088). The page reads the text through Supabase RLS."""
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.auth import get_current_user
from app.db import get_supabase_client

teacher_agreement_router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}


class Acceptance(BaseModel):
    version: int = Field(ge=1)
    text_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@teacher_agreement_router.post("/me/teacher-agreement")
def accept_agreement(payload: Acceptance, response: Response, user=Depends(get_current_user)):
    try:
        result = get_supabase_client().rpc("accept_teacher_agreement", {
            "p_user_id": str(user.id), "p_version": payload.version,
            "p_body_sha256": payload.text_sha256,
        }).execute().data
        status = result["status"]
    except Exception:
        raise HTTPException(503, "teacher_agreement_unavailable", headers=_NO_STORE) from None
    if status != 200:
        raise HTTPException(status, result["detail"], headers=_NO_STORE)
    response.headers.update(_NO_STORE)
    return {"version": payload.version, "accepted_at": result["accepted_at"]}
