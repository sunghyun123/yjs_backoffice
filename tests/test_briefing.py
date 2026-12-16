from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.briefing import (
    MAX_DAILY_CALLS,
    NO_EVENTS_TEXT,
    BriefingRuntime,
    GeneratedBriefing,
    outbound_lines,
    today_events,
)
from app.domain import GoogleCalendarEvent, GoogleWorkspaceSnapshot
from app.main import create_app
from app.state_store import DashboardStateStore
from tests.test_api import make_settings

KST = ZoneInfo("Asia/Seoul")
UTC = timezone.utc
TODAY = date(2026, 12, 8)


def kst(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=KST)


def timed(event_id: str, title: str, starts: datetime, ends: datetime | None) -> GoogleCalendarEvent:
    return GoogleCalendarEvent(id=event_id, title=title, starts_at=starts, ends_at=ends, dday=0)


def all_day(event_id: str, title: str, start: date, end: date) -> GoogleCalendarEvent:
    return GoogleCalendarEvent(
        id=event_id, title=title, start_date=start, end_date=end, all_day=True, dday=0
    )


def snapshot(events: list[GoogleCalendarEvent], fetched_at: datetime) -> GoogleWorkspaceSnapshot:
    return GoogleWorkspaceSnapshot(
        configured=True,
        authorized=True,
        fetched_at=fetched_at,
        week_start=date(2026, 12, 7),
        week_end=date(2026, 12, 13),
        events=events,
    )


class FakeGenerator:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def generate(
        self, day: date, lines: list[str], plan_lines: list[str] | None = None
    ) -> GeneratedBriefing:
        self.calls.append(list(lines))
        if self.fail:
            raise RuntimeError("api down")
        return GeneratedBriefing(text=f"오늘 일정 {len(lines)}건 브리핑", model="fake")


class Harness:
    def __init__(self, events: list[GoogleCalendarEvent], *, fail: bool = False) -> None:
        self.store = DashboardStateStore(Path(":memory:"), KST)
        self.google = snapshot(events, kst(8, 5, 59))
        self.generator = FakeGenerator(fail=fail)
        self.runtime = self.make_runtime()

    def make_runtime(self) -> BriefingRuntime:
        return BriefingRuntime(
            store=self.store,
            google_snapshot=lambda: self.google,
            generator=self.generator,
            timezone=KST,
            start_hour=6,
        )


MORNING = [
    timed("evt-secret-id-1", "한전 협의", kst(8, 10), kst(8, 11)),
    timed("evt-secret-id-2", "현장 점검", kst(8, 14), kst(8, 15)),
]


# ── KST 오늘 경계 ─────────────────────────────────────────────


def test_today_is_decided_by_kst_calendar_even_when_now_is_given_in_utc() -> None:
    # KST 12-08 00:30 = UTC 12-07 15:30. 서버 시계가 UTC여도 '오늘'은 12-08이어야 한다.
    now = datetime(2026, 12, 7, 15, 30, tzinfo=UTC)
    events = [
        timed("a", "어제 밤 회의", kst(7, 23), kst(7, 23, 30)),            # 어제만 → 제외
        timed("b", "자정 걸친 작업", kst(7, 23), kst(8, 1)),                # 오늘과 겹침 → 포함
        timed("c", "한전 협의", kst(8, 10), kst(8, 11)),                    # 포함
        timed("d", "야간 점검", kst(8, 23, 30), kst(9, 0, 30)),             # 포함
        timed("e", "내일 아침", kst(9, 0), kst(9, 1)),                      # 내일 00:00 시작 → 제외
        all_day("f", "어제 종일", date(2026, 12, 7), date(2026, 12, 8)),    # end 미포함 → 제외
        all_day("g", "출장", date(2026, 12, 7), date(2026, 12, 10)),        # 여러 날 → 포함
    ]
    found = today_events(snapshot(events, now), now, KST)

    assert found is not None
    assert [event.id for event in found] == ["g", "b", "c", "d"]
    assert outbound_lines(found, TODAY, KST) == [
        "종일 출장",
        "전날부터~01:00 자정 걸친 작업",
        "10:00~11:00 한전 협의",
        "23:30~다음날 00:30 야간 점검",
    ]


def test_calendar_fetched_yesterday_in_kst_cannot_decide_today() -> None:
    # 마지막 수집이 KST 12-07 23:59 → 지금이 KST 12-08 07:00이면 그 자료로 '오늘 없음'을 말하면 안 된다.
    fetched = datetime(2026, 12, 7, 14, 59, tzinfo=UTC)
    harness = Harness([])
    harness.google = snapshot([], fetched)

    assert today_events(harness.google, kst(8, 7), KST) is None
    harness.runtime.tick(kst(8, 7))
    result = harness.runtime.snapshot(kst(8, 7))

    assert harness.generator.calls == []
    assert result.status == "waiting"
    assert result.text is None


# ── 외부 전송 범위 ────────────────────────────────────────────


def test_only_time_and_title_lines_are_sent_out() -> None:
    harness = Harness(MORNING)
    harness.runtime.tick(kst(8, 6, 1))

    assert harness.generator.calls == [["10:00~11:00 한전 협의", "14:00~15:00 현장 점검"]]
    sent = "\n".join(harness.generator.calls[0])
    assert "evt-secret-id" not in sent


