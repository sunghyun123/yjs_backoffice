"""직원별 한 일(어제 하루) — 명단 거르기(스키마 2)·AI 한 줄 요약 시험.

자료는 실명·실제 맵이 아닌 가상 값이다(이 레포는 공개).
"""
import importlib.util
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.state_store import DashboardStateStore
from app.web_worklog import FIELDS_V2, WorklogSnapshot, summarize
from app.worklog_summary import (
    MAX_DAILY_CALLS,
    GeneratedSummary,
    WorklogSummaryRuntime,
    outbound_titles,
)

KST = ZoneInfo("Asia/Seoul")
TODAY = date(2026, 12, 8)
MEMBERS = [
    {"no": 1, "name": "관리자"},
    {"no": 10, "name": "직원A"},
    {"no": 11, "name": "직원B"},
    {"no": 20, "name": "퇴사자"},
]
ROSTER = ["직원A", "직원B", "직원C", "직원X"]


def at(hh: int, mm: int, ss: float = 0.0) -> str:
    base = datetime(TODAY.year, TODAY.month, TODAY.day, hh, mm) + timedelta(seconds=ss)
    return base.strftime("%Y-%m-%dT%H:%M:%S.%f")[:23]


def payload_v2(rows: list[list[object]], generated: str = "2026-12-09T00:10:00+09:00") -> dict:
    return {
        "schema": 2,
        "generated_at": generated,
        "day": (date.fromisoformat(generated[:10]) - timedelta(days=1)).isoformat(),  # 자정 뒤 어제 하루
        "row_fields": FIELDS_V2,
        "rows": rows,
        "members": MEMBERS,
        "roster": ROSTER,
        "roster_unmatched": ["직원X"],
        "maps": {"1": "직원A 현장", "2": "직원B(2026)"},
        "excluded": {"maps": 2, "rows": 151},
    }


def run(rows: list[list[object]]) -> WorklogSnapshot:
    return summarize(payload_v2(rows), KST, today=TODAY, exclude_member_nos=frozenset({1}))


# ── 스키마 2: 명단 안에서만, 제목은 센 행에서만 ───────────────


