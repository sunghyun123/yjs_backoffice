"""직원별 한 일(요구 5) — 웹버전 서버가 내보낸 **어제(KST) 하루** 가지 변경 메타데이터를 사람별로 센다.

2026-12-09 '오늘 지금까지' → '어제 하루'로 바꿨다(사용자 결정): 늦게 적는 직원이 대표이사 화면에서 늘 '기록 없음'으로
보이지 않게, 출퇴근 카드처럼 끝난 하루를 아침에 한 번 본다.

출처: 웹버전 서버(.15)의 `scripts/web_worklog_export.py`가 만든 JSON.
이 모듈은 파일을 읽어 판정만 한다. DB에 붙지 않는다.
- 스키마 2(2026-12-08): 명단(roster) 맵 행만 오고, 명단 직원의 셀 수 있는 행에 가지 제목이 붙는다.
  제목은 `PersonWork.titles`에만 담고 **API 응답으로는 내보내지 않는다**(`exclude=True`) — 화면은 AI 요약 한 줄과
  건수만 보이고(사용자 결정), 제목은 `app/worklog_summary.py`가 요약 재료로만 쓴다.

## 누구 몫으로 세나 (작업자 판정, 2026-12-08 결정: "모르는 건 안 센다")
12-07 하루 실측(6,209행)에서 확인한 사실 세 가지가 규칙의 근거다.
1. 삭제 행의 editor는 지운 사람이 아니라 **마지막 편집자**다(직전 버전과 1,151/1,151 일치).
2. 복사·이동하면 그 가지의 **버전 이력 전체가 한 순간(같은 밀리초)에 다시 쓰인다**(편집자 여럿이 번갈아 붙은
   버전 0~17이 한꺼번에). 이 중 누가 실제로 붙여넣었는지는 행만 보고 알 수 없다.
3. 같은 사람 1분 수백 행은 대부분 "삭제 N + 새 가지 N" 짝(이동)이고, 새 가지도 원작성자 이름을 달고 온다.

그래서 개인 몫 "가지 N건"에는 아래 두 종류만 센다.
- **새 가지**: 버전 0이고, 같은 순간에 같은 가지의 다른 버전이 없고, 대량 작업에 속하지 않은 행
- **제목 수정**: 버전 1 이상이고 직전 버전과 제목이 다른 행(대량 작업·한순간 사슬 밖)
대량 작업(같은 사람이 60초 안에 20행 이상)은 그 편집자 줄에 "대량 정리 1회(N행, 작업자 추정)"로 따로 붙이고
N에는 섞지 않는다. 삭제 행·한순간 사슬·제목이 그대로인 수정은 세지 않는다.
남는 한계: 한 번도 고친 적 없는 가지 **하나**를 붙여넣으면 혼자 만든 새 가지와 구별되지 않는다(원작성자 몫).
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field


SCHEMAS = {1, 2}
FIELDS_V1 = ["at", "editor", "fno", "item", "version", "deleted", "title_changed"]
FIELDS_V2 = [*FIELDS_V1, "title"]
BULK_ROWS = 20                       # 같은 사람 60초 안에 이만큼 이상이면 대량 작업
BULK_WINDOW = timedelta(seconds=60)
SESSION_GAP = timedelta(minutes=10)  # 상세 서랍: 같은 맵에서 10분 안에 이어진 변경은 한 줄로 묶는다

Kind = Literal["new", "edit"]


class WorkSession(BaseModel):
    """상세 서랍 한 줄: 한 맵에서 이어서 한 변경 묶음. 가지 제목·본문은 담지 않는다(대표이사 결정 전)."""

    start: datetime
    end: datetime
    map_name: str
    new: int = 0
    edited: int = 0
    bulk_rows: int = 0  # 0이 아니면 '대량 정리(작업자 추정)' 줄


class PersonWork(BaseModel):
    member_no: int
    name: str
    branches: int = 0       # 새 가지 + 제목 수정 (개인 몫)
    new: int = 0
    edited: int = 0
    bulk_runs: int = 0      # 대량 정리 횟수(작업자 추정, branches에 안 섞임)
    bulk_rows: int = 0
    maps: list[tuple[str, int]] = Field(default_factory=list)  # 개인 몫 건수 많은 순
    line: str = ""
    last_at: datetime | None = None
    sessions: list[WorkSession] = Field(default_factory=list)
    # 요약 재료(시각순 가지 제목). 응답에는 절대 싣지 않는다.
    titles: list[str] = Field(default_factory=list, exclude=True)
    # AI 한 줄 요약(app/worklog_summary.py가 채운다). none = 제목 없음(대량 정리만 한 날 등)
    summary: str | None = None
    summary_state: Literal["ok", "pending", "failed", "disabled", "none"] = "none"
    summary_at: datetime | None = None
    summary_outdated: bool = False  # 요약 뒤 새 가지가 생겼는데 아직 다시 만들기 전(30분 간격)


class WorklogSnapshot(BaseModel):
    status: Literal["ok", "waiting", "failed", "not_configured"]
    message: str = ""
    day: date | None = None
    generated_at: datetime | None = None        # 이번 자료가 만들어진 시각(웹버전 서버 기준 KST)
    last_success_at: datetime | None = None     # 실패여도 마지막으로 성공한 자료의 시각
    people: list[PersonWork] = Field(default_factory=list)       # 그 날 기록 있는 사람(개인 몫 많은 순)
    no_record: list[str] = Field(default_factory=list)          # 그 날 기록 없음(웹버전 기준)
    unattributed_rows: int = 0  # 판정 불가로 세지 않은 행(삭제·한순간 사슬·대량 밖 제목 그대로 등)
    total_rows: int = 0
    # 명단 밖 맵이라 웹버전 서버에서 세지 않고 개수만 알려 온 것(흔적). 스키마 1이면 0.
    excluded_maps: int = 0
    excluded_rows: int = 0
    roster_unmatched: list[str] = Field(default_factory=list)  # 명단 이름이 회원 목록에 없음(오타·개명)


@dataclass(frozen=True)
class _Row:
    at: datetime
    editor: int | None
    fno: int
    item: str
    version: int
    deleted: bool
    title_changed: bool | None
    title: str = ""


def _parse_rows(payload: dict[str, Any], tz: ZoneInfo) -> list[_Row]:
    fields = payload.get("row_fields")
    if fields not in (FIELDS_V1, FIELDS_V2):
        raise ValueError("내보낸 자료의 칸 구성이 다릅니다")
    rows = []
    for raw in payload.get("rows", []):
        at, editor, fno, item, version, deleted, title_changed = raw[:7]
        title = str(raw[7] or "") if len(raw) > 7 else ""
        rows.append(
            _Row(
                # DB 저장값은 KST 벽시계 시각이다(시간대 표시 없음) → KST를 붙여 순간으로 만든다.
                at=datetime.fromisoformat(str(at)).replace(tzinfo=tz),
                editor=int(editor) if editor is not None else None,
                fno=int(fno),
                item=str(item),
                version=int(version),
                deleted=bool(deleted),
                title_changed=None if title_changed is None else bool(title_changed),
                title=title,
            )
        )
    return rows


def _bulk_flags(rows: list[_Row]) -> list[bool]:
    """같은 사람이 60초 안에 20행 이상 만든 구간에 든 행을 표시한다(정렬 기준: 사람별 시각)."""
    flags = [False] * len(rows)
    by_editor: dict[int | None, list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        by_editor[row.editor].append(idx)
    for indices in by_editor.values():
        indices.sort(key=lambda i: rows[i].at)
        j = 0
        for i in range(len(indices)):
            # 창 [indices[i], indices[j]) 의 시각 폭이 60초 미만이 되도록 j를 늘린다.
            if j < i:
                j = i
            while j < len(indices) and rows[indices[j]].at - rows[indices[i]].at < BULK_WINDOW:
                j += 1
            if j - i >= BULK_ROWS:
                for k in range(i, j):
                    flags[indices[k]] = True
    return flags


def classify(rows: list[_Row]) -> tuple[list[tuple[_Row, Kind]], list[list[_Row]], int]:
    """(개인 몫 행과 종류, 사람별 대량 구간 목록, 판정 불가 행 수)를 돌려준다."""
    bulk = _bulk_flags(rows)
    # 같은 가지가 같은 순간에 여러 버전으로 쓰였으면 복사·이동으로 다시 쓰인 이력 사슬이다.
    instant_count = Counter((r.fno, r.item, r.at) for r in rows)
    counted: list[tuple[_Row, Kind]] = []
    bulk_rows: list[_Row] = []
    unattributed = 0
    for row, is_bulk in zip(rows, bulk):
        if row.editor is None:
            unattributed += 1
        elif is_bulk:
            bulk_rows.append(row)
        elif row.deleted or instant_count[(row.fno, row.item, row.at)] > 1:
            unattributed += 1
        elif row.version == 0:
            counted.append((row, "new"))
        elif row.title_changed:
            counted.append((row, "edit"))
        else:
            unattributed += 1
    # 대량 행을 사람별로, 60초 넘게 끊기면 다른 회차로 나눈다(1분 경계에 걸친 한 번의 이동을 두 번으로 세지 않게).
    runs: list[list[_Row]] = []
    by_editor: dict[int | None, list[_Row]] = defaultdict(list)
    for row in bulk_rows:
        by_editor[row.editor].append(row)
    for editor_rows in by_editor.values():
        editor_rows.sort(key=lambda r: r.at)
        current = [editor_rows[0]]
        for row in editor_rows[1:]:
            if row.at - current[-1].at > BULK_WINDOW:
                runs.append(current)
                current = []
            current.append(row)
        runs.append(current)
    return counted, runs, unattributed


def _map_name(maps: dict[str, str], fno: int) -> str:
    name = str(maps.get(str(fno), "")).strip()
    return name or f"맵 #{fno}"


def _line(person: PersonWork) -> str:
    parts = [f"가지 {person.branches}건"]
    if person.maps:
        top = person.maps[0][0]
        parts.append(top if len(person.maps) == 1 else f"{top} 외 {len(person.maps) - 1}곳")
    if person.bulk_runs:
        parts.append(f"대량 정리 {person.bulk_runs}회")
    return " · ".join(parts)


def summarize(
    payload: dict[str, Any],
    tz: ZoneInfo,
    *,
    today: date,
    exclude_member_nos: frozenset[int] = frozenset(),
) -> WorklogSnapshot:
    """내보낸 자료 하나를 화면용 요약으로 만든다. 날짜·신선도 판단은 load_snapshot이 한다."""
    generated_at = datetime.fromisoformat(str(payload["generated_at"]))
    day_start = datetime.combine(today, datetime.min.time(), tzinfo=tz)
    # 받은 자료를 믿되 경계는 다시 자른다: 그 날 KST 00:00 이상, 다음 날 00:00 미만, 자료 생성 시각 이하.
    day_end = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    rows = [
        r for r in _parse_rows(payload, tz)
        if day_start <= r.at < day_end and r.at <= generated_at + timedelta(seconds=1)
    ]
    counted, runs, unattributed = classify(rows)
    maps = payload.get("maps") or {}
    names = {int(m["no"]): str(m["name"]) for m in payload.get("members", [])}

    people: dict[int, PersonWork] = {}

    def person(no: int) -> PersonWork:
        if no not in people:
            people[no] = PersonWork(member_no=no, name=names.get(no, f"회원 #{no}"))
        return people[no]

    events: dict[int, list[tuple[datetime, int, str]]] = defaultdict(list)  # (시각, 맵, 종류)
    map_counts: dict[int, Counter[str]] = defaultdict(Counter)
    title_events: dict[int, list[tuple[datetime, str]]] = defaultdict(list)
    for row, kind in counted:
        assert row.editor is not None
        p = person(row.editor)
        p.branches += 1
        if kind == "new":
            p.new += 1
        else:
            p.edited += 1
        map_counts[row.editor][_map_name(maps, row.fno)] += 1
        events[row.editor].append((row.at, row.fno, kind))
        if row.title:
            title_events[row.editor].append((row.at, row.title))
        p.last_at = max(p.last_at, row.at) if p.last_at else row.at
    for run in runs:
        editor = run[0].editor
        assert editor is not None
        p = person(editor)
        p.bulk_runs += 1
        p.bulk_rows += len(run)
        top_fno = Counter(r.fno for r in run).most_common(1)[0][0]
        p.sessions.append(
            WorkSession(start=run[0].at, end=run[-1].at, map_name=_map_name(maps, top_fno), bulk_rows=len(run))
        )
        p.last_at = max(p.last_at, run[-1].at) if p.last_at else run[-1].at

    for no, p in people.items():
        p.maps = sorted(map_counts[no].items(), key=lambda kv: (-kv[1], kv[0]))
        # 같은 맵에서 10분 안에 이어진 변경을 한 줄로 묶는다.
        for fno, group in _group_by_map(events[no]).items():
            for chunk in group:
                p.sessions.append(
                    WorkSession(
                        start=chunk[0][0],
                        end=chunk[-1][0],
                        map_name=_map_name(maps, fno),
                        new=sum(1 for e in chunk if e[2] == "new"),
                        edited=sum(1 for e in chunk if e[2] == "edit"),
                    )
                )
        p.sessions.sort(key=lambda s: s.start)
        p.line = _line(p)
        p.titles = [title for _, title in sorted(title_events[no])]

    # 명단(스키마 2)이 있으면 사람 목록은 명단 안에서만: 명단 맵에 손댄 명단 밖 편집자(회원 #N)는 보이지 않는다.
    roster = [str(name) for name in payload.get("roster") or []]
    if roster:
        roster_nos = {no for no, name in names.items() if name in roster}
        visible = [p for no, p in people.items() if no in roster_nos and no not in exclude_member_nos]
        recorded = {p.name for p in visible}
        unmatched = [str(name) for name in payload.get("roster_unmatched") or []]
        # 제외 회원은 명단에 있어도 '기록 없음'에서도 뺀다(대표이사: 직원이 그 맵에서 한 일은 세야 해서 명단엔 남김).
        hidden = {names[no] for no in exclude_member_nos if no in names}
        no_record = sorted(
            name for name in roster if name not in recorded and name not in unmatched and name not in hidden
        )
    else:
        unmatched = []
        visible = [p for no, p in people.items() if no not in exclude_member_nos]
        no_record = sorted(
            name for no, name in names.items() if no not in people and no not in exclude_member_nos
        )
    visible.sort(key=lambda p: (-p.branches, -p.bulk_runs, p.name))
    excluded = payload.get("excluded") or {}
    return WorklogSnapshot(
        status="ok",
        day=today,
        generated_at=generated_at,
        last_success_at=generated_at,
        people=visible,
        no_record=no_record,
        unattributed_rows=unattributed,
        total_rows=len(rows),
        excluded_maps=int(excluded.get("maps") or 0),
        excluded_rows=int(excluded.get("rows") or 0),
        roster_unmatched=unmatched,
    )


def _group_by_map(events: list[tuple[datetime, int, str]]) -> dict[int, list[list[tuple[datetime, int, str]]]]:
    by_map: dict[int, list[tuple[datetime, int, str]]] = defaultdict(list)
    for event in sorted(events):
        by_map[event[1]].append(event)
    grouped: dict[int, list[list[tuple[datetime, int, str]]]] = {}
    for fno, items in by_map.items():
        chunks = [[items[0]]]
        for event in items[1:]:
            if event[0] - chunks[-1][-1][0] > SESSION_GAP:
                chunks.append([])
            chunks[-1].append(event)
        grouped[fno] = chunks
    return grouped


class WebWorklogSource:
    """내보낸 JSON 파일을 읽어 요약한다. 파일이 바뀔 때만 다시 계산하고, 실패해도 마지막 성공 시각을 기억한다."""

    def __init__(
        self,
        path: Path | None,
        tz: ZoneInfo,
        *,
        max_age_seconds: int,
        exclude_member_nos: frozenset[int],
        max_bytes: int = 20 * 1024 * 1024,
    ) -> None:
        self._path = path
        self._tz = tz
        self._max_age = timedelta(seconds=max_age_seconds)
        self._exclude = exclude_member_nos
        self._max_bytes = max_bytes
        self._cache_key: tuple[int, int, date] | None = None
        self._cache: WorklogSnapshot | None = None
        self._last_success_at: datetime | None = None

    def snapshot(self, now: datetime | None = None) -> WorklogSnapshot:
        current = (now or datetime.now(self._tz)).astimezone(self._tz)
        if self._path is None:
            return WorklogSnapshot(status="not_configured", message="웹버전 집계 경로가 설정되지 않았습니다.")
        try:
            stat = self._path.stat()
            if stat.st_size > self._max_bytes:
                raise ValueError("집계 파일이 너무 큽니다")
            key = (stat.st_mtime_ns, stat.st_size, current.date())
            if key != self._cache_key or self._cache is None:
                payload = json.loads(self._path.read_text(encoding="utf-8"))
                self._cache = self._evaluate(payload, current)
                self._cache_key = key
            result = self._cache
        except Exception:
            result = WorklogSnapshot(status="failed", message="집계 파일을 읽지 못했습니다.")
        return self._freshness(result, current)

    def _evaluate(self, payload: dict[str, Any], now: datetime) -> WorklogSnapshot:
        if payload.get("schema") not in SCHEMAS:
            raise ValueError("집계 형식 버전이 다릅니다")
        generated_at = datetime.fromisoformat(str(payload["generated_at"])).astimezone(self._tz)
        if payload.get("error"):
            return WorklogSnapshot(status="failed", message="웹버전 서버에서 조회에 실패했습니다.", generated_at=generated_at)
        day = date.fromisoformat(str(payload["day"]))
        # 자료의 하루가 지금 기준 KST 어제가 아니면(자정 직후 다음 집계 전이면 그저께 자료가 남아 있다)
        # 그 숫자를 어제처럼 보이지 않는다.
        if day != now.date() - timedelta(days=1):
            return WorklogSnapshot(
                status="waiting", message="어제(KST) 하루 집계를 기다리는 중입니다.", generated_at=generated_at,
                # 받은 자료의 날짜를 실어 보낸다: 아침까지 대기가 이어질 때 그 날짜가 오늘이면 .15 내보내기가
                # 옛 방식(오늘 지금까지)이라는 뜻이다. status가 ok가 아니라 사람 목록·AI 요약에는 쓰이지 않는다.
                day=day,
            )
        snapshot = summarize(payload, self._tz, today=day, exclude_member_nos=self._exclude)
        self._last_success_at = generated_at
        return snapshot

    def _freshness(self, result: WorklogSnapshot, now: datetime) -> WorklogSnapshot:
        if result.status == "ok" and result.generated_at and now - result.generated_at > self._max_age:
            result = result.model_copy(
                update={"status": "failed", "message": "웹버전 집계가 오래되었습니다.", "people": [], "no_record": []}
            )
        if result.status == "waiting" and result.generated_at and now - result.generated_at > self._max_age:
            result = result.model_copy(update={"status": "failed", "message": "웹버전 집계가 오래되었습니다."})
        return result.model_copy(update={"last_success_at": self._last_success_at})


def demo_payload(now: datetime) -> dict[str, Any]:
    """개발 모드 가상 자료(실명 아님). 운영과 같이 어제 하루 자료다."""
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    rows: list[list[Any]] = []

    def at(minutes: float) -> str:
        return (day_start + timedelta(hours=8, minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:23]

    titles_a = ["1공구 관로 굴착 일정", "자재 반입 확인", "안전 점검 체크리스트", "협력사 투입 인원"]
    for i in range(12):
        rows.append([at(10 + i * 3), 101, 1, f"a{i}", 0, 0, None, f"{titles_a[i % 4]} {i // 4 + 1}"])
    for i in range(4):
        rows.append([at(50 + i), 101, 2, f"b{i}", 1, 0, 1, f"협력사 견적 비교 {i + 1}차"])
    titles_b = ["준공 서류 목록", "하자 보수 요청", "준공 검사 일정", "사진 대지 정리", "정산 내역", "검사 지적사항"]
    for i in range(6):
        rows.append([at(70 + i * 5), 102, 3, f"c{i}", 0, 0, None, titles_b[i]])
    for i in range(30):  # 대량 정리(셈 밖이라 제목 없이도 같은 결과)
        rows.append([at(120 + i / 60), 103, 3, f"d{i}", 0, 0, None, ""])
    return {
        "schema": 2,
        "generated_at": now.isoformat(timespec="seconds"),
        "day": day_start.date().isoformat(),
        "row_fields": FIELDS_V2,
        "rows": [r for r in rows if r[0] <= now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:23]],
        "members": [{"no": n, "name": f"직원{c}"} for n, c in ((101, "A"), (102, "B"), (103, "C"), (104, "D"))],
        "roster": ["직원A", "직원B", "직원C", "직원D", "직원E"],
        "roster_unmatched": ["직원E"],
        "maps": {"1": "현장 공정표", "2": "협력사 이력", "3": "준공 프로젝트"},
        "excluded": {"maps": 2, "rows": 151},
    }


class DemoWorklogSource:
    def __init__(self, tz: ZoneInfo, exclude_member_nos: frozenset[int]) -> None:
        self._tz = tz
        self._exclude = exclude_member_nos

    def snapshot(self, now: datetime | None = None) -> WorklogSnapshot:
        current = (now or datetime.now(self._tz)).astimezone(self._tz)
        return summarize(
            demo_payload(current), self._tz, today=current.date() - timedelta(days=1), exclude_member_nos=self._exclude
        )
