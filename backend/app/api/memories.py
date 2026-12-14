from fastapi import Depends, APIRouter, HTTPException, Query, Request

from app.memory.episodic_store import EpisodicMemoryStore
from app.schemas.state import IncidentFingerprint

router = APIRouter(prefix="/api/v1/memories")


def memory_store(request: Request) -> EpisodicMemoryStore:
    settings = request.app.state.settings
    return EpisodicMemoryStore(settings.memory_path, settings.target_mode)


@router.get("")
def recent(limit: int = Query(50, ge=1, le=50),
           store: EpisodicMemoryStore = Depends(memory_store)) -> list[IncidentFingerprint]:
    return store.list_recent(limit)


@router.delete("/{case_id}")
def remove(case_id: str, store: EpisodicMemoryStore = Depends(memory_store)):
    if not store.delete(case_id):
        raise HTTPException(404, "Memory not found")
    return {"deleted": case_id}
