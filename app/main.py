from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.core.config import FRONTEND_ORIGIN
from app.routers import books, drugs, lab_test_groups, services

app = FastAPI(title="Medics Catalog API", version="1.0.0")

frontend_origins = list(dict.fromkeys(settings.cors_origin_list + [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]))
if FRONTEND_ORIGIN and FRONTEND_ORIGIN not in frontend_origins:
    frontend_origins.append(FRONTEND_ORIGIN)

app.add_middleware(
    CORSMiddleware,
    allow_origins=frontend_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(books.router)
app.include_router(drugs.router)
app.include_router(services.router)
app.include_router(lab_test_groups.router)


@app.get("/health", tags=["Health"])
def health():
    return {"status": "ok"}
