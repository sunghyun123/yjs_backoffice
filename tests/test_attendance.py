"""직원 출퇴근(요구 6) — 엑셀 읽기·전날(KST) 판정·정렬·받는 쪽·보내는 쪽 시험.

자료는 전부 가상 값이다(이 레포는 공개). 엑셀은 다우오피스 '전사 근태 현황'의 모양만 흉내 낸다.
"""
import json
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.attendance import AttendanceSource, GroupRules, evaluate, validate_payload
from app.attendance_excel import parse_attendance_xlsx
from app.config import Settings
from app.main import create_app
from scripts import receive_attendance_export as receiver
from scripts import send_attendance as sender

KST = ZoneInfo("Asia/Seoul")
GPS = "37.123456, 127.123456"
HEADER = ["사번", "이름", "직위", "부서명", "근무그룹명", "출근시간", "근무지", "IP/GPS주소",
          "퇴근시간", "근무지", "IP/GPS주소", "총 근로시간"]


def make_xlsx(path: Path, rows: list[list[object]], period: str = "2026-12-07(월)") -> Path:
    wb = Workbook()
    ws = wb.active
    ws["B2"] = "(주)가상회사 전사 근태 현황"
    ws["B5"], ws["C5"] = "조회기간", period
    for col, label in enumerate(HEADER, start=2):
        ws.cell(row=8, column=col, value=label)
    for r, values in enumerate(rows, start=9):
        for col, value in enumerate(values, start=2):
            ws.cell(row=r, column=col, value=value)
    wb.save(path)
    return path


def person_row(name, title, dept, check_in, check_out):
    return ["A001", name, title, dept, "사무직", check_in, "", GPS if check_in else "", check_out, "", "", "08:00:00"]


# ── 엑셀 읽기 ───────────────────────────────────────────────


def test_parse_keeps_only_five_fields_and_never_coordinates(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "a.xlsx", [
        person_row("직원A", "부장", "공무부", "08:12:33", "18:40:05"),
        person_row("직원B", "", "공사부", "", ""),
    ])
    payload = parse_attendance_xlsx(path)
    assert payload["day"] == "2026-12-07"
    assert payload["people"][0] == {"name": "직원A", "title": "부장", "dept": "공무부", "in": "08:12", "out": "18:40"}
    assert payload["people"][1]["in"] is None and payload["people"][1]["out"] is None
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "37.123456" not in dumped and "A001" not in dumped and "08:00:00" not in dumped


def test_parse_rejects_multi_day_period(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "a.xlsx", [person_row("직원A", "부장", "공무부", "08:00:00", "")],
                     period="2026-12-01(화) ~ 2026-12-07(월)")
    with pytest.raises(ValueError, match="하루"):
        parse_attendance_xlsx(path)


def test_parse_rejects_missing_column_instead_of_reading_another(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "a.xlsx", [person_row("직원A", "부장", "공무부", "08:00:00", "")])
    from openpyxl import load_workbook
    wb = load_workbook(path)
    wb.active.cell(row=8, column=7, value="출근")  # '출근시간' 머리글 이름이 바뀐 경우
    wb.save(path)
    with pytest.raises(ValueError, match="출근시간"):
        parse_attendance_xlsx(path)


def test_parse_rejects_duplicate_names(tmp_path: Path) -> None:
    path = make_xlsx(tmp_path / "a.xlsx", [
        person_row("직원A", "부장", "공무부", "08:00:00", ""),
        person_row("직원A", "대리", "공사부", "08:00:00", ""),
    ])
    with pytest.raises(ValueError, match="이름이 같은"):
        parse_attendance_xlsx(path)


def test_validate_drops_unknown_fields() -> None:
    data = validate_payload({"schema": 1, "day": "2026-12-07", "gps": GPS,
                             "people": [{"name": "직원A", "in": "08:00", "gps": GPS}]})
    assert "gps" not in json.dumps(data)


# ── 전날(KST) 판정과 묶기 ─────────────────────────────────────

PEOPLE = [
    {"name": "가상대표", "title": "대표이사", "dept": "본사", "in": "08:00", "out": "18:00"},
    {"name": "직원바", "title": "대리", "dept": "공무부", "in": "09:00", "out": None},
    {"name": "직원가", "title": "회계/과장", "dept": "경영지원부", "in": None, "out": None},
    {"name": "직원나", "title": "이사", "dept": "공무부", "in": "08:10", "out": "19:00"},
    {"name": "직원본인", "title": "기사", "dept": "기획실", "in": "08:30", "out": "18:30"},
    {"name": "직원알바", "title": "", "dept": "공무부", "in": "09:00", "out": "15:00"},
    {"name": "직원다", "title": "기사", "dept": "공무부", "in": "08:20", "out": "18:00"},
    {"name": "직원현장", "title": "차장", "dept": "공사부", "in": "06:50", "out": "17:00"},
]
RULES = GroupRules(field_depts=frozenset({"공사부"}), pin_last="직원본인")


def payload(day: str = "2026-12-07") -> dict:
    return {"schema": 1, "day": day, "people": PEOPLE}


def test_expected_day_is_yesterday_in_kst_even_when_server_clock_is_utc() -> None:
    # KST 12-08 00:30 = UTC 12-07 15:30. UTC 달력으로 읽으면 '어제'가 12-06이 되어 12-07 자료를 낡았다고 오판한다.
    now_utc = datetime(2026, 12, 7, 15, 30, tzinfo=timezone.utc)
    snap = evaluate(payload("2026-12-07"), now_utc, KST, RULES)
    assert snap.expected_day == date(2026, 12, 7)
    assert snap.status == "ok"


