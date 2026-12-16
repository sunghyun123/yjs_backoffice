"""브리핑 두 번째 재료(대표이사 맵의 오늘 가지) 시험. 자료는 모두 가상 값이다(이 레포는 공개)."""
import importlib.util
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.briefing import (
    MAX_DAILY_CALLS_WITH_PLAN,
    NO_EVENTS_TEXT,
    BriefingRuntime,
    GeneratedBriefing,
    plan_text,
)
from app.state_store import DashboardStateStore
from app.today_plan import PlanSnapshot, WebPlanSource, outbound_plan_lines
from tests.test_api import make_settings
from tests.test_briefing import MORNING, kst, snapshot

KST = ZoneInfo("Asia/Seoul")
_spec = importlib.util.spec_from_file_location(
    "web_worklog_export_plan", Path(__file__).parent.parent / "scripts" / "web_worklog_export.py"
)
exporter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(exporter)


# ── 내보내기: 어느 가지가 '오늘'인가 ───────────────────────────


def test_day_branch_needs_day_weekday_and_month() -> None:
    today = date(2026, 12, 16)  # 수요일
    for ok_path in (
        ["16 수", "3주차", "12월"],
        ["16(수)", "12월", "업무"],
        ["16일 (수요일)", "3주차", "2026년 12월"],
    ):
        assert exporter.is_day_branch(ok_path, today), ok_path
    for bad_path in (
        ["16 수", "3주차", "9월"],  # 같은 해 다른 달의 16일 수요일(2026-09-16)
        ["16 화", "3주차", "12월"],  # 작년 12월 16일은 화요일
        ["6 수", "1주차", "12월"],
        ["16 수암천 회의", "3주차", "12월"],
    ):
        assert not exporter.is_day_branch(bad_path, today), bad_path


def test_plain_title_accepts_current_table_form() -> None:
    assert exporter.plain_title('<title>"A &amp; B\\n통화"</title>') == "A & B 통화"
    assert exporter.plain_title("그냥 제목") == "그냥 제목"


def test_exporter_is_off_without_map_file(tmp_path: Path, monkeypatch) -> None:
    def must_not_run(sql, columns):
        raise AssertionError("조회하면 안 됨")

    monkeypatch.setattr(exporter, "PLAN_MAP_PATH", tmp_path / "none.txt")
    monkeypatch.setattr(exporter, "run_sql", must_not_run)
    assert exporter.read_plan(kst(16, 9)) is None


def test_exporter_uses_kst_day_and_reports_query_failure(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "plan_map.txt"
    path.write_text("7\n", encoding="utf-8")
    monkeypatch.setattr(exporter, "PLAN_MAP_PATH", path)
    answers = iter([
        [["{G-1}", '<title>"16 수"</title>', "3주차", "12월"]],
        [['<title>"A사 통화"</title>'], [""]],
    ])
    monkeypatch.setattr(exporter, "run_sql", lambda sql, columns: next(answers))
    # UTC 12-15 16:00 = KST 12-16 01:00
    plan = exporter.read_plan(datetime(2026, 12, 15, 16, tzinfo=timezone.utc))
    assert plan == {"day": "2026-12-16", "day_branches": 1, "items": ["A사 통화"]}

    def broken(sql, columns):
        raise RuntimeError("down")

    monkeypatch.setattr(exporter, "run_sql", broken)
    assert exporter.read_plan(kst(16, 9)) == {"day": "2026-12-16", "error": "down"}


# ── 받는 쪽: 없음과 모름 ──────────────────────────────────────


def write(path: Path, generated: datetime, plan: object) -> None:
    path.write_text(json.dumps({"generated_at": generated.isoformat(), "plan": plan}), encoding="utf-8")


def test_empty_day_is_ok_but_missing_stale_or_yesterday_is_failed(tmp_path: Path) -> None:
    path = tmp_path / "w.json"
    source = WebPlanSource(path, KST, max_age_seconds=1800)
    now = kst(8, 9)
    assert source(now).status == "failed"  # 파일 없음
    write(path, now, {"day": "2026-12-08", "day_branches": 1, "items": []})
    assert source(now).status == "ok" and source(now).branch_missing is False
    assert source(now + timedelta(minutes=31)).status == "failed"
    for plan in (
        {"day": "2026-12-07", "day_branches": 1, "items": ["어제 일"]},
        {"day": "2026-12-08", "error": "x"},
        None,
        {"day": "2026-12-08"},
    ):
        write(path, now, plan)
        result = WebPlanSource(path, KST, max_age_seconds=1800)(now)
        assert result.status == "failed" and result.items == []


def test_missing_day_branch_differs_from_empty_branch(tmp_path: Path) -> None:
    path = tmp_path / "w.json"
    write(path, kst(8, 9), {"day": "2026-12-08", "day_branches": 0, "items": []})
    result = WebPlanSource(path, KST, max_age_seconds=1800)(kst(8, 9))
    assert (result.status, result.branch_missing, result.items) == ("ok", True, [])

    # 화면이 받는 응답까지 그대로 전달된다
    h = Harness([], result)
    h.runtime.tick(kst(8, 9))
    shown = h.runtime.snapshot(kst(8, 9))
    assert shown.status == "no_events" and shown.plan.branch_missing is True
    assert h.generator.calls == []


def test_amounts_and_contacts_are_masked_but_job_numbers_and_dates_stay() -> None:
    lines = outbound_plan_lines([
        "증액 330,985,400원 계약서",
        "3억 5천만원 송금",
        "a.b@c.co.kr 회신",
        "010-1234-5678 통화",
        "JY26-088 시공 2026-12-16 11:00",
        "110-222-333444 계좌",
        "12월 7일 견적 3층 2천세대",
    ])
    joined = "\n".join(lines)
    for secret in ("330,985", "5천만", "a.b@", "1234-5678", "333444"):
        assert secret not in joined
    assert lines[4] == "JY26-088 시공 2026-12-16 11:00"
    assert lines[6].startswith("12월 7일 견적 3층")


# ── 런타임 ────────────────────────────────────────────────────


class Generator:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], list[str] | None]] = []

    def generate(self, day, lines, plan_lines=None) -> GeneratedBriefing:
        self.calls.append((list(lines), plan_lines))
        return GeneratedBriefing(text=f"{len(self.calls)}번째", model="fake")