# ── 생성 시점·횟수 ─────────────────────────────────────────────


def test_no_events_never_calls_ai() -> None:
    harness = Harness([])
    harness.runtime.tick(kst(8, 6, 1))
    result = harness.runtime.snapshot(kst(8, 6, 2))

    assert harness.generator.calls == []
    assert result.status == "no_events"
    assert result.text == NO_EVENTS_TEXT


def test_nothing_is_generated_before_start_hour() -> None:
    harness = Harness(MORNING)
    harness.google = snapshot(MORNING, kst(8, 1))
    harness.runtime.tick(kst(8, 5, 59))
    result = harness.runtime.snapshot(kst(8, 5, 59))

    assert harness.generator.calls == []
    assert result.status == "waiting"
    assert result.events  # 기다리는 동안에도 일정 줄은 보여 준다


def test_same_events_reuse_saved_briefing_even_after_restart() -> None:
    harness = Harness(MORNING)
    harness.runtime.tick(kst(8, 6, 1))
    harness.runtime.tick(kst(8, 9))
    harness.runtime = harness.make_runtime()  # 서버 재시작
    harness.runtime.tick(kst(8, 12))

    assert len(harness.generator.calls) == 1
    result = harness.runtime.snapshot(kst(8, 12))
    assert result.status == "ok"
    assert result.outdated is False


def test_daily_cap_is_two_calls_and_later_changes_show_outdated() -> None:
    harness = Harness(MORNING)
    harness.runtime.tick(kst(8, 6, 1))
    harness.google = snapshot([*MORNING, timed("x", "추가 회의", kst(8, 16), kst(8, 17))], kst(8, 9))
    harness.runtime.tick(kst(8, 9, 1))
    harness.google = snapshot(MORNING[:1], kst(8, 13))
    harness.runtime.tick(kst(8, 13, 1))
    harness.runtime.tick(kst(8, 18))

    assert len(harness.generator.calls) == MAX_DAILY_CALLS
    result = harness.runtime.snapshot(kst(8, 18))
    assert result.status == "ok"
    assert result.text == "오늘 일정 3건 브리핑"
    assert result.outdated is True


def test_new_kst_day_starts_a_fresh_count() -> None:
    harness = Harness(MORNING)
    harness.runtime.tick(kst(8, 6, 1))
    tomorrow = [timed("t", "주간 회의", kst(9, 9), kst(9, 10))]
    harness.google = snapshot(tomorrow, kst(9, 6))
    harness.runtime.tick(kst(9, 6, 1))

    assert len(harness.generator.calls) == 2
    assert harness.runtime.snapshot(kst(9, 7)).day == date(2026, 12, 9)


# ── 실패 ──────────────────────────────────────────────────────


def test_failure_shows_events_instead_and_retries_once_after_wait() -> None:
    harness = Harness(MORNING, fail=True)
    harness.runtime.tick(kst(8, 6, 1))
    harness.runtime.tick(kst(8, 6, 10))  # 30분 안: 다시 안 부른다
    result = harness.runtime.snapshot(kst(8, 6, 10))

    assert len(harness.generator.calls) == 1
    assert result.status == "failed"
    assert result.reason == "브리핑을 만들지 못함"
    assert result.events == ["10:00~11:00 한전 협의", "14:00~15:00 현장 점검"]

    harness.runtime.tick(kst(8, 6, 40))
    harness.runtime.tick(kst(8, 8))
    assert len(harness.generator.calls) == MAX_DAILY_CALLS  # 상한에서 멈춘다
    assert harness.runtime.snapshot(kst(8, 8)).status == "failed"


def test_failed_regeneration_keeps_morning_briefing() -> None:
    harness = Harness(MORNING)
    harness.runtime.tick(kst(8, 6, 1))
    harness.generator.fail = True
    harness.google = snapshot(MORNING[:1], kst(8, 9))
    harness.runtime.tick(kst(8, 9, 1))
    result = harness.runtime.snapshot(kst(8, 9, 2))

    assert result.status == "ok"
    assert result.text == "오늘 일정 2건 브리핑"
    assert result.outdated is True


def test_without_api_key_no_generator_and_screen_gets_event_lines() -> None:
    harness = Harness(MORNING)
    runtime = BriefingRuntime(
        store=harness.store, google_snapshot=lambda: harness.google, generator=None, timezone=KST
    )
    runtime.tick(kst(8, 7))
    result = runtime.snapshot(kst(8, 7))

    assert result.status == "disabled"
    assert result.events == ["10:00~11:00 한전 협의", "14:00~15:00 현장 점검"]


@pytest.mark.parametrize("key, ready", [("", False), ("sk-test", True)])
def test_briefing_ai_ready_needs_key(key: str, ready: bool) -> None:
    assert make_settings(anthropic_api_key=key).briefing_ai_ready is ready


def test_briefing_endpoint_reads_saved_result_in_kst() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.get("/api/briefing")

    assert response.status_code == 200
    payload = response.json()
    assert payload["day"] == datetime.now(KST).date().isoformat()
    assert payload["status"] in {"waiting", "no_events", "ok"}
    assert payload["max_calls"] == MAX_DAILY_CALLS