def test_older_file_is_shown_with_its_date_but_marked_stale() -> None:
    snap = evaluate(payload("2026-12-04"), datetime(2026, 12, 8, 9, 0, tzinfo=KST), KST, RULES)
    assert snap.status == "stale"
    assert snap.day == date(2026, 12, 4) and snap.expected_day == date(2026, 12, 7)
    assert snap.groups[0].total > 0


def test_today_file_is_not_shown_as_yesterday() -> None:
    snap = evaluate(payload("2026-12-08"), datetime(2026, 12, 8, 9, 0, tzinfo=KST), KST, RULES)
    assert snap.status == "failed" and snap.groups == []


def test_order_title_then_blank_then_pinned_and_ceo_excluded() -> None:
    snap = evaluate(payload(), datetime(2026, 12, 8, 9, 0, tzinfo=KST), KST, RULES)
    office, field = snap.groups
    assert [p.name for p in office.people] == ["직원나", "직원가", "직원바", "직원다", "직원알바", "직원본인"]
    assert [p.name for p in field.people] == ["직원현장"]
    assert snap.excluded == 1
    assert (office.total, office.checked_in) == (6, 5)


def test_source_waiting_when_never_received_and_failed_when_broken(tmp_path: Path) -> None:
    path = tmp_path / "attendance.json"
    source = AttendanceSource(path, KST, RULES)
    assert source.snapshot().status == "waiting"
    path.write_text("{깨짐", encoding="utf-8")
    assert source.snapshot().status == "failed"


# ── 받는 쪽(.76) ────────────────────────────────────────────


def raw(day: str, **extra) -> bytes:
    return json.dumps({"schema": 1, "day": day, "people": PEOPLE[:2], **extra}, ensure_ascii=False).encode()


def test_receiver_rejects_today_and_older_than_stored(tmp_path: Path) -> None:
    target = tmp_path / "attendance.json"
    now = datetime(2026, 12, 8, 7, 40, tzinfo=KST)
    with pytest.raises(ValueError, match="오늘"):
        receiver.receive(raw("2026-12-08"), target, now)
    receiver.receive(raw("2026-12-07", gps=GPS), target, now)
    stored = json.loads(target.read_text(encoding="utf-8"))
    assert stored["received_at"].startswith("2026-12-08T07:40") and "gps" not in stored
    receiver.receive(raw("2026-12-07"), target, now)  # 같은 날은 고쳐 받기
    with pytest.raises(ValueError, match="이전 날짜"):
        receiver.receive(raw("2026-12-04"), target, now)


# ── 보내는 쪽(개발 PC) ───────────────────────────────────────


def settle(path: Path) -> None:
    import os
    os.utime(path, (0, 0))  # '막 복사 중' 대기 시간을 건너뛴다


def test_sender_sends_newest_and_deletes_originals(tmp_path: Path) -> None:
    old = make_xlsx(tmp_path / "old.xlsx", [person_row("직원A", "부장", "공무부", "08:00:00", "")], "2026-12-04(목)")
    new = make_xlsx(tmp_path / "new.xlsx", [person_row("직원A", "부장", "공무부", "08:00:00", "")], "2026-12-07(월)")
    settle(old), settle(new)
    sent = []
    line = sender.run(tmp_path, "u@h", Path("k"), datetime(2026, 12, 8, 7, 40, tzinfo=KST),
                      sender=lambda p, t, k: sent.append(p["day"]) or "ok 2026-12-07 1")
    assert sent == ["2026-12-07"]
    assert not old.exists() and not new.exists()
    assert "전송 완료 2026-12-07" in line and "직원A" not in (tmp_path / "결과.txt").read_text(encoding="utf-8-sig")


def test_sender_holds_today_file_and_keeps_file_on_failure(tmp_path: Path) -> None:
    today = make_xlsx(tmp_path / "t.xlsx", [person_row("직원A", "부장", "공무부", "08:00:00", "")], "2026-12-08(화)")
    settle(today)
    line = sender.run(tmp_path, "u@h", Path("k"), datetime(2026, 12, 8, 7, 40, tzinfo=KST),
                      sender=lambda *a: pytest.fail("보내면 안 된다"))
    assert (tmp_path / "보류_t.xlsx").exists() and "보내지 않음" in line

    good = make_xlsx(tmp_path / "g.xlsx", [person_row("직원A", "부장", "공무부", "08:00:00", "")])
    settle(good)

    def boom(*_):
        raise RuntimeError("연결 거부")
    line = sender.run(tmp_path, "u@h", Path("k"), datetime(2026, 12, 8, 7, 40, tzinfo=KST), sender=boom)
    assert good.exists() and "전송 실패" in line


# ── API ────────────────────────────────────────────────────


def test_api_demo_and_waiting(tmp_path: Path) -> None:
    base = {"app_trust_tailscale_headers": False, "sqlite_path": ":memory:"}
    with TestClient(create_app(Settings(_env_file=None, app_demo_mode=True, **base))) as client:
        demo = client.get("/api/attendance").json()
    assert demo["status"] == "ok" and [g["key"] for g in demo["groups"]] == ["office", "field"]
    settings = Settings(_env_file=None, app_demo_mode=True,
                        attendance_export_path=str(tmp_path / "none.json"), **base)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/attendance").json()["status"] == "waiting"
