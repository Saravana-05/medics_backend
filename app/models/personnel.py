from sqlalchemy import CheckConstraint, Column, Date, Float, ForeignKey, String
from sqlalchemy.orm import DeclarativeBase


class PersonnelBase(DeclarativeBase):
    pass


class StaffProfile(PersonnelBase):
    __tablename__ = "staff_profile"

    staff_id = Column(String(20), primary_key=True)
    name_prefix = Column(String(20))
    staff_name = Column(String(100), nullable=False)
    initial = Column(String(20))
    work_status = Column(String(50))
    profile_status = Column(String(30), nullable=False, default="Active & Visible")
    designation = Column(String(100))
    qualification = Column(String(50))
    clinical_division = Column(String(160))
    clinical_field = Column(String(300))
    assigned_departments = Column(String(160))
    assigned_shift = Column(String(220))
    addr1 = Column(String(120))
    addr2 = Column(String(120))
    city = Column(String(60))
    pin = Column(String(15))
    state = Column(String(60))
    country = Column(String(60))
    phone1 = Column(String(25))
    phone2 = Column(String(25))
    user_group = Column(String(254), nullable=True)
    username = Column(String(254))
    latitude = Column(Float)
    longitude = Column(Float)
    gender = Column(String(25))
    dob = Column(Date)
    marital_status = Column(String(30))
    blood_group = Column(String(8))
    photo = Column(String(255))
    care_of_relationship = Column(String(50))
    care_of_name = Column(String(100))
    care_of_phone_1 = Column(String(25))
    care_of_phone_2 = Column(String(25))
    designation_history_id = Column(String(20), ForeignKey("designation_history.desig_history_id", ondelete="SET NULL"))
    qualification_history_id = Column(String(20), ForeignKey("qualification_history.qual_history_id", ondelete="SET NULL"))
    qualified_discipline = Column(String(50))

    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90", name="staff_latitude_range"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="staff_longitude_range"),
    )


class DesignationHistory(PersonnelBase):
    __tablename__ = "designation_history"

    desig_history_id = Column(String(20), primary_key=True)
    staff_id = Column(String(20), ForeignKey("staff_profile.staff_id"), nullable=False, index=True)
    designation = Column(String(100))
    appointment_type = Column(String(50))
    appointment_date = Column(Date)
    appointment_doc = Column(String(80))


class QualificationHistory(PersonnelBase):
    __tablename__ = "qualification_history"

    qual_history_id = Column(String(20), primary_key=True)
    staff_id = Column(String(20), ForeignKey("staff_profile.staff_id"), nullable=False, index=True)
    qualification = Column(String(50))
    qualified_discipline = Column(String(50))
    field_of_study = Column(String(50))
    course_level = Column(String(50))
    course_name = Column(String(60))
    course_long_name = Column(String(75))
    course_duration = Column(String(15))
    regulatory_authority = Column(String(60))
    qualified_date = Column(Date)
    institution = Column(String(75))
    qualified_doc = Column(String(80))
    note = Column(String(250))
