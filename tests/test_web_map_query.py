"""씽크와이즈 맵 조회 API. 자료는 모두 가상 값이다(이 레포는 공개)."""
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import web_map_query
from app.config import Settings
from app.main import create_app
from app.web_map_query import NotFoundError, WebMapReader
from app.web_map_store import WebMapStore

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))


def node(guid: str, parent: str = "", title: str = "", seq: int = 0, note: str = "",
         updated: str = "2026-12-01T09:00:00") -> list:
    return [guid, parent, seq, title or guid, note, 0, "2026-11-01T09:00:00", updated]


def fill(db: Path, maps: dict[int, tuple[str, list]], at: datetime = NOW) -> WebMapReader:
    store = WebMapStore(db)
    store.apply_manifest([{"fno": f, "name": n, "print": "p"} for f, (n, _) in maps.items()], at.isoformat())
    store.replace_maps([{"fno": f, "print": "p", "nodes": nodes} for f, (_, nodes) in maps.items()], at.isoformat())
    return WebMapReader(db, 1800)


@pytest.fixture
def reader(tmp_path: Path) -> WebMapReader:
    return fill(tmp_path / "m.db", {
        1: ("가맵", [
            node("root", title="현장"),
            node("s2", "root", "둘째 현장", seq=2),
            node("s1", "root", "첫째 현장", seq=1),
            node("a", "s1", "준공 서류", note="도면 포함", updated="2026-12-30T00:00:00"),
            node("b", "a", "제출\n완료", updated="2026-12-29T23:59:59"),
            node("pct", "s2", "공정 100%"),
        ]),
        2: ("나맵", [node("x", title="준공 예정", updated="2026-12-30T11:00:00")]),
    })


def guids(items: list) -> list[str]:
    return [item.guid for item in items]


def test_maps_lists_newest_first_with_as_of(reader: WebMapReader) -> None:
    result = reader.maps(NOW)
    assert (result.status, result.as_of) == ("ok", NOW.isoformat())
    assert [(m.fno, m.name, m.nodes) for m in result.maps] == [(2, "나맵", 1), (1, "가맵", 6)]


@pytest.mark.parametrize(("query", "fno", "expected"), [
    ("준공", None, ["x", "a"]),
    ("준공", 1, ["a"]),
    ("첫째 준공", None, ["a"]),       # 한 낱말은 상위 가지에 있다
    ("가맵 준공", None, ["a"]),       # 한 낱말은 맵 이름에 있다
    ("도면", None, ["a"]),            # 메모
    ("제출 완료", None, ["b"]),       # 제목 안의 줄바꿈
    ("첫째", None, ["s1"]),           # 상위만 맞은 하위 가지는 딸려 오지 않는다
    ("가맵", None, []),
    ("100%", None, ["pct"]),
    ("%", None, ["pct"]),             # 와일드카드가 아니라 글자로 찾는다
    ("_", None, []),
    ("준공 없는말", None, []),
])
def test_search(reader: WebMapReader, query: str, fno: int | None, expected: list[str]) -> None:
    result = reader.search(NOW, query, fno, 30)
    assert guids(result.hits) == expected
    assert result.total == len(expected)


def test_search_shows_location_and_puts_fuller_match_first(reader: WebMapReader) -> None:
    hits = reader.search(NOW, "현장 첫째", None, 30).hits
    assert guids(hits) == ["s1"]
    assert (hits[0].map_name, hits[0].path) == ("가맵", "현장")


def test_search_puts_fuller_match_before_newer(tmp_path: Path) -> None:
    reader = fill(tmp_path / "m.db", {1: ("맵", [
        node("top", title="준공"),
        node("new", "top", "서류", updated="2026-12-30T10:00:00"),
        node("full", "top", "준공 서류", updated="2026-01-01T10:00:00"),
    ])})
    assert guids(reader.search(NOW, "준공 서류", None, 30).hits) == ["full", "new"]


def test_search_limit_reports_total_and_long_text_is_marked(tmp_path: Path) -> None:
    reader = fill(tmp_path / "m.db", {1: ("맵", [node(f"n{i}", title="가" * 1000) for i in range(5)])})
    result = reader.search(NOW, "가", None, 2)
    assert (result.total, len(result.hits)) == (5, 2)
    assert result.hits[0].cut and len(result.hits[0].title) == web_map_query.LIST_TEXT_MAX


def test_recent_starts_at_midnight(reader: WebMapReader) -> None:
    today = reader.recent(NOW, 1, None, 50)
    assert guids(today.hits) == ["x", "a"]
    assert [(m.fno, m.changed) for m in today.maps] == [(1, 1), (2, 1)]
    two = reader.recent(NOW, 2, 1, 1)
    assert (two.since.isoformat(), two.total, guids(two.hits)) == ("2026-12-29", 2, ["a"])


