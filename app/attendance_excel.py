"""다우오피스 '전사 근태 현황' 엑셀 → 전송용 근태 자료(dict).

개발 PC(보내는 쪽)에서만 쓴다. 대시보드 서버(.76)는 이 모듈을 부르지 않으므로 openpyxl이 필요 없다.

남기는 칸은 이름·직위·부서명·출근시간·퇴근시간 다섯 개뿐이다. 엑셀에 든 IP/GPS 좌표·근무지·근로시간 열은
읽지 않는다 — 좌표는 출퇴근 시각보다 훨씬 민감하고, 근로시간은 급여 근거라 이 화면에 필요가 없다.

엑셀 모양(2026-12-08 실물 확인, 값은 보지 않음): 시트 1개, '조회기간' 줄에 `YYYY-MM-DD(요)`,
'사번'·'이름'이 있는 줄이 머리글, 그 아래가 사람 한 줄씩. 열 위치 대신 **머리글 이름**으로 찾아,
다우가 열 순서를 바꿔도 조용히 다른 열을 읽지 않게 한다(못 찾으면 실패).
"""
from __future__ import annotations

import re
import warnings
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from app.attendance import SCHEMA, validate_payload

DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
CLOCK_RE = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?::\d{2})?(?!\d)")
HEADERS = {"name": "이름", "title": "직위", "dept": "부서명", "in": "출근시간", "out": "퇴근시간"}


def _cell_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _clock(value: Any) -> str | None:
    """엑셀 칸 값(문자열 '08:12:33', time, datetime)을 'HH:MM'으로. 빈칸이면 None."""
    if value is None or value == "":
        return None
    if isinstance(value, (datetime, time)):
        return f"{value.hour:02d}:{value.minute:02d}"
    match = CLOCK_RE.search(str(value))
    if not match or int(match.group(1)) > 23:
        raise ValueError("출퇴근 시각 형식을 알 수 없습니다")
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _query_day(rows: list[tuple[Any, ...]]) -> date:
    for row in rows:
        texts = [_cell_text(v) for v in row]
        if "조회기간" in texts:
            found = {m.group(0) for t in texts for m in DATE_RE.finditer(t)}
            if len(found) != 1:
                # 기간을 여러 날로 받은 파일: 한 사람이 여러 줄이 되어 '하루 출퇴근'이 아니다.
                raise ValueError("조회기간이 하루가 아닙니다(하루만 골라 다시 받아 주세요)")
            return date.fromisoformat(found.pop())
    raise ValueError("'조회기간' 줄을 찾지 못했습니다")


def _header(rows: list[tuple[Any, ...]]) -> tuple[int, dict[str, int]]:
    for index, row in enumerate(rows):
        texts = [_cell_text(v) for v in row]
        if "사번" in texts and "이름" in texts:
            columns = {}
            for key, label in HEADERS.items():
                if label not in texts:
                    raise ValueError(f"'{label}' 열을 찾지 못했습니다")
                columns[key] = texts.index(label)  # 같은 이름이 둘이면(근무지 등) 첫 번째가 출근 쪽
            return index, columns
    raise ValueError("머리글 줄(사번·이름)을 찾지 못했습니다")


def parse_attendance_xlsx(path: Path) -> dict[str, Any]:
    from openpyxl import load_workbook  # 보내는 쪽에서만 필요

    with warnings.catch_warnings():
        # 다우 엑셀에는 기본 스타일이 없어 openpyxl이 매번 경고를 낸다(내용과 무관).
        warnings.simplefilter("ignore", UserWarning)
        workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if len(workbook.worksheets) != 1:
            raise ValueError("시트가 하나가 아닙니다")
        rows = list(workbook.worksheets[0].iter_rows(values_only=True))
    finally:
        workbook.close()
    day = _query_day(rows)
    header_index, cols = _header(rows)
    people = []
    for row in rows[header_index + 1:]:
        cells = list(row) + [None] * (max(cols.values()) + 1 - len(row))
        name = _cell_text(cells[cols["name"]])
        if not name:
            continue
        people.append({
            "name": name,
            "title": _cell_text(cells[cols["title"]]),
            "dept": _cell_text(cells[cols["dept"]]),
            "in": _clock(cells[cols["in"]]),
            "out": _clock(cells[cols["out"]]),
        })
    names = [p["name"] for p in people]
    if len(names) != len(set(names)):
        # 이름이 겹치면 '맨 아래 고정' 같은 이름 규칙이 두 사람에게 걸린다. 조용히 넘기지 않는다.
        raise ValueError("이름이 같은 사람이 두 명 이상입니다")
    return validate_payload({"schema": SCHEMA, "day": day.isoformat(), "people": people})
