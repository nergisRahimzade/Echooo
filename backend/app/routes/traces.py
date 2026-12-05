"""B7 Trace record (Backend): GET /traces/latest, one record per sentence.

GET /traces/latest (Bearer token) -> the caller's most recently updated sentence trace:
  {sentence_id, version_id, confirmed, learning, updated_at}
`learning` is L7's result for the confirmed version ({patterns, fixes_learned_from}) or null.
404 no_trace when the caller has none. Only the caller's own traces are ever returned.
"""

from fastapi import APIRouter, Depends, HTTPException

from app.auth import current_user_id
from app.db import get_db
from app.services.traces import latest_trace

router = APIRouter(tags=["traces"])


@router.get("/traces/latest")
async def get_latest_trace(caller_id: str = Depends(current_user_id)) -> dict:
    trace = await latest_trace(get_db(), caller_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="no_trace")
    return {
        "sentence_id": trace["sentence_id"],
        "version_id": trace.get("version_id"),
        "confirmed": bool(trace.get("confirmed", False)),
        "learning": trace.get("learning"),
        "updated_at": trace.get("updated_at"),
    }