def test_roster_limits_people_and_no_record() -> None:
    snap = run([
        [at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"],
        [at(9, 5), 20, 1, "z1", 0, 0, None, ""],   # 명단 밖 편집자(퇴사자)가 명단 맵에 손댐
    ])
    assert [p.name for p in snap.people] == ["직원A"]
    # 명단 이름 중 기록 없는 사람. 회원 목록에 없는 이름(직원X)은 '기록 없음'이 아니라 따로 알린다.
    assert snap.no_record == ["직원B", "직원C"]
    assert snap.roster_unmatched == ["직원X"]
    assert (snap.excluded_maps, snap.excluded_rows) == (2, 151)


def test_titles_come_only_from_counted_rows() -> None:
    rows = [
        [at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"],
        [at(9, 1), 10, 1, "a2", 1, 0, 1, "자재 반입"],
    ]
    # 같은 사람 1분 안 20행 = 대량 정리(셈 밖) — 제목이 실려 와도 요약 재료가 아니다.
    rows += [[at(10, 0, i), 10, 1, f"b{i}", 0, 0, None, f"대량 {i}"] for i in range(25)]
    snap = run(rows)
    person = snap.people[0]
    assert person.titles == ["관로 굴착", "자재 반입"]
    assert person.bulk_runs == 1


def test_titles_never_leave_through_api(tmp_path: Path) -> None:
    now = datetime.now(KST).replace(microsecond=0)
    yesterday = now.date() - timedelta(days=1)
    data = payload_v2([[f"{yesterday.isoformat()}T09:00:00.000", 10, 1, "a1", 0, 0, None, "비밀스러운 가지 제목"]],
                      generated=now.isoformat())
    path = tmp_path / "w.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    settings = Settings(_env_file=None, app_demo_mode=True, sqlite_path=":memory:", worklog_export_path=str(path))
    with TestClient(create_app(settings)) as client:
        body = client.get("/api/worklog").json()
    assert body["status"] == "ok"
    assert "비밀스러운" not in json.dumps(body, ensure_ascii=False)
    assert "titles" not in body["people"][0]
    assert body["excluded_maps"] == 2


# ── 요약 런타임 ───────────────────────────────────────────────


class FakeGenerator:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[list[str], int]] = []
        self.fail = fail

    def generate(self, titles: list[str], omitted: int) -> GeneratedSummary:
        self.calls.append((list(titles), omitted))
        if self.fail:
            raise RuntimeError("boom")
        return GeneratedSummary(text=f"요약 {len(self.calls)}", model="fake")


class Holder:
    def __init__(self, snapshot: WorklogSnapshot) -> None:
        self.snapshot = snapshot

    def __call__(self) -> WorklogSnapshot:
        return self.snapshot


def runtime(snapshot: WorklogSnapshot, generator: FakeGenerator | None):
    store = DashboardStateStore(Path(":memory:"), KST)
    holder = Holder(snapshot)
    return WorklogSummaryRuntime(store=store, worklog_snapshot=holder, generator=generator, timezone=KST), holder


def kst(hh: int, mm: int) -> datetime:
    # 요약은 센 하루(12-08)의 다음 날 아침에 만든다.
    return datetime(2026, 12, 9, hh, mm, tzinfo=KST)


def test_summary_sends_titles_only_and_skips_unchanged() -> None:
    gen = FakeGenerator()
    rt, _ = runtime(run([[at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"]]), gen)
    rt.tick(kst(9, 10))
    assert gen.calls == [(["관로 굴착"], 0)]   # 이름·맵 이름·시각 없이 제목만
    rt.tick(kst(10, 0))
    assert len(gen.calls) == 1                  # 제목이 그대로면 다시 부르지 않는다
    person = rt.apply(rt._worklog_snapshot()).people[0]
    assert (person.summary, person.summary_state, person.summary_outdated) == ("요약 1", "ok", False)


def test_new_titles_wait_30_minutes_and_mark_outdated() -> None:
    gen = FakeGenerator()
    rt, holder = runtime(run([[at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"]]), gen)
    rt.tick(kst(9, 10))
    holder.snapshot = run([
        [at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"],
        [at(9, 15), 10, 1, "a2", 0, 0, None, "자재 반입"],
    ])
    rt.tick(kst(9, 20))
    assert len(gen.calls) == 1
    assert rt.apply(holder.snapshot).people[0].summary_outdated is True
    rt.tick(kst(9, 41))
    assert gen.calls[-1] == (["관로 굴착", "자재 반입"], 0)
    assert rt.apply(holder.snapshot).people[0].summary == "요약 2"


def test_failure_keeps_previous_summary_and_counts_call() -> None:
    gen = FakeGenerator()
    rt, holder = runtime(run([[at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"]]), gen)
    rt.tick(kst(9, 10))
    gen.fail = True
    holder.snapshot = run([
        [at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"],
        [at(9, 15), 10, 1, "a2", 0, 0, None, "자재 반입"],
    ])
    rt.tick(kst(9, 45))
    person = rt.apply(holder.snapshot).people[0]
    assert (person.summary, person.summary_outdated) == ("요약 1", True)
    assert rt._store.get_worklog_summaries(TODAY)[10]["calls"] == 2


def test_first_failure_shows_failed_state() -> None:
    rt, holder = runtime(run([[at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"]]), FakeGenerator(fail=True))
    rt.tick(kst(9, 10))
    assert rt.apply(holder.snapshot).people[0].summary_state == "failed"


def test_daily_cap_is_per_person() -> None:
    gen = FakeGenerator(fail=True)
    rt, _ = runtime(run([[at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"]]), gen)
    for i in range(MAX_DAILY_CALLS + 5):
        rt.tick(kst(0, 0) + timedelta(minutes=31 * i))
    assert len(gen.calls) == MAX_DAILY_CALLS


def test_not_ok_or_other_day_snapshot_is_not_summarized() -> None:
    gen = FakeGenerator()
    rt, holder = runtime(run([[at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"]]), gen)
    rt.tick(datetime(2026, 12, 8, 18, 0, tzinfo=KST))  # 그 날 당일(아직 하루가 안 끝남)
    rt.tick(datetime(2026, 12, 10, 9, 0, tzinfo=KST))  # 이틀 뒤(그저께 자료)
    holder.snapshot = WorklogSnapshot(status="failed")
    rt.tick(kst(9, 10))
    assert gen.calls == []


def test_disabled_and_none_states() -> None:
    rt, holder = runtime(run([
        [at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"],
        [at(9, 0), 11, 2, "b1", 2, 0, 0, ""],   # 옮기기만(제목 그대로) → 센 행 없음
    ]), None)
    states = {p.name: p.summary_state for p in rt.apply(holder.snapshot).people}
    assert states.get("직원A") == "disabled"


def test_outbound_titles_cap_keeps_latest() -> None:
    titles = [f"t{i}" for i in range(100)]
    sent, omitted = outbound_titles(titles)
    assert (len(sent), omitted, sent[-1]) == (80, 20, "t99")


# ── 웹버전 서버 쪽 내보내기(명단 거르기) ─────────────────────


def load_export():
    spec = importlib.util.spec_from_file_location(
        "web_worklog_export", Path(__file__).resolve().parent.parent / "scripts" / "web_worklog_export.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_export_roster_prefix_and_trace(tmp_path: Path) -> None:
    module = load_export()
    roster_file = tmp_path / "roster.txt"
    roster_file.write_text("# 명단\n직원A\n\n직원B\n직원A\n", encoding="utf-8")
    roster = module.read_roster(roster_file)
    assert roster == ["직원A", "직원B"]
    assert module.roster_owner("직원B (26년하반기)", roster) == "직원B"
    assert module.roster_owner("예전 직원 맵", roster) is None
    members = {10: "직원A", 20: "퇴사자"}
    maps = {"1": "직원A 현장", "9": "예전 직원 맵"}
    raw = [
        [at(9, 0), "10", "1", "g1", "0", "N", "", "관로&nbsp;굴착"],
        [at(9, 1), "20", "1", "g2", "0", "N", "", "남의 제목"],     # 명단 밖 편집자: 행은 남고 제목은 없다
        [at(9, 2), "10", "1", "g3", "3", "Y", "", "지운 가지"],      # 삭제: 제목 없음
        [at(9, 3), "10", "9", "g4", "0", "N", "", "명단 밖 맵"],     # 명단 밖 맵: 행째 빠지고 개수만
    ]
    rows, excluded = module.filter_to_roster(raw, members, maps, roster)
    assert [r[7] for r in rows] == [rows[0][7], "", ""]
    assert rows[0][7] and "굴착" in rows[0][7]
    assert excluded == {"maps": 1, "rows": 1}


def test_export_parse_keeps_control_chars_inside_values() -> None:
    module = load_export()
    # 제목 안의 \r·\x1c·\u2028은 행 구분이 아니다(--batch는 그대로 내보낸다). 행 구분은 \n뿐.
    out = "a\tb\r제목\x1c중간\u2028끝\nc\td\n".encode("utf-8")
    rows = module.parse_batch(out, 2)
    assert len(rows) == 2 and rows[0][1].endswith("끝")


def test_export_parse_fails_on_wrong_column_count() -> None:
    module = load_export()
    with pytest.raises(RuntimeError):
        module.parse_batch("a\tb\nc\n".encode("utf-8"), 2)


def test_export_empty_roster_fails(tmp_path: Path) -> None:
    module = load_export()
    roster_file = tmp_path / "roster.txt"
    roster_file.write_text("# 비어 있음\n", encoding="utf-8")
    with pytest.raises(Exception):
        module.read_roster(roster_file)


def test_receiver_accepts_schema_2(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "receive_worklog_export", Path(__file__).resolve().parent.parent / "scripts" / "receive_worklog_export.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = tmp_path / "w" / "web_worklog.json"
    module.receive(json.dumps(payload_v2([])).encode("utf-8"), target)
    assert json.loads(target.read_text(encoding="utf-8"))["schema"] == 2


def test_long_summary_is_clipped_with_ellipsis_not_silently() -> None:
    from app.worklog_summary import MAX_TEXT_LENGTH, clip

    assert clip("짧은 요약했습니다.") == "짧은 요약했습니다."
    clipped = clip("가" * (MAX_TEXT_LENGTH + 30))
    assert len(clipped) == MAX_TEXT_LENGTH and clipped.endswith("…")


def test_prompt_version_change_regenerates_same_titles(monkeypatch) -> None:
    import app.worklog_summary as module

    gen = FakeGenerator()
    rt, _ = runtime(run([[at(9, 0), 10, 1, "a1", 0, 0, None, "관로 굴착"]]), gen)
    rt.tick(kst(9, 10))
    monkeypatch.setattr(module, "PROMPT_VERSION", "next")
    rt.tick(kst(9, 41))  # 제목은 그대로지만 지시문이 바뀌었다 → 30분 간격 뒤 한 번 다시
    assert len(gen.calls) == 2


def test_model_monologue_falls_back_to_title_sentence() -> None:
    from app.worklog_summary import tidy

    leaked = "제목이 하나뿐이라 요약합니다. Wait, the instruction says to output only one line."
    assert tidy(leaked, ["향후계획"]) == "'향후계획' 가지를 정리했습니다."
    assert tidy("KDN 공사비 산출 오류 대응과 PDF 전달을 처리했습니다", ["KDN 공사비", "PDF 전달"]) \
        == "KDN 공사비 산출 오류 대응과 PDF 전달을 처리했습니다."
    assert tidy("관로 굴착과 자재 반입 등", ["a", "b", "c", "d"]) == "'a', 'b', 'c' 등 가지를 정리했습니다."
