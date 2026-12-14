from fastapi import APIRouter, HTTPException, Request

router = APIRouter()


@router.get("/api/v1/traces/{thread_id}")
def get_trace(thread_id: str, request: Request):
    trace = request.app.state.tracer.read(thread_id)
    if not trace:
        raise HTTPException(404, "Trace not found")
    return trace
