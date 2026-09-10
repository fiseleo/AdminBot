import os

DISCORD_CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", "")
DISCORD_REDIRECT_URI = os.environ.get("DISCORD_REDIRECT_URI", "http://localhost:8080/callback")

WEB_SECRET_KEY = os.environ.get("WEB_SECRET_KEY", "change-me-please")
WEB_HOST = os.environ.get("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))

ADMIN_ROLE_NAME = os.environ.get("ADMIN_ROLE_NAME", "admin")

# 圖片附件備份：關閉後只保留 Discord 原始連結（會過期）
ATTACHMENT_BACKUP = os.environ.get("ATTACHMENT_BACKUP", "1") not in ("0", "false", "False")
ATTACHMENT_MAX_BYTES = int(os.environ.get("ATTACHMENT_MAX_MB", "8")) * 1024 * 1024
# 圖片備份保留天數，0 = 永久保留
ATTACHMENT_RETENTION_DAYS = int(os.environ.get("ATTACHMENT_RETENTION_DAYS", "30"))
