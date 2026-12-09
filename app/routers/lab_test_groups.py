from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.models.lab_test_group import LabTestGroup, LabTestGroupItem
from app.schemas.lab_test_group import LabTestGroupCreate, LabTestGroupOut, LabTestGroupUpdate

router = APIRouter(prefix="/api/lab-test-groups", tags=["Lab Test Group"])


def _to_out(group: LabTestGroup) -> LabTestGroupOut:
    return LabTestGroupOut(
        id=group.id,
        title=group.title,
        doctor=group.doctor,
        tests=[item.test_name for item in group.tests],
        created_at=group.created_at,
        updated_at=group.updated_at,
    )


def _set_tests(group: LabTestGroup, test_names: list[str]) -> None:
    group.tests.clear()
    group.tests.extend(
        LabTestGroupItem(test_name=name.strip(), position=i)
        for i, name in enumerate(test_names)
        if name.strip()
    )


@router.get("", response_model=list[LabTestGroupOut])
def list_groups(
    search: str | None = Query(default=None, description="Case-insensitive substring match on title"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    stmt = select(LabTestGroup).options(selectinload(LabTestGroup.tests)).order_by(LabTestGroup.title)
    if search:
        stmt = stmt.where(LabTestGroup.title.ilike(f"%{search}%"))
    stmt = stmt.offset(skip).limit(limit)
    groups = db.execute(stmt).scalars().all()
    return [_to_out(g) for g in groups]


@router.get("/{group_id}", response_model=LabTestGroupOut)
def get_group(group_id: int, db: Session = Depends(get_db)):
    group = db.get(LabTestGroup, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Lab test group not found")
    return _to_out(group)


@router.post("", response_model=LabTestGroupOut, status_code=201)
def create_group(payload: LabTestGroupCreate, db: Session = Depends(get_db)):
    group = LabTestGroup(title=payload.title.strip(), doctor=(payload.doctor or "").strip() or None)
    _set_tests(group, payload.tests)
    db.add(group)
    db.commit()
    db.refresh(group)
    return _to_out(group)


@router.put("/{group_id}", response_model=LabTestGroupOut)
def update_group(group_id: int, payload: LabTestGroupUpdate, db: Session = Depends(get_db)):
    group = db.get(LabTestGroup, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Lab test group not found")
    group.title = payload.title.strip()
    group.doctor = (payload.doctor or "").strip() or None
    _set_tests(group, payload.tests)
    db.commit()
    db.refresh(group)
    return _to_out(group)


@router.delete("/{group_id}", status_code=204)
def delete_group(group_id: int, db: Session = Depends(get_db)):
    group = db.get(LabTestGroup, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Lab test group not found")
    db.delete(group)
    db.commit()
