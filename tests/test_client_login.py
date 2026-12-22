import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException

from app.routers import auth
from app.services import client_auth


class ClientLoginTests(unittest.TestCase):
    def test_client_credentials_and_desktop_assignment(self):
        with TemporaryDirectory() as root, patch.object(client_auth, "CLIENT_DB", Path(root) / "Clients.db"),                 patch.object(client_auth, "load_setting", lambda key, default: default):
            client_auth.seed_samples()
            client_auth.seed_samples()
            with patch.object(auth, "DESKTOP", False):
                self.assertEqual(auth.setup(), {"desktop": False, "client_id": ""})
                for email, role in [("opdesk@gmail.com", "doctor"), ("frontdesk@gmail.com", "office"),
                                    ("platformdesk@gmail.com", "platform"), ("doctor@demo.test", "doctor")]:
                    code = "TEST002" if email == "doctor@demo.test" else "TEST001"
                    user = auth.login(code, email, "Password@123")
                    self.assertEqual((user["client_id"], user["role"]), (code, role))
                    self.assertNotIn("password_hash", user)
                with self.assertRaises(HTTPException):
                    auth.login("TEST002", "opdesk@gmail.com", "Password@123")
                with self.assertRaises(HTTPException):
                    auth.login("TEST001", "opdesk@gmail.com", "incorrect")
            with patch.object(auth, "DESKTOP", True):
                self.assertEqual(auth.setup(), {"desktop": True, "client_id": "TEST001"})
                with self.assertRaises(HTTPException):
                    auth.login("TEST002", "doctor@demo.test", "Password@123")
