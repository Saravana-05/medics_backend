from app.core.config import TEMPLATE_DB, PROFILE_DB, DATA_DIR

print("Template Database:", TEMPLATE_DB.exists())
print("Profile Database:", PROFILE_DB.exists())
print("Data Folder:", DATA_DIR.exists())