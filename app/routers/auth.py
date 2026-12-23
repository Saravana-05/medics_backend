from fastapi import APIRouter, Form, HTTPException

from app.services import client_auth

router = APIRouter(prefix="/api/users")


@router.post("/login")
def login(username: str = Form(..., min_length=1, max_length=254),
          password: str = Form(..., min_length=1, max_length=512)):
    user = client_auth.authenticate(username, password)
    if not user:
        raise HTTPException(401, "Invalid username or password.")
    return user
