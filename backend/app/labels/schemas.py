from typing import Annotated, Final, Literal, Self
from unicodedata import category, normalize
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

LabelID = UUID | Literal["system:human_assistance"]
HUMAN_ASSISTANCE_ID: Final = "system:human_assistance"
LabelColor = Literal["slate", "red", "orange", "amber", "green", "teal", "blue"]


def normalize_display_name(value: str) -> str:
    if any(category(character) in {"Cc", "Cs"} for character in value):
        raise ValueError("Label names cannot contain control characters or surrogates.")
    return normalize("NFC", value)


LabelName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=80),
    AfterValidator(normalize_display_name),
    StringConstraints(max_length=80),
]


class LabelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: LabelName
    color: LabelColor


class LabelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: LabelName | None = None
    color: LabelColor | None = None

    @model_validator(mode="after")
    def require_changes(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set
        ):
            raise ValueError("Provide a name, a color, or both; null is not allowed.")
        return self


class LabelDetails(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: LabelID
    name: str
    color: LabelColor
    kind: Literal["custom", "system"] = "custom"


class LabelCatalogEntry(LabelDetails):
    customer_count: int = Field(ge=0)
