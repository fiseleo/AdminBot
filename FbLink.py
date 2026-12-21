"""Facebook 連結清理：還原 share 短網址、移除追蹤參數，並換成可在 Discord 預覽的網域。"""
import os
import re
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

# Discord 預覽用的鏡像網域（facebed 會對 Discordbot 回傳 og 標籤，對一般使用者 302 回 Facebook）
EMBED_HOST = os.getenv("FB_EMBED_HOST", "facebed.com")

URL_RE = re.compile(
    r"https?://(?:(?:www|m|web|mbasic)\.)?(?:facebook\.com|fb\.com|fb\.watch)/[^\s<>|]+",
    re.IGNORECASE,
)

# 瀏覽器 UA 會被 FB 回 400，用非瀏覽器 UA 才會直接拿到 302
_HEADERS = {"User-Agent": "facebookexternalhit/1.1", "Accept-Language": "zh-TW,zh;q=0.9"}
_KEEP_PARAMS = ("v", "fbid", "story_fbid", "id", "set")


def _needs_resolve(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.netloc.lower()
    return host.endswith("fb.watch") or parts.path.startswith("/share/")


async def _resolve(client: httpx.AsyncClient, url: str) -> str:
    """跟隨 share / fb.watch 轉址，直到拿到真正的貼文網址。"""
    for _ in range(4):
        if not _needs_resolve(url):
            return url
        resp = await client.get(url)
        location = resp.headers.get("location")
        if not location:
            return url
        location = str(resp.url.join(location))
        # 被導去登入頁時，真正目標在 next 參數
        parts = urlsplit(location)
        if "login" in parts.path:
            nxt = parse_qs(parts.query).get("next")
            if nxt:
                location = nxt[0]
        url = location
    return url


def _canonical(url: str) -> str | None:
    """把 FB 網址整理成不含追蹤參數的 posts / reel / photo / watch 形式。"""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}

    m = re.match(r"^/reel/(\d+)", path)
    if m:
        return f"https://www.facebook.com/reel/{m.group(1)}"

    if path in ("/story.php", "/permalink.php") and q.get("story_fbid") and q.get("id"):
        return f"https://www.facebook.com/{q['id']}/posts/{q['story_fbid']}"

    if path in ("/photo", "/photo.php") and q.get("fbid"):
        return f"https://www.facebook.com/photo/?fbid={q['fbid']}"

    if path == "/watch" and q.get("v"):
        return f"https://www.facebook.com/watch/?v={q['v']}"

    if path.startswith("/share/") or path in ("/", "/watch", "/login", "/login.php"):
        return None  # 無法還原

    kept = {k: q[k] for k in _KEEP_PARAMS if k in q}
    query = f"?{urlencode(kept)}" if kept else ""
    return f"https://www.facebook.com{path}{query}"


def to_embed(url: str) -> str:
    return url.replace("://www.facebook.com", f"://{EMBED_HOST}", 1)


async def clean_links(content: str) -> dict[str, str]:
    """回傳 {原始網址: 可預覽的乾淨網址}；只包含有變動的網址。"""
    urls = list(dict.fromkeys(URL_RE.findall(content or "")))
    if not urls:
        return {}

    result: dict[str, str] = {}
    async with httpx.AsyncClient(
        headers=_HEADERS, follow_redirects=False, timeout=10.0
    ) as client:
        for original in urls:
            try:
                resolved = await _resolve(client, original)
            except httpx.HTTPError as err:
                print(f"FB 連結還原失敗 {original}: {err}")
                continue
            canonical = _canonical(resolved)
            if canonical:
                result[original] = to_embed(canonical)
    return result
