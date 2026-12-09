import sqlite3

from app.core.config import TEMPLATE_DB, PROFILE_DB

# Check template database
template_connection = sqlite3.connect(TEMPLATE_DB)
print("Template database connection successful!")

template_connection.close()

# Check profile database
profile_connection = sqlite3.connect(PROFILE_DB)
print("Profile.db connection successful!")

profile_connection.close()