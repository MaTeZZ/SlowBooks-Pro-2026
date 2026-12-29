"""/api/edition/month: Month end. Not made yet."""

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/edition/month", tags=["edition"], include_in_schema=False)


@router.get("/{month}")
def show():
    raise HTTPException(404, "This version of PraxeumBooks has no month end yet.")
