from app.models.drug import Drug
from app.routers.catalog import make_catalog_router

router = make_catalog_router(Drug, prefix="/api/drugs", tag="Drug")