class Harness:
    def __init__(self, events, plan: PlanSnapshot, *, enabled: bool = True) -> None:
        self.google = snapshot(events, kst(8, 5, 59))
        self.plan = plan
        self.generator = Generator()
        self.runtime = BriefingRuntime(
            store=DashboardStateStore(Path(":memory:"), KST),
            google_snapshot=lambda: self.google,
            generator=self.generator,
            timezone=KST,
            plan_source=lambda now: self.plan,
            plan_enabled=enabled,
        )


def ok(*items: str) -> PlanSnapshot:
    return PlanSnapshot(status="ok", items=list(items))


FAILED = PlanSnapshot(status="failed")


def test_disabled_never_sends_or_shows_map_even_if_data_arrives() -> None:
    h = Harness(MORNING, ok("비공개 항목"), enabled=False)
    h.runtime.tick(kst(8, 6, 1))
    assert h.generator.calls[0][1] is None
    result = h.runtime.snapshot(kst(8, 6, 2))
    assert result.plan.status == "off" and result.plan.items == []
    assert make_settings().briefing_plan_enabled is False


def test_map_items_make_a_briefing_even_without_calendar_events() -> None:
    h = Harness([], ok("A사 통화"))
    h.runtime.tick(kst(8, 6, 1))
    assert h.generator.calls == [([], ["A사 통화"])]
    result = h.runtime.snapshot(kst(8, 6, 2))
    assert result.status == "ok" and result.plan.items == ["A사 통화"]


def test_map_changes_are_batched_to_thirty_minutes_but_calendar_is_immediate() -> None:
    h = Harness(MORNING, ok("가"))
    h.runtime.tick(kst(8, 6, 0))
    h.plan = ok("가", "나")
    h.runtime.tick(kst(8, 6, 10))
    assert len(h.generator.calls) == 1
    assert h.runtime.snapshot(kst(8, 6, 10)).outdated is False
    h.runtime.tick(kst(8, 6, 30))
    assert len(h.generator.calls) == 2
    h.google = snapshot(MORNING[:1], kst(8, 6, 31))
    h.runtime.tick(kst(8, 6, 32))
    assert len(h.generator.calls) == 3


def test_map_outage_keeps_briefing_and_recovery_regenerates() -> None:
    h = Harness([], ok("가"))
    h.runtime.tick(kst(8, 6, 0))
    h.plan = FAILED
    h.runtime.tick(kst(8, 7, 0))
    result = h.runtime.snapshot(kst(8, 7, 0))
    assert (result.status, result.text, result.plan.status) == ("ok", "1번째", "failed")

    late = Harness(MORNING, FAILED)
    late.runtime.tick(kst(8, 6, 0))
    assert late.generator.calls[0][1] is None
    late.plan = ok("가")
    late.runtime.tick(kst(8, 6, 40))
    assert late.generator.calls[1][1] == ["가"]


def test_nothing_anywhere_is_no_events_then_first_item_generates() -> None:
    h = Harness([], ok())
    h.runtime.tick(kst(8, 6, 0))
    assert h.generator.calls == []
    assert h.runtime.snapshot(kst(8, 6, 1)).text == NO_EVENTS_TEXT
    h.plan = ok("새 항목")
    h.runtime.tick(kst(8, 6, 2))
    assert len(h.generator.calls) == 1


def test_daily_cap_with_map_then_outdated() -> None:
    h = Harness(MORNING, ok("0"))
    for i in range(30):
        h.plan = ok(str(i))
        h.runtime.tick(kst(8, 6) + timedelta(minutes=31 * i))
    assert len(h.generator.calls) == MAX_DAILY_CALLS_WITH_PLAN
    assert h.runtime.snapshot(kst(8, 22)).outdated is True


def test_plan_text_skips_empty_row() -> None:
    assert plan_text("11:00 B대리 면담", " ") == "일정: 11:00 B대리 면담"
    assert plan_text("가", "나") == "일정: 가\n챙길 일: 나"
