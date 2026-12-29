"""/api/edition/reminders: payment reminders. Not made yet."""

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/edition/reminders", tags=["edition"], include_in_schema=False)


@router.get("")
def show():
    raise HTTPException(404, "This version of PraxeumBooks has no payment reminders yet.")
