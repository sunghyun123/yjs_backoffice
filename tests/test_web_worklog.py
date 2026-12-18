"""직원별 한 일(어제 하루) — 작업자 판정·KST 경계·신선도 시험.

TODAY(2026-12-08)는 '센 하루'다. 화면은 그 다음 날(12-09) 아침에 이 하루를 본다.

자료는 실명·실제 맵이 아닌 가상 값이다(이 레포는 공개).
"""
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.web_worklog import WebWorklogSource, summarize

KST = ZoneInfo("Asia/Seoul")
TODAY = date(2026, 12, 8)
FIELDS = ["at", "editor", "fno", "item", "version", "deleted", "title_changed"]
MEMBERS = [
    {"no": 1, "name": "관리자"},
    {"no": 2, "name": "어드민"},
    {"no": 10, "name": "직원A"},
    {"no": 11, "name": "직원B"},
    {"no": 12, "name": "직원C"},
]


def at(hh: int, mm: int, ss: float = 0.0, day: date = TODAY) -> str:
    base = datetime(day.year, day.month, day.day, hh, mm) + timedelta(seconds=ss)
    return base.strftime("%Y-%m-%dT%H:%M:%S.%f")[:23]


def payload(rows: list[list[object]], generated: str = "2026-12-09T00:10:00+09:00", **extra: object) -> dict:
    values = {
        "schema": 1,
        "generated_at": generated,
        # 내보내기는 자정 뒤에 어제 하루를 보낸다 → 센 하루 = 생성 날짜의 전날.
        "day": (date.fromisoformat(generated[:10]) - timedelta(days=1)).isoformat(),
        "row_fields": FIELDS,
        "rows": rows,
        "members": MEMBERS,
        "maps": {"1": "현장 공정표", "2": "협력사 이력"},
    }
    values.update(extra)
    return values


def run(rows: list[list[object]]):
    return summarize(payload(rows), KST, today=TODAY, exclude_member_nos=frozenset({1, 2}))


def person(snapshot, name):
    return next(p for p in snapshot.people if p.name == name)


# ── 누구 몫으로 세나 ─────────────────────────────────────────


def test_lone_new_branch_and_title_change_count_for_editor() -> None:
    snap = run([
        [at(9, 0), 10, 1, "g1", 0, 0, None],   # 혼자 만든 새 가지
        [at(9, 5), 10, 1, "g1", 1, 0, 1],      # 제목 수정
        [at(9, 6), 10, 1, "g1", 2, 0, 0],      # 제목 그대로(위치·서식) → 안 셈
    ])
    a = person(snap, "직원A")
    assert (a.branches, a.new, a.edited) == (2, 1, 1)
    assert a.line == "가지 2건 · 현장 공정표"
    assert snap.unattributed_rows == 1


def test_paste_chain_in_one_instant_is_not_counted_for_anyone() -> None:
    # 붙여넣기: 같은 밀리초에 원작성자(A, 버전 0)와 다른 사람(B, 버전 1)이 함께 쓰인다(3.1 조건 3).
    snap = run([
        [at(8, 7, 7.34), 10, 2, "p1", 0, 0, None],
        [at(8, 7, 7.34), 11, 2, "p1", 1, 0, 0],
    ])
    assert snap.people == []
    assert snap.unattributed_rows == 2


def test_delete_rows_carry_last_editor_so_are_not_counted() -> None:
    snap = run([[at(10, 0), 10, 1, "g9", 3, 1, 0]])
    assert snap.people == []
    assert snap.unattributed_rows == 1


def test_bulk_burst_is_one_estimated_run_and_not_in_branch_count() -> None:
    # 1분 경계에 걸친 한 번의 이동(10:00:40~10:01:20, 40행)은 두 번이 아니라 1회다.
    rows = [[at(10, 0, 40 + i), 10, 1, f"b{i}", 0, 0, None] for i in range(40)]
    rows.append([at(11, 0), 10, 2, "solo", 0, 0, None])
    snap = run(rows)
    a = person(snap, "직원A")
    assert a.branches == 1
    assert (a.bulk_runs, a.bulk_rows) == (1, 40)
    assert a.line == "가지 1건 · 협력사 이력 · 대량 정리 1회"
    bulk = [s for s in a.sessions if s.bulk_rows]
    assert bulk[0].map_name == "현장 공정표"


def test_nineteen_rows_in_a_minute_are_not_bulk() -> None:
    rows = [[at(10, 0, i * 3), 10, 1, f"n{i}", 0, 0, None] for i in range(19)]
    a = person(run(rows), "직원A")
    assert (a.branches, a.bulk_runs) == (19, 0)


def test_bulk_is_judged_per_person() -> None:
    # 같은 분에 두 사람이 각 15행 — 합치면 30행이지만 누구도 대량이 아니다.
    rows = [[at(10, 0, i * 2), 10, 1, f"x{i}", 0, 0, None] for i in range(15)]
    rows += [[at(10, 0, i * 2 + 1), 11, 1, f"y{i}", 0, 0, None] for i in range(15)]
    snap = run(rows)
    assert person(snap, "직원A").branches == 15
    assert person(snap, "직원B").branches == 15


