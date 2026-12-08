r"""직원 출퇴근 현황(요구 6) — 다우오피스 근태 엑셀에서 뽑은 '전날' 출퇴근 시각을 보여 준다.

출처와 흐름 (2026-12-08 결정)
- 우리 계약(서비스형 스탠다드)에는 근태 조회 API가 없고 알림 메일도 안 된다 → 관리자 화면의 엑셀 다운로드가 유일한 출처.
- 사용자가 매일 아침 **어제 날짜** 엑셀을 개발 PC의 `attendance_inbox\` 폴더에 넣는다.
  개발 PC의 `scripts/send_attendance.py`가 엑셀을 읽어 이름·직위·부서·출근·퇴근만 남긴 JSON으로 바꾸고
  (GPS·IP·근로시간은 이 PC를 떠나지 않는다), 제한 키로 .76에 보낸다(`scripts/receive_attendance_export.py`).
- 이 모듈은 .76에 저장된 그 JSON을 읽어 화면용으로 묶기만 한다. 외부에 붙지 않는다.

판정 규칙
- 보여 줄 날 = KST 오늘의 **전날**(대표이사 결정: 당일은 퇴근 전이라 전날이 완결된 하루). 서버 시계의 시간대 설정과 무관하게
  설정 시간대(Asia/Seoul) 달력으로 정한다.
- 파일의 날짜가 기대한 전날보다 오래됐으면 숫자를 숨기지 않고 그 날짜로 보여 주되 `stale`로 알린다(제목에 날짜가 박혀 있으므로
  다른 날을 어제로 오인하지 않는다). 파일이 없으면 0명이 아니라 `waiting`, 못 읽으면 `failed`.
- '기록 없음'은 버튼을 안 눌렀다는 뜻이지 결근이 아니다(직원 일부만 찍고 있음). 그래서 결근·지각 판정은 하지 않는다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

SCHEMA = 1
MAX_PEOPLE = 300
MAX_TEXT = 40
MAX_BYTES = 256 * 1024
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# 직위 순서(높은 직위가 위). 회사에서 쓰는 이름 외에 흔한 직위를 미리 넣어 두어 새 직위가 생겨도 맨 아래로 밀리지 않게 한다.
# 여기 없는 직위는 아는 직위 다음, 직위 빈칸은 그 다음, 맨 아래 고정 1명(ATTENDANCE_PIN_LAST)이 마지막.
TITLE_ORDER = ["회장", "부회장", "사장", "부사장", "전무", "상무", "이사", "부장", "차장", "과장", "대리", "주임", "사원", "기사"]


class AttendancePerson(BaseModel):
    name: str
    title: str = ""
    check_in: str | None = None   # "HH:MM", 없으면 기록 없음
    check_out: str | None = None


class AttendanceGroup(BaseModel):
    key: Literal["office", "field"]
    label: str
    total: int = 0
    checked_in: int = 0
    people: list[AttendancePerson] = Field(default_factory=list)


class AttendanceSnapshot(BaseModel):
    status: Literal["ok", "stale", "waiting", "failed", "not_configured"]
    message: str = ""
    day: date | None = None            # 파일의 근태 날짜(조회기간)
    expected_day: date | None = None   # 지금 기준 보여 줘야 할 날(KST 전날)
    received_at: datetime | None = None
    groups: list[AttendanceGroup] = Field(default_factory=list)
    excluded: int = 0                  # 직위로 뺀 인원(대표이사)


# ── 전송 자료 검사 (보내는 쪽·받는 쪽·읽는 쪽이 같은 함수를 쓴다) ──────────────


def _text(value: Any, field: str, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{field}는 글자여야 합니다")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{field}가 비어 있습니다")
    if len(value) > MAX_TEXT or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{field} 형식이 다릅니다")
    return value


def _time(value: Any, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not TIME_RE.match(value):
        raise ValueError(f"{field}는 HH:MM이어야 합니다")
    return value


def validate_payload(payload: Any) -> dict[str, Any]:
    """형식을 검사하고 **알려진 칸만 남긴** 새 dict를 돌려준다(그 밖의 칸은 저장되지 않는다)."""
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise ValueError("근태 자료 형식 버전이 다릅니다")
    day = date.fromisoformat(str(payload.get("day")))
    people_raw = payload.get("people")
    if not isinstance(people_raw, list) or not 1 <= len(people_raw) <= MAX_PEOPLE:
        raise ValueError("인원 목록이 비었거나 너무 깁니다")
    people = []
    for raw in people_raw:
        if not isinstance(raw, dict):
            raise ValueError("인원 항목 형식이 다릅니다")
        people.append({
            "name": _text(raw.get("name"), "이름", required=True),
            "title": _text(raw.get("title"), "직위"),
            "dept": _text(raw.get("dept"), "부서"),
            "in": _time(raw.get("in"), "출근"),
            "out": _time(raw.get("out"), "퇴근"),
        })
    result: dict[str, Any] = {"schema": SCHEMA, "day": day.isoformat(), "people": people}
    if payload.get("received_at"):
        result["received_at"] = datetime.fromisoformat(str(payload["received_at"])).isoformat()
    return result


def yesterday(now: datetime, tz: ZoneInfo) -> date:
    """KST 달력의 전날. now가 어느 시간대로 들어와도 설정 시간대로 바꿔 읽는다."""
    return now.astimezone(tz).date() - timedelta(days=1)


# ── 화면용 묶기 ───────────────────────────────────────────


@dataclass(frozen=True)
class GroupRules:
    field_depts: frozenset[str] = frozenset()
    exclude_titles: frozenset[str] = frozenset({"대표이사"})
    pin_last: str = ""


def _rank(person: dict[str, Any], rules: GroupRules) -> tuple[int, str]:
    if rules.pin_last and person["name"] == rules.pin_last:
        return (len(TITLE_ORDER) + 2, "")
    # '회계/과장'처럼 업무/직위로 적힌 경우 마지막 칸을 직위로 본다.
    title = person["title"].split("/")[-1].strip()
    if not title:
        return (len(TITLE_ORDER) + 1, person["name"])
    rank = TITLE_ORDER.index(title) if title in TITLE_ORDER else len(TITLE_ORDER)
    return (rank, person["name"])


def build_groups(payload: dict[str, Any], rules: GroupRules) -> tuple[list[AttendanceGroup], int]:
    people = [p for p in payload["people"] if p["title"].strip() not in rules.exclude_titles]
    excluded = len(payload["people"]) - len(people)
    people.sort(key=lambda p: _rank(p, rules))
    groups = []
    for key, label in (("office", "사무실"), ("field", "현장팀")):
        members = [p for p in people if (p["dept"] in rules.field_depts) == (key == "field")]
        groups.append(AttendanceGroup(
            key=key,
            label=label,
            total=len(members),
            checked_in=sum(1 for p in members if p["in"]),
            people=[AttendancePerson(name=p["name"], title=p["title"], check_in=p["in"], check_out=p["out"])
                    for p in members],
        ))
    return groups, excluded


def evaluate(payload: dict[str, Any], now: datetime, tz: ZoneInfo, rules: GroupRules) -> AttendanceSnapshot:
    data = validate_payload(payload)
    day = date.fromisoformat(data["day"])
    expected = yesterday(now, tz)
    received_at = datetime.fromisoformat(data["received_at"]).astimezone(tz) if data.get("received_at") else None
    if day > expected:
        # 오늘(또는 미래) 날짜 자료는 하루가 끝나지 않은 기록이다. 받는 쪽에서 거르지만 시계가 어긋난 경우를 대비한다.
        return AttendanceSnapshot(status="failed", message="근태 자료의 날짜가 어제보다 늦습니다.",
                                  day=day, expected_day=expected, received_at=received_at)
    groups, excluded = build_groups(data, rules)
    stale = day < expected
    return AttendanceSnapshot(
        status="stale" if stale else "ok",
        message="어제 자료가 아직 없습니다." if stale else "",
        day=day,
        expected_day=expected,
        received_at=received_at,
        groups=groups,
        excluded=excluded,
    )


class AttendanceSource:
    """.76에 저장된 근태 JSON을 읽는다. 파일이 바뀌거나 날짜(KST)가 바뀔 때만 다시 계산한다."""

    def __init__(self, path: Path | None, tz: ZoneInfo, rules: GroupRules) -> None:
        self._path = path
        self._tz = tz
        self._rules = rules
        self._cache_key: tuple[int, int, date] | None = None
        self._cache: AttendanceSnapshot | None = None

    def snapshot(self, now: datetime | None = None) -> AttendanceSnapshot:
        current = (now or datetime.now(self._tz)).astimezone(self._tz)
        expected = yesterday(current, self._tz)
        if self._path is None:
            return AttendanceSnapshot(status="not_configured", message="근태 자료 경로가 설정되지 않았습니다.",
                                      expected_day=expected)
        try:
            stat = self._path.stat()
        except FileNotFoundError:
            # 받은 적이 없음 ≠ 0명. 숫자 자리를 비우고 할 일을 안내한다.
            return AttendanceSnapshot(status="waiting", message="받은 근태 자료가 없습니다.", expected_day=expected)
        try:
            if stat.st_size > MAX_BYTES:
                raise ValueError("근태 파일이 너무 큽니다")
            key = (stat.st_mtime_ns, stat.st_size, current.date())
            if key != self._cache_key or self._cache is None:
                payload = json.loads(self._path.read_text(encoding="utf-8"))
                self._cache = evaluate(payload, current, self._tz, self._rules)
                self._cache_key = key
            return self._cache
        except Exception:
            self._cache_key = None
            return AttendanceSnapshot(status="failed", message="근태 파일을 읽지 못했습니다.", expected_day=expected)


def demo_payload(now: datetime, tz: ZoneInfo) -> dict[str, Any]:
    """개발 모드 가상 자료(실명 아님)."""
    rows = [
        ("가상대표", "대표이사", "본사", "08:30", "18:00"),
        ("직원A", "이사", "공무부", "08:12", "19:40"),
        ("직원B", "부장", "공무부", "08:40", None),
        ("직원C", "차장", "공무부", None, None),
        ("직원D", "회계/과장", "경영지원부", "08:47", "18:02"),
        ("직원E", "대리", "공무부", "09:03", "18:11"),
        ("직원F", "", "공무부", "09:00", "15:00"),
        ("직원G", "이사", "공사부", "06:50", "17:10"),
        ("직원H", "부장", "공사부", None, None),
        ("직원I", "기사", "공사부", "06:45", "17:20"),
    ]
    return {
        "schema": SCHEMA,
        "day": yesterday(now, tz).isoformat(),
        "received_at": now.astimezone(tz).replace(hour=7, minute=40, second=0, microsecond=0).isoformat(),
        "people": [{"name": n, "title": t, "dept": d, "in": i, "out": o} for n, t, d, i, o in rows],
    }


class DemoAttendanceSource:
    def __init__(self, tz: ZoneInfo) -> None:
        self._tz = tz
        self._rules = GroupRules(field_depts=frozenset({"공사부"}))

    def snapshot(self, now: datetime | None = None) -> AttendanceSnapshot:
        current = (now or datetime.now(self._tz)).astimezone(self._tz)
        return evaluate(demo_payload(current, self._tz), current, self._tz, self._rules)
