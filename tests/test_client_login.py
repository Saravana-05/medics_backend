import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException

from app.routers import auth
from app.services import client_auth


class LoginTests(unittest.TestCase):
    def test_username_login(self):
        with TemporaryDirectory() as root, patch.object(client_auth, "USER_DB", Path(root) / "Users.db"):
            client_auth.seed_samples()
            client_auth.seed_samples()
            for username, role in [("opdesk", "doctor"), ("frontdesk", "office"),
                                   ("platformdesk", "platform"), ("doctor", "doctor")]:
                user = auth.login(username.upper(), "Password@123")
                self.assertEqual((user["username"], user["role"]), (username, role))
                self.assertEqual(set(user), {"id", "name", "username", "role", "roleName"})
            for desk in ("opdesk", "frontdesk", "platformdesk"):
                self.assertEqual(auth.login(f"{desk}@gmail.com", "Password@123")["username"], desk)
            for credentials in [("opdesk", "wrong"), ("unknown", "Password@123"),
                                ("opdesk@gmail.com", "wrong"), ("opdesk@other.test", "Password@123")]:
                with self.assertRaises(HTTPException) as error:
                    auth.login(*credentials)
                self.assertEqual(error.exception.status_code, 401)
