from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class LabTestGroupBase(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    doctor: str | None = Field(default=None, max_length=255)
    tests: list[str] = Field(default_factory=list, description="Ordered list of test names in this group")


class LabTestGroupCreate(LabTestGroupBase):
    pass


class LabTestGroupUpdate(LabTestGroupBase):
    pass


class LabTestGroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    doctor: str | None
    tests: list[str]
    created_at: datetime
    updated_at: datetime