# ── KST 경계 ─────────────────────────────────────────────────


def test_kst_day_boundary_keeps_midnight_and_drops_yesterday() -> None:
    snap = run([
        [at(23, 59, 59.999, day=date(2026, 12, 7)), 10, 1, "y1", 0, 0, None],  # 그 전날 마지막 순간
        [at(0, 0, 0.0), 11, 1, "t1", 0, 0, None],                              # 센 하루 첫 순간
    ])
    assert [p.name for p in snap.people] == ["직원B"]
    assert snap.total_rows == 1


def test_day_end_boundary_keeps_last_moment_and_drops_next_midnight() -> None:
    # 센 하루 23:59:59.999는 그 날 몫, 다음 날 00:00:00은 다음 날 몫(내일 아침 화면에 나온다).
    snap = run([
        [at(23, 59, 59.999), 10, 1, "e1", 0, 0, None],
        [at(0, 0, 0.0, day=date(2026, 12, 9)), 11, 1, "n1", 0, 0, None],
    ])
    assert [p.name for p in snap.people] == ["직원A"]
    assert snap.total_rows == 1


def test_rows_after_generation_time_are_dropped() -> None:
    # 하루가 끝나기 전에 만든 자료(시험 실행)라도 생성 시각 뒤의 행은 믿지 않는다.
    snap = summarize(
        payload([[at(18, 30), 10, 1, "f1", 0, 0, None]], generated="2026-12-08T18:00:00+09:00", day="2026-12-08"),
        KST,
        today=TODAY,
    )
    assert snap.people == []


# ── 기록 없음·제외 회원 ──────────────────────────────────────


def test_members_without_records_are_listed_and_excluded_accounts_hidden() -> None:
    snap = run([[at(9, 0), 10, 1, "g1", 0, 0, None], [at(9, 0), 1, 1, "adm", 0, 0, None]])
    assert [p.name for p in snap.people] == ["직원A"]
    assert snap.no_record == ["직원B", "직원C"]


def test_excluded_member_in_roster_is_hidden_from_people_and_no_record() -> None:
    # 2026-12-18 대표이사 지시: 대표이사 본인은 명단(.15 roster.txt)에 남긴다 — 직원이 대표이사 맵에서 한 일도
    # 세어야 하므로 명단에서 빼면 안 된다. 대신 회원 번호 제외로 사람 줄과 '기록 없음' 양쪽에서 숨긴다.
    rows = [[at(9, 0), 11, 3, "c1", 0, 0, None], [at(9, 5), 10, 3, "a1", 0, 0, None]]
    snap = summarize(
        payload(rows, roster=["대표", "직원A", "직원B", "직원C"], maps={"3": "대표"},
                members=[*MEMBERS, {"no": 9, "name": "대표"}]),
        KST, today=TODAY, exclude_member_nos=frozenset({1, 2, 11}),
    )
    assert [p.name for p in snap.people] == ["직원A"]  # 직원B(제외)는 기록이 있어도 사람 줄 없음
    assert snap.no_record == ["대표", "직원C"]          # 직원B는 '기록 없음'에도 안 나온다
    snap = summarize(
        payload([], roster=["대표", "직원A"], members=[*MEMBERS, {"no": 9, "name": "대표"}]),
        KST, today=TODAY, exclude_member_nos=frozenset({1, 2, 9}),
    )
    assert snap.no_record == ["직원A"]


def test_only_unattributable_rows_leave_person_in_no_record() -> None:
    # 삭제 행의 editor는 마지막 편집자일 뿐이라, 그 사람이 오늘 무엇을 했다는 증거가 아니다 → 사람 줄을 만들지 않는다.
    snap = run([[at(9, 0), 11, 1, "d1", 2, 1, 0]])
    assert snap.people == []
    assert "직원B" in snap.no_record


# ── 파일·신선도 ──────────────────────────────────────────────


def write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "web_worklog.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def source(path: Path | None) -> WebWorklogSource:
    return WebWorklogSource(path, KST, max_age_seconds=1800, exclude_member_nos=frozenset({1, 2}))


def test_missing_file_is_failed_not_zero(tmp_path: Path) -> None:
    snap = source(tmp_path / "none.json").snapshot(datetime(2026, 12, 8, 9, 0, tzinfo=KST))
    assert snap.status == "failed"
    assert snap.people == [] and snap.no_record == []


def test_unconfigured_path_is_not_configured() -> None:
    assert source(None).snapshot().status == "not_configured"


def test_fresh_file_is_ok_then_stale_after_max_age_keeps_last_success(tmp_path: Path) -> None:
    path = write(tmp_path, payload([[at(9, 0), 10, 1, "g1", 0, 0, None]], generated="2026-12-09T09:10:00+09:00"))
    src = source(path)
    ok = src.snapshot(datetime(2026, 12, 9, 9, 15, tzinfo=KST))
    assert ok.status == "ok" and ok.people[0].branches == 1 and ok.day == TODAY
    stale = src.snapshot(datetime(2026, 12, 9, 9, 41, tzinfo=KST))
    assert stale.status == "failed"
    assert stale.people == []
    assert stale.last_success_at == datetime(2026, 12, 9, 9, 10, tzinfo=KST)


