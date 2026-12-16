"""대표이사 맵의 '오늘 가지'(일기: `12월 > 3주차 > 16 수`) — AI 브리핑의 두 번째 재료.

출처: 웹버전 서버의 `scripts/web_worklog_export.py`가 같은 집계 파일의 `plan` 칸에 실어 보낸 것.
이 모듈은 읽고 판정만 한다. 지켜야 할 경계(티어 A):
- **오늘 것만:** `plan.day`가 지금 기준 KST 오늘이 아니거나 자료가 낡았으면 항목을 쓰지 않는다.
- **'없음'과 '모름'을 가른다:** 가지가 정말 비었으면 `ok`+빈 목록, 못 읽었으면 `failed`.
- **항목 제목만:** 항목 아래 단계에는 인사 같은 민감한 내용이 있어 내보내기부터 읽지 않는다.
- **외부 전송 범위:** Anthropic으로 나가는 것은 `outbound_plan_lines()`의 줄뿐이고 금액·전화·메일 주소는 가린다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field


MAX_ITEMS = 40


class PlanSnapshot(BaseModel):
    # off = 기능 꺼짐, failed = 켜져 있는데 오늘 것을 못 읽음
    status: Literal["off", "ok", "failed"] = "off"
    items: list[str] = Field(default_factory=list)
    generated_at: datetime | None = None
    # 조회는 됐는데 오늘 날짜 가지가 없음(아직 안 만듦 또는 이름 형식이 바뀜). 가지는 있고 항목만 0건인 것과 다르다.
    branch_missing: bool = False
    omitted: int = 0  # 상한을 넘어 뺀 항목 수(말없이 자르지 않는다)


PlanSource = Callable[[datetime], PlanSnapshot]


def plan_off(_now: datetime) -> PlanSnapshot:
    return PlanSnapshot()


_MASKS = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "(메일주소)"),
    # 금액: 1,234원 / 3억 5천만원 / 330,985,400 원
    (re.compile(r"\d[\d,.]*\s*(?:(?:억|천만|백만|만|천)\s*(?:\d[\d,.]*\s*(?:천만|백만|만|천)?\s*)?원?|원)"), "(금액)"),
    # 전화·계좌처럼 하이픈으로 이어진 긴 숫자. 공사번호(JY26-088)·날짜(2026-12-16)는 남는다.
    (re.compile(r"(?<!\d)(?!20\d\d-\d\d-\d\d(?!\d))\d{2,6}-\d{2,6}-\d{2,8}(?!\d)"), "(번호)"),
    (re.compile(r"(?<!\d)\d{9,}(?!\d)"), "(번호)"),
]


def mask(text: str) -> str:
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text)
    return text


def outbound_plan_lines(items: list[str]) -> list[str]:
    """Anthropic으로 나가는 맵 자료는 이 줄뿐이다. 여기에 칸을 더하면 전송 범위가 넓어진다."""
    return [mask(item) for item in items]


def parse_plan(payload: dict[str, Any], now: datetime, tz: ZoneInfo, max_age: timedelta) -> PlanSnapshot:
    generated_at = datetime.fromisoformat(str(payload["generated_at"])).astimezone(tz)
    failed = PlanSnapshot(status="failed", generated_at=generated_at)
    plan = payload.get("plan")
    if not isinstance(plan, dict) or plan.get("error"):
        return failed
    if date.fromisoformat(str(plan["day"])) != now.astimezone(tz).date() or now - generated_at > max_age:
        return failed
    items = [title for title in (" ".join(str(raw).split())[:120] for raw in plan["items"]) if title]
    return PlanSnapshot(
        status="ok",
        items=items[:MAX_ITEMS],
        generated_at=generated_at,
        branch_missing=int(plan["day_branches"]) == 0,
        omitted=max(0, len(items) - MAX_ITEMS),
    )


class WebPlanSource:
    def __init__(self, path: Path | None, tz: ZoneInfo, *, max_age_seconds: int) -> None:
        self._path = path
        self._tz = tz
        self._max_age = timedelta(seconds=max_age_seconds)
        self._cache: tuple[tuple[int, int], dict[str, Any]] | None = None

    def __call__(self, now: datetime) -> PlanSnapshot:
        if self._path is None:
            return PlanSnapshot(status="failed")
        try:
            stat = self._path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
            if self._cache is None or self._cache[0] != key:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                self._cache = (key, {"generated_at": raw["generated_at"], "plan": raw.get("plan")})
            return parse_plan(self._cache[1], now, self._tz, self._max_age)
        except Exception:  # noqa: BLE001 - 맵을 못 읽어도 브리핑은 캘린더만으로 만든다
            return PlanSnapshot(status="failed")


def demo_plan(now: datetime) -> PlanSnapshot:
    """가상 자료(실제 맵 아님)."""
    return PlanSnapshot(
        status="ok",
        generated_at=now,
        items=[
            "A사 담당자 통화 / 견적 진행사항 확인",
            "B대리 면담 11:00",
            "1공구 설계변경 계약서 검토",
            "협회 송년 행사 18:30",
        ],
    )
