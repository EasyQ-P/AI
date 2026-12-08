"""데이터수집모듈 — T-04 (7.4.6).

source 하나는 파일 URL 하나다. 강좌 페이지를 따라가며 모으지 않는다.
허용 라이선스(3.1)의 https 파일만 받고, 나머지는 빼고 이유를 돌려준다(장애 602는 API 프로세스가 남긴다).
받은 파일은 out_dir에 manifest.json과 함께 둔다. 학습에 쓰려면 라벨링 뒤 7.4.2로 등록한다.
"""

import hashlib
import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

ALLOWED_LICENSES = ("CC BY-NC-SA 4.0", "CC BY-SA 4.0", "CC BY 4.0", "MIT")
BLOCKED_DOMAINS = ("aihub.or.kr",)  # 반출 금지 · 로그인 필요(3.1.3)
MAX_BYTES = 200 * 1024 * 1024  # OCW 강좌 묶음 zip(약 100 MB)까지
TIMEOUT_SECONDS = 30.0
CHUNK_BYTES = 64 * 1024
MANIFEST = "manifest.json"
USER_AGENT = "easyq-collector/1.0"

EXTENSIONS = (".pdf", ".txt", ".md", ".html", ".htm", ".csv", ".json", ".jsonl", ".zip")
CONTENT_TYPE_EXTENSIONS = {
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/html": ".html",
    "text/csv": ".csv",
    "application/json": ".json",
    "application/zip": ".zip",
}


class SourceExcluded(Exception):
    """이 항목만 빼고 나머지는 계속한다. 메시지는 그대로 장애 기록에 남으므로 주소 · 본문을 넣지 않는다."""


def _normalize_license(value: str) -> str:
    return "".join(value.split()).casefold()


_ALLOWED = {_normalize_license(name) for name in ALLOWED_LICENSES}


def url_problem(url: str) -> Optional[str]:
    """받으면 안 되는 주소면 이유, 괜찮으면 None."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return "invalid url"
    if parts.scheme.lower() != "https":
        return "only https is allowed"
    if not host:
        return "invalid url"
    if parts.username or parts.password:
        return "url with credentials is not allowed"
    if any(host == domain or host.endswith("." + domain) for domain in BLOCKED_DOMAINS):
        return "blocked domain"
    return None


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """옮겨 간 주소에도 같은 규칙을 적용한다(https → http, 막은 주소로 넘기기 방지)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        problem = url_problem(newurl)
        if problem:
            raise SourceExcluded(f"redirect refused: {problem}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url: str, timeout: float):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.build_opener(_CheckedRedirect).open(request, timeout=timeout)


def _download(url: str, opener: Callable, max_bytes: int) -> tuple:
    """(본문, Content-Type). 접속 실패 · 크기 초과 · 중간에 끊김은 SourceExcluded."""
    too_large = f"larger than {max_bytes} bytes"
    try:
        with opener(url, TIMEOUT_SECONDS) as response:
            declared = response.headers.get("Content-Length")
            length = int(declared) if declared and declared.isdigit() else None
            if length is not None and length > max_bytes:
                raise SourceExcluded(too_large)
            body = bytearray()
            while True:
                chunk = response.read(CHUNK_BYTES)
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise SourceExcluded(too_large)
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    except urllib.error.HTTPError as exc:
        raise SourceExcluded(f"connection failed: HTTP {exc.code}") from exc
    except (OSError, HTTPException, ValueError) as exc:
        raise SourceExcluded(f"connection failed: {type(exc).__name__}") from exc
    if length is not None and len(body) < length:
        raise SourceExcluded("connection failed: incomplete download")
    if not body:
        raise SourceExcluded("empty file")
    return body, content_type  # 큰 파일을 한 번 더 복사하지 않는다


def _extension(url: str, content_type: str) -> str:
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
    if suffix in EXTENSIONS:
        return suffix
    return CONTENT_TYPE_EXTENSIONS.get(content_type, ".bin")


def _file_name(name: str, extension: str, used: set) -> str:
    """source 이름을 파일 이름으로 바꾼다. 폴더를 벗어나지 못하게 하고, 겹치면 번호를 붙인다."""
    stem = re.sub(r"[^\w.-]+", "_", name).strip("._")[:60] or "source"
    if stem.lower().endswith(extension):
        stem = stem[: -len(extension)] or "source"
    candidate, number = f"{stem}{extension}", 1
    while candidate.lower() in used:
        number += 1
        candidate = f"{stem}-{number}{extension}"
    used.add(candidate.lower())
    return candidate


def collect_sources(sources: list, out_dir: Path, *, on_item: Optional[Callable[[int], None]] = None,
                    opener: Optional[Callable] = None, max_bytes: int = MAX_BYTES) -> dict:
    """sources[{name, url, license}]를 받아 out_dir에 저장한다.

    on_item(순번)은 항목을 시작하기 전에 부른다(진행률 · 중단 확인).
    돌려주는 값: {"collected": [manifest 항목], "excluded": [{"index", "name", "reason"}]}
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    opener = opener or open_url
    collected: list = []
    excluded: list = []
    used = {MANIFEST}
    for index, source in enumerate(sources):
        if on_item is not None:
            on_item(index)
        name, url, license_name = source["name"], source["url"], source["license"]
        try:
            if _normalize_license(license_name) not in _ALLOWED:
                raise SourceExcluded("unclear license")
            problem = url_problem(url)
            if problem:
                raise SourceExcluded(problem)
            body, content_type = _download(url, opener, max_bytes)
        except SourceExcluded as exc:
            excluded.append({"index": index + 1, "name": name, "reason": str(exc)})
            continue
        file_name = _file_name(name, _extension(url, content_type), used)
        (out_dir / file_name).write_bytes(body)
        collected.append({
            "name": name, "url": url, "license": license_name, "file": file_name,
            "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body), "content_type": content_type,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        })
    manifest: dict[str, Any] = {"collected": collected, "excluded": excluded}
    (out_dir / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
