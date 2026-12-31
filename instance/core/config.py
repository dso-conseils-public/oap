import os

class Settings:
    PROJECT_NAME: str = f"OAP {os.environ['APP_TENANT']}" if os.environ.get("APP_TENANT") else "OAP"
    PROJECT_VERSION: str = "0.5.1"

settings = Settings()