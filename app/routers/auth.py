import os

from fastapi import APIRouter, Form, HTTPException

from app.core.config import IS_FROZEN
from app.services import client_auth

router = APIRouter(prefix="/api/users")
DESKTOP = IS_FROZEN or os.environ.get("EMEDIX_DESKTOP") == "1"


@router.get("/setup")
def setup():
    return {"desktop": DESKTOP, "client_id": client_auth.assigned_client() if DESKTOP else ""}


@router.post("/login")
def login(client_id: str = Form(..., max_length=64), email: str = Form(..., max_length=254),
          password: str = Form(..., max_length=512)):
    user = client_auth.authenticate(client_id, email, password)
    if not user or (DESKTOP and user["client_id"].casefold() != client_auth.assigned_client().casefold()):
        raise HTTPException(401, "Invalid Client ID, email or password.")
    return user
