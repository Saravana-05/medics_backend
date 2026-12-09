from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import TimestampMixin


class LabTestGroup(Base, TimestampMixin):
    """A named bundle of lab tests (e.g. "Diabetic Profile") prescribed
    together — matches the frontend's Lab Group side-panel entries."""

    __tablename__ = "lab_test_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    doctor: Mapped[str | None] = mapped_column(String(255), nullable=True)

    tests: Mapped[list["LabTestGroupItem"]] = relationship(
        back_populates="group", cascade="all, delete-orphan", order_by="LabTestGroupItem.position"
    )


class LabTestGroupItem(Base):
    """One test name inside a LabTestGroup, in display order."""

    __tablename__ = "lab_test_group_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("lab_test_groups.id", ondelete="CASCADE"), nullable=False)
    test_name: Mapped[str] = mapped_column(String(255), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    group: Mapped["LabTestGroup"] = relationship(back_populates="tests")
