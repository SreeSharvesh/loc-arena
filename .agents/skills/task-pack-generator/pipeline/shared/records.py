"""Strict records and nonempty text used by task generation."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Text = Annotated[str, Field(min_length=1)]


class Record(BaseModel):
    """Unknown fields are errors, including constraints an attack path generator tries to add."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
