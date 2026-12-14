"""상단 바로가기 — 다른 사내 시스템으로 가는 링크 목록.

목록은 설정 파일(`data/shortcuts.json`) 하나에 고정한다(관리자 화면 없음, 2026-12-14 결정).
요청마다 파일을 다시 읽으므로 서버에서 파일만 고치면 화면 새로고침으로 반영된다.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel

MAX_SHORTCUTS = 12
MAX_TITLE_LENGTH = 20


class Shortcut(BaseModel):
    title: str
    url: str


class ShortcutsSnapshot(BaseModel):
    # ok = 파일을 읽음 / error = 파일이 없거나 JSON이 깨짐.
    # 파일을 못 읽은 것을 '등록된 바로가기 0개'와 같은 모양으로 내보내지 않는다 — 화면이 둘을 다르게 그린다.
    status: str
    items: list[Shortcut] = []
    skipped: int = 0
    error: str | None = None


def _valid_url(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    parts = urlsplit(url)
    # 화면이 href에 그대로 넣으므로 javascript: 같은 주소는 여기서 막는다(화면에서도 한 번 더 확인).
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return url


def load_shortcuts(path: Path) -> ShortcutsSnapshot:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return ShortcutsSnapshot(status="error", error="바로가기 설정 파일이 없습니다.")
    except (OSError, ValueError):
        return ShortcutsSnapshot(status="error", error="바로가기 설정 파일을 읽지 못했습니다.")
    if not isinstance(raw, list):
        return ShortcutsSnapshot(status="error", error="바로가기 설정 파일 형식이 목록이 아닙니다.")

    items: list[Shortcut] = []
    skipped = 0
    for entry in raw:
        title = entry.get("title") if isinstance(entry, dict) else None
        url = _valid_url(entry.get("url")) if isinstance(entry, dict) else None
        if not isinstance(title, str) or not title.strip() or url is None:
            # 잘못된 한 줄 때문에 나머지 링크까지 숨기지 않는다. 대신 건너뛴 수를 화면에 알린다.
            skipped += 1
            continue
        items.append(Shortcut(title=title.strip()[:MAX_TITLE_LENGTH], url=url))
    skipped += max(0, len(items) - MAX_SHORTCUTS)
    return ShortcutsSnapshot(status="ok", items=items[:MAX_SHORTCUTS], skipped=skipped)
