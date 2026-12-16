"""Download only the current search's public candidates into the owner's thread."""

import asyncio
import hashlib
import io
import logging
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from PIL import Image, ImageOps

from deerflow.community.url_safety import resolve_public_addresses, safe_public_result_url
from deerflow.config.paths import get_paths, make_safe_user_id

_MAX_BYTES = 5 * 1024 * 1024
_MAX_PIXELS = 20_000_000
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
logger = logging.getLogger(__name__)


def _public_url(value: object) -> str:
    url = safe_public_result_url(value)
    try:
        parsed = urlsplit(url)
        if not parsed.hostname or "." not in parsed.hostname or parsed.username is not None or parsed.password is not None:
            return ""
        if parsed.port not in (None, 443 if parsed.scheme == "https" else 80) or "\\" in url or len(url) > 2048:
            return ""
    except ValueError:
        return ""
    return url


def _jpeg(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > _MAX_PIXELS or min(image.size) < 96:
            raise ValueError("Invalid image size")
        image.thumbnail((1600, 1600))
        output = io.BytesIO()
        ImageOps.exif_transpose(image).convert("RGB").save(output, "JPEG", quality=88)
        return output.getvalue()


async def _download(url: str) -> bytes:
    # Keep TLS certificate validation and SNI on the original host, but connect
    # to a validated numeric address. Do not share cookies across candidates.
    target = httpx.URL(url)
    addresses = await asyncio.to_thread(resolve_public_addresses, target.host)
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=8) as client:
        async with client.stream(
            "GET",
            target.copy_with(host=str(addresses[0])),
            headers={"Host": target.raw_host.decode("ascii"), "Accept-Encoding": "identity", "Accept": "image/jpeg,image/png,image/webp"},
            extensions={"sni_hostname": target.raw_host.decode("ascii")},
        ) as response:
            if response.status_code != 200 or response.headers.get("content-type", "").split(";")[0].strip().lower() not in _IMAGE_TYPES:
                raise ValueError("Image unavailable")
            if response.headers.get("content-encoding", "identity").lower() != "identity" or int(response.headers.get("content-length", "0")) > _MAX_BYTES:
                raise ValueError("Invalid image payload")
            data = bytearray()
            async for chunk in response.aiter_raw(65536):
                if len(data) + len(chunk) > _MAX_BYTES:
                    raise ValueError("Oversized image")
                data.extend(chunk)
    return await asyncio.to_thread(_jpeg, bytes(data))


def _save(data: bytes, thread_id: str, owner: str) -> str:
    paths = get_paths()
    owner = make_safe_user_id(owner)
    root = paths.sandbox_work_dir(thread_id, user_id=owner) / "public-images"
    name = f"{uuid4().hex}.jpg"
    virtual = f"/mnt/user-data/workspace/public-images/{name}"
    file = paths.resolve_virtual_path(thread_id, virtual, user_id=owner)
    if root.resolve() != paths.base_dir.resolve() / root.relative_to(paths.base_dir) or file.parent != root.resolve():
        raise ValueError("Invalid thread path")
    root.mkdir(parents=True, exist_ok=True)
    with file.open("xb") as output:
        output.write(data)
    return virtual


def _relevance(title: str, query: str) -> int:
    # Prefer exact names, model numbers and adjacent CJK pairs over site order.
    text = title.casefold()
    words = re.findall(r"[a-z0-9]{2,}|[\u3400-\u9fff]{2,}", query.casefold())
    score = 0
    for word in words:
        if word in text:
            score += len(word)
        elif not word.isascii():
            score += sum(word[i : i + 2] in text for i in range(len(word) - 1))
    return score


async def collect_images(rows: list, query: str, thread_id: str, owner: str) -> tuple[list[dict], list[dict]]:
    """Return decoded illustrations, or public source pages if all downloads fail."""
    candidates = {}
    for row in rows[:8]:
        if not isinstance(row, dict) or not isinstance(row.get("title"), str):
            continue
        url = _public_url(row.get("imageUrl"))
        page = _public_url(row.get("hostPageUrl"))
        title = row["title"].strip()[:220]
        score = _relevance(title, query)
        if url and page and score and url not in candidates:
            candidates[url] = (score, page, title)
    ranked = sorted(candidates, key=lambda url: candidates[url][0], reverse=True)
    pages = {}
    for url in ranked:
        _, page, title = candidates[url]
        pages.setdefault(page, {"source_url": page, "title": title})
    images = []
    seen = set()

    async def fetch(url: str):
        try:
            async with asyncio.timeout(10):
                return await _download(url)
        except (OSError, ValueError, httpx.HTTPError, httpx.InvalidURL, Image.DecompressionBombError, SyntaxError):
            return None

    # Refill failed slots immediately. Give slow peers a short grace period
    # once the first picture is ready, without losing already decoded images.
    deadline = asyncio.get_running_loop().time() + 20
    pending = {}
    try:
        while ranked or pending:
            while ranked and len(pending) < 4 and not images:
                url = ranked.pop(0)
                pending[asyncio.create_task(fetch(url))] = url
            if not pending:
                break
            done, _ = await asyncio.wait(pending, timeout=max(0, deadline - asyncio.get_running_loop().time()), return_when=asyncio.FIRST_COMPLETED)
            if not done:
                break
            for task in sorted(done, key=lambda t: candidates[pending[t]][0], reverse=True):
                url = pending.pop(task)
                data = task.result()
                if not data:
                    continue
                digest = hashlib.sha256(data).digest()
                if digest in seen:
                    continue
                seen.add(digest)
                images.append((url, data))
                deadline = min(deadline, asyncio.get_running_loop().time() + 1.5)
            if len(images) >= 3:
                break
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    selected = []
    for url, data in sorted(images, key=lambda entry: candidates[entry[0]][0], reverse=True)[:3]:
        _, page, title = candidates[url]
        path = await asyncio.to_thread(_save, data, thread_id, owner)
        selected.append({"path": path, "source_url": page, "title": title})
    logger.info("Public images candidates=%d relevant=%d saved=%d", len(rows), len(candidates), len(selected))
    return selected, [] if selected else list(pages.values())[:3]
