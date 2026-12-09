from app.models.service import Service
from app.routers.catalog import make_catalog_router

router = make_catalog_router(Service, prefix="/api/services", tag="Service")