def test_outline_keeps_map_order_and_counts_hidden(reader: WebMapReader) -> None:
    result = reader.outline(NOW, 1, None, 3, 300)
    assert [(n.guid, n.depth, n.hidden_children) for n in result.nodes] == [
        ("root", 0, 0), ("s1", 1, 0), ("a", 2, 1), ("s2", 1, 0), ("pct", 2, 0),
    ]
    assert not result.truncated  # 단계 제한은 요청한 대로다. 남은 하위는 hidden_children이 알린다


def test_outline_from_node(reader: WebMapReader) -> None:
    result = reader.outline(NOW, 1, "s1", 20, 300)
    assert (result.map_name, result.path) == ("가맵", "현장")
    assert [(n.guid, n.depth, n.hidden_children) for n in result.nodes] == [("s1", 0, 0), ("a", 1, 0), ("b", 2, 0)]


def test_outline_limit_drops_deepest_first(reader: WebMapReader) -> None:
    result = reader.outline(NOW, 1, None, 20, 3)
    assert result.truncated
    assert [(n.guid, n.hidden_children) for n in result.nodes] == [("root", 0), ("s1", 1), ("s2", 1)]


def test_outline_char_budget_but_first_node_always_whole(tmp_path: Path) -> None:
    big = "가" * (web_map_query.CHAR_BUDGET + 1)
    reader = fill(tmp_path / "m.db", {1: ("맵", [node("a", title=big), node("b", "a")])})
    result = reader.outline(NOW, 1, None, 5, 300)
    assert guids(result.nodes) == ["a"] and result.nodes[0].title == big
    assert result.truncated and result.nodes[0].hidden_children == 1


def test_unknown_map_or_node(reader: WebMapReader) -> None:
    for call in (
        lambda: reader.outline(NOW, 9, None, 3, 10),
        lambda: reader.outline(NOW, 2, "a", 3, 10),  # 다른 맵의 가지
        lambda: reader.search(NOW, "준공", 9, 10),
        lambda: reader.recent(NOW, 1, 9, 10),
    ):
        with pytest.raises(NotFoundError):
            call()


def test_waiting_until_first_full_copy_then_stale(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    reader = WebMapReader(db, 1800)
    assert reader.maps(NOW).status == "waiting"
    assert not db.exists()  # 조회가 빈 파일을 만들지 않는다
    store = WebMapStore(db)
    store.apply_manifest([{"fno": n, "name": "맵", "print": "p"} for n in (1, 2)], NOW.isoformat())
    store.replace_maps([{"fno": 1, "print": "p", "nodes": [node("a")]}], NOW.isoformat())
    assert reader.search(NOW, "a", None, 10).status == "waiting"  # 맵 하나만 왔다
    store.replace_maps([{"fno": 2, "print": "p", "nodes": []}], NOW.isoformat())
    assert reader.maps(NOW + timedelta(minutes=30)).status == "ok"
    late = reader.maps(NOW + timedelta(minutes=31))
    assert (late.status, len(late.maps)) == ("stale", 2)


def api(tmp_path: Path, **extra: object) -> TestClient:
    settings = Settings(_env_file=None, app_demo_mode=True, sqlite_path=":memory:",
                        webmap_db_path=str(tmp_path / "m.db"), **extra)
    return TestClient(create_app(settings))


PATHS = ["/api/webmap/maps", "/api/webmap/search?q=a", "/api/webmap/nodes?fno=1", "/api/webmap/recent"]


@pytest.mark.parametrize("path", PATHS)
def test_dashboard_user_cannot_read_maps_unless_listed(tmp_path: Path, path: str) -> None:
    fill(tmp_path / "m.db", {1: ("맵", [node("a")])})
    base = {"app_trust_tailscale_headers": True, "app_allowed_tailscale_users": "boss@x.test,staff@x.test"}

    def status(client: TestClient, login: str) -> int:
        return client.get(path, headers={"Tailscale-User-Login": login} if login else {}).status_code

    with api(tmp_path, **base, webmap_allowed_tailscale_users="Boss@x.test, outsider@x.test") as client:
        assert status(client, "boss@x.test") == 200
        assert status(client, "staff@x.test") == 403
        assert status(client, "outsider@x.test") == 403  # 대시보드 허용 목록에 없다
        assert status(client, "") == 403
    with api(tmp_path, **base) as client:  # 설정을 빠뜨리면 열리지 않고 닫힌다
        assert status(client, "boss@x.test") == 403


def test_api_errors_and_waiting(tmp_path: Path) -> None:
    with api(tmp_path) as client:
        assert client.get("/api/webmap/maps").json() == {"status": "waiting", "as_of": None, "maps": []}
        fill(tmp_path / "m.db", {1: ("맵", [node("a")])})
        assert client.get("/api/webmap/nodes?fno=2").status_code == 404
        assert client.get("/api/webmap/nodes?fno=1&guid=zz").status_code == 404
        assert client.get("/api/webmap/search?q=%20").status_code == 422
        assert client.get("/api/webmap/search?q=a").json()["total"] == 1
