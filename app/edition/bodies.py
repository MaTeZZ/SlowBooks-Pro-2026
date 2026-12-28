"""What a request to the edition may hold, over upstream's own rules."""

import re

from fastapi import HTTPException
from pydantic import model_validator

from app.schemas import common

# Half of a character that takes two, such as an emoji cut in the middle:
# JSON carries it, and no page, no paper and no table can hold it.
HALF = re.compile("[\ud800-\udfff]")


class StrictModel(common.StrictModel):
    @model_validator(mode="before")
    @classmethod
    def _whole_characters(cls, data):
        if _has_half(data):
            # not a ValueError: the app's answer to that repeats the text, and
            # cannot be sent either
            raise HTTPException(422, "One character in this text is broken. Type the text again without it.")
        return data


def _has_half(value) -> bool:
    if isinstance(value, str):
        return bool(HALF.search(value))
    if isinstance(value, dict):
        return any(_has_half(v) for pair in value.items() for v in pair)
    return isinstance(value, list) and any(_has_half(v) for v in value)
