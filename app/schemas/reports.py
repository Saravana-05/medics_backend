from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReportFilter(BaseModel):
    name: str
    label: str
    type: Literal['date', 'text', 'select']
    options: list[str] = Field(default_factory=list)


class ReportMetadata(BaseModel):
    report_id: str
    name: str
    description: str
    template_filename: str
    available_filters: list[ReportFilter]


class ReportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    report_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    doctor_id: str | None = Field(default=None, max_length=250)
    department: str | None = Field(default=None, max_length=250)
    status: str | None = Field(default=None, max_length=64)
    filters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode='after')
    def validate_date_range(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError('Start date must be on or before end date')
        return self


class SaveTemplateRequest(BaseModel):
    template_name: str = Field(max_length=100)
    mrt_json: dict[str, Any]
