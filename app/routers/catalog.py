"""Generic CRUD router factory for simple name-only catalog tables
(Drug, Service — identical shape: id/name/created_at/updated_at).
Building one router per call keeps /api/drugs and /api/services as
separate, independently-documented endpoint groups in the OpenAPI docs."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.catalog import CatalogItemCreate, CatalogItemOut, CatalogItemUpdate


def make_catalog_router(model, prefix: str, tag: str) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=[tag])

    @router.get("", response_model=list[CatalogItemOut])
    def list_items(
        search: str | None = Query(default=None, description="Case-insensitive substring match on name"),
        skip: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
        db: Session = Depends(get_db),
    ):
        stmt = select(model).order_by(model.name)
        if search:
            stmt = stmt.where(model.name.ilike(f"%{search}%"))
        stmt = stmt.offset(skip).limit(limit)
        return db.execute(stmt).scalars().all()

    @router.get("/{item_id}", response_model=CatalogItemOut)
    def get_item(item_id: int, db: Session = Depends(get_db)):
        item = db.get(model, item_id)
        if not item:
            raise HTTPException(status_code=404, detail=f"{tag} not found")
        return item

    @router.post("", response_model=CatalogItemOut, status_code=201)
    def create_item(payload: CatalogItemCreate, db: Session = Depends(get_db)):
        item = model(name=payload.name.strip())
        db.add(item)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail=f"{tag} '{payload.name}' already exists")
        db.refresh(item)
        return item

    @router.put("/{item_id}", response_model=CatalogItemOut)
    def update_item(item_id: int, payload: CatalogItemUpdate, db: Session = Depends(get_db)):
        item = db.get(model, item_id)
        if not item:
            raise HTTPException(status_code=404, detail=f"{tag} not found")
        item.name = payload.name.strip()
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail=f"{tag} '{payload.name}' already exists")
        db.refresh(item)
        return item

    @router.delete("/{item_id}", status_code=204)
    def delete_item(item_id: int, db: Session = Depends(get_db)):
        item = db.get(model, item_id)
        if not item:
            raise HTTPException(status_code=404, detail=f"{tag} not found")
        db.delete(item)
        db.commit()

    return router
