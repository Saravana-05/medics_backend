from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _blank_to_none(value):
    return None if isinstance(value, str) and value.strip() in ("", "<None>") else value


PersonnelDate = Annotated[date | None, BeforeValidator(_blank_to_none)]
Coordinate = Annotated[float | None, BeforeValidator(_blank_to_none)]
HistoryKind = Literal["designations", "qualifications"]


class WorkAssignmentOptions(BaseModel):
    clinical_division: str | None = None
    clinical_field: str | None = None
    assigned_departments: str | None = None
    assigned_shift: str | None = None


class HistoryFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_id: str | None = None
    serial_no: int | None = None


class DesignationHistoryRequest(HistoryFields):
    desig_history_id: str | None = Field(default=None, max_length=20)
    designation: str | None = Field(default=None, max_length=100)
    appointment_type: str | None = Field(default=None, max_length=50)
    appointment_date: PersonnelDate = None
    appointment_doc: str | None = Field(default=None, max_length=80)


class DesignationHistoryResponse(DesignationHistoryRequest):
    desig_history_id: str
    staff_id: str
    serial_no: int


class QualificationHistoryRequest(HistoryFields):
    qual_history_id: str | None = Field(default=None, max_length=20)
    qualification: str | None = Field(default=None, max_length=50)
    qualified_discipline: str | None = Field(default=None, max_length=50)
    field_of_study: str | None = Field(default=None, max_length=50)
    course_level: str | None = Field(default=None, max_length=50)
    course_name: str | None = Field(default=None, max_length=60)
    course_long_name: str | None = Field(default=None, max_length=75)
    course_duration: str | None = Field(default=None, max_length=15)
    regulatory_authority: str | None = Field(default=None, max_length=60)
    qualified_date: PersonnelDate = None
    institution: str | None = Field(default=None, max_length=75)
    qualified_doc: str | None = Field(default=None, max_length=80)
    note: str | None = Field(default=None, max_length=250)


class QualificationHistoryResponse(QualificationHistoryRequest):
    qual_history_id: str
    staff_id: str
    serial_no: int


class StaffProfileFields(WorkAssignmentOptions):
    name_prefix: str | None = Field(default=None, max_length=20)
    staff_name: str | None = Field(default=None, max_length=100)
    initial: str | None = Field(default=None, max_length=20)
    work_status: str | None = Field(default=None, max_length=50)
    profile_status: str | None = Field(default=None, max_length=30)
    designation: str | None = Field(default=None, max_length=100)
    qualification: str | None = Field(default=None, max_length=50)
    addr1: str | None = Field(default=None, max_length=120)
    addr2: str | None = Field(default=None, max_length=120)
    city: str | None = Field(default=None, max_length=60)
    pin: str | None = Field(default=None, max_length=15)
    state: str | None = Field(default=None, max_length=60)
    country: str | None = Field(default=None, max_length=60)
    phone1: str | None = Field(default=None, max_length=25)
    phone2: str | None = Field(default=None, max_length=25)
    user_group: str | None = Field(default=None, max_length=254)
    username: str | None = Field(default=None, max_length=254)
    latitude: Coordinate = None
    longitude: Coordinate = None
    gender: str | None = Field(default=None, max_length=25)
    dob: PersonnelDate = None
    marital_status: str | None = Field(default=None, max_length=30)
    blood_group: str | None = Field(default=None, max_length=8)
    photo: str | None = Field(default=None, max_length=255)
    care_of_relationship: str | None = Field(default=None, max_length=50)
    care_of_name: str | None = Field(default=None, max_length=100)
    care_of_phone_1: str | None = Field(default=None, max_length=25)
    care_of_phone_2: str | None = Field(default=None, max_length=25)
    qualified_discipline: str | None = Field(default=None, max_length=50)


class StaffProfileRequest(StaffProfileFields):
    expected_revision: str | None = None
    designation_history: list[DesignationHistoryRequest] | None = None
    qualification_history: list[QualificationHistoryRequest] | None = None


class StaffProfileResponse(StaffProfileFields):
    staff_id: str
    staff_name: str
    profile_status: str
    designation_history_id: str | None = None
    qualification_history_id: str | None = None
    designation_history: list[DesignationHistoryResponse] | None = None
    qualification_history: list[QualificationHistoryResponse] | None = None
    revision: str | None = None
    history_id_map: dict[str, dict[str, str]] | None = None


class StaffDirectoryResponse(BaseModel):
    staff: list[StaffProfileResponse]
    counts: dict[str, int]


class PhotoUploadResponse(BaseModel):
    photo: str
    revision: str


class DocumentUploadResponse(BaseModel):
    filename: str
    revision: str
