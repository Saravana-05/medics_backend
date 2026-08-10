from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import drugs, lab_test_groups, services

app = FastAPI(title="Medics Catalog API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(drugs.router)
app.include_router(services.router)
app.include_router(lab_test_groups.router)


@app.get("/health", tags=["Health"])
def health():
    return {"status": "ok"}
