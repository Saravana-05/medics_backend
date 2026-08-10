from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class CatalogItemBase(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class CatalogItemCreate(CatalogItemBase):
    pass


class CatalogItemUpdate(CatalogItemBase):
    pass


class CatalogItemOut(CatalogItemBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime
