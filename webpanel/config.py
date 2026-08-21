import os

DISCORD_CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", "")
DISCORD_REDIRECT_URI = os.environ.get("DISCORD_REDIRECT_URI", "http://localhost:8080/callback")

WEB_SECRET_KEY = os.environ.get("WEB_SECRET_KEY", "change-me-please")
WEB_HOST = os.environ.get("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))

ADMIN_ROLE_NAME = os.environ.get("ADMIN_ROLE_NAME", "admin")