def test_previous_days_file_after_midnight_is_waiting_not_yesterdays_numbers(tmp_path: Path) -> None:
    # 12-09 00:03(자정 뒤 첫 집계 전): 남아 있는 파일은 12-08 00:00에 만든 12-07 하루 자료다.
    path = write(tmp_path, payload([[at(23, 0, day=date(2026, 12, 7)), 10, 1, "g", 0, 0, None]],
                                   generated="2026-12-08T23:58:00+09:00"))
    snap = source(path).snapshot(datetime(2026, 12, 9, 0, 3, tzinfo=KST))
    assert snap.status == "waiting"
    assert snap.people == []


def test_todays_partial_file_is_not_shown_as_yesterday(tmp_path: Path) -> None:
    # 옛 내보내기(오늘 지금까지)가 남아 있으면 day가 오늘이라 어제 자리에 보이지 않는다.
    path = write(tmp_path, payload([[at(9, 0, day=date(2026, 12, 9)), 10, 1, "g", 0, 0, None]],
                                   generated="2026-12-09T09:10:00+09:00", day="2026-12-09"))
    snap = source(path).snapshot(datetime(2026, 12, 9, 9, 15, tzinfo=KST))
    assert snap.status == "waiting"
    assert snap.day == date(2026, 12, 9)  # 받은 자료 날짜를 화면에 밝힌다(배포 누락 진단)
    assert snap.people == []


def test_exporter_window_is_yesterday_in_kst_whatever_the_clock_zone() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "web_worklog_export", Path(__file__).resolve().parent.parent / "scripts" / "web_worklog_export.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # KST 12-09 00:30 = UTC 12-08 15:30. UTC 순간으로 들어와도 KST 달력의 어제(12-08)를 센다.
    utc_now = datetime(2026, 12, 8, 15, 30, tzinfo=ZoneInfo("UTC"))
    start, end = module.target_window(utc_now)
    assert (start, end) == (datetime(2026, 12, 8, tzinfo=KST), datetime(2026, 12, 9, tzinfo=KST))
    assert module.target_window(datetime(2026, 12, 9, 23, 59, tzinfo=KST))[0] == datetime(2026, 12, 8, tzinfo=KST)


def test_export_error_is_failed(tmp_path: Path) -> None:
    path = write(tmp_path, {"schema": 1, "generated_at": "2026-12-08T09:00:00+09:00", "day": "2026-12-08",
                            "error": "mariadb 실패"})
    assert source(path).snapshot(datetime(2026, 12, 8, 9, 1, tzinfo=KST)).status == "failed"


def test_wrong_schema_is_failed(tmp_path: Path) -> None:
    path = write(tmp_path, payload([], schema=99))
    assert source(path).snapshot(datetime(2026, 12, 8, 18, 1, tzinfo=KST)).status == "failed"


# ── API ──────────────────────────────────────────────────────


def test_worklog_api_reads_export_file_without_titles(tmp_path: Path) -> None:
    path = write(tmp_path, payload([[at(9, 0), 10, 1, "g1", 0, 0, None]],
                                   generated=datetime.now(KST).replace(microsecond=0).isoformat()))
    # 생성 시각을 '지금'으로 두었으므로 행 날짜는 KST 어제로 맞춘다.
    data = json.loads(path.read_text(encoding="utf-8"))
    yesterday = datetime.now(KST).date() - timedelta(days=1)
    data["rows"] = [[f"{yesterday.isoformat()}T09:00:00.000", 10, 1, "g1", 0, 0, None]]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    settings = Settings(_env_file=None, app_demo_mode=True, sqlite_path=":memory:", worklog_export_path=str(path))
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/worklog")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["people"][0]["name"] == "직원A"
    assert "title" not in json.dumps(body)


# ── 받는 쪽(.76 forced command) ─────────────────────────────


def test_receiver_replaces_file_and_rejects_bad_input(tmp_path: Path) -> None:
    import importlib.util

    import pytest

    spec = importlib.util.spec_from_file_location(
        "receive_worklog_export", Path(__file__).resolve().parent.parent / "scripts" / "receive_worklog_export.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = tmp_path / "w" / "web_worklog.json"
    good = json.dumps(payload([])).encode("utf-8")
    module.receive(good, target)
    assert json.loads(target.read_text(encoding="utf-8"))["schema"] == 1
    for bad in (b"not json", json.dumps({"schema": 99, "generated_at": "x"}).encode(), b"[]"):
        with pytest.raises(Exception):
            module.receive(bad, target)
    # 거부해도 이전 파일은 그대로다.
    assert json.loads(target.read_text(encoding="utf-8"))["schema"] == 1
