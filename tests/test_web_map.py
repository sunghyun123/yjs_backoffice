"""씽크와이즈 맵 사본 — 내보내기·받기·교체. 자료는 모두 가상 값이다(이 레포는 공개)."""
import gzip
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.web_map_store import RejectedError, WebMapStore, build_tree
from scripts import web_map_export as export
from scripts.receive_web_map import receive

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))


def node(guid: str, parent: str = "", title: str = "", seq: int = 0, note: str = "") -> list:
    return [guid, parent, seq, title or guid, note, 0, "2026-12-01T09:00:00", "2026-12-02T09:00:00"]


class FakeSource:
    """웹버전 DB 대신 쓰는 원본. 지문은 내용 전체라 무엇이 바뀌든 달라진다."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.maps: dict[int, list] = {}
        self.read: list[int] = []
        monkeypatch.setattr(export, "build_manifest", self._manifest)
        monkeypatch.setattr(export, "read_nodes", self._nodes)

    def _manifest(self, _member: int, now: datetime) -> dict:
        return {
            "schema": 1, "kind": "manifest", "generated_at": now.isoformat(),
            "maps": [{"fno": f, "name": f"맵{f}", "print": repr(n), "count": len(n)}
                     for f, n in self.maps.items()],
        }

    def _nodes(self, fno: int) -> list:
        self.read.append(fno)
        return self.maps[fno]


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> FakeSource:
    return FakeSource(monkeypatch)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "webmap" / "webmap.db"


def sync(source: FakeSource, db: Path) -> list[int]:
    """전송 한 주기. 이번에 내용을 보낸 맵 번호를 돌려준다."""
    source.read.clear()
    store = WebMapStore(db)
    export.sync(lambda data: json.dumps(receive(data, store, NOW)).encode(), 9, NOW)
    return list(source.read)


def rows(db: Path, sql: str = "SELECT fno, guid, title, path FROM web_node ORDER BY fno, guid") -> list:
    connection = sqlite3.connect(db)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def test_first_sync_copies_tree_with_paths(source: FakeSource, db: Path) -> None:
    source.maps = {1: [node("a", title="공사"), node("b", "a", "진행\n사항"), node("c", "b", "착공")]}
    assert sync(source, db) == [1]
    assert rows(db) == [
        (1, "a", "공사", ""), (1, "b", "진행\n사항", "공사"), (1, "c", "착공", "공사 > 진행 사항"),
    ]
    assert WebMapStore(db).state()["success_at"] == NOW.isoformat()


@pytest.mark.parametrize("changed", [
    [node("a"), node("b", "a")],                                      # 삭제
    [node("a"), node("b", "a"), node("c", "b")],                      # 이동
    [node("a"), node("b", "a"), node("c", "a", "새 제목")],            # 제목
    [node("a"), node("b", "a", seq=5), node("c", "a")],               # 순서
    [node("a"), node("b", "a"), node("c", "a", note="메모")],          # 메모
])
def test_changed_map_matches_source_and_others_are_not_resent(
    source: FakeSource, db: Path, changed: list
) -> None:
    source.maps = {1: [node("a"), node("b", "a"), node("c", "a")], 2: [node("x")]}
    sync(source, db)
    source.maps[1] = changed
    assert sync(source, db) == [1]
    assert rows(db, "SELECT guid, parent, seq, title, note FROM web_node WHERE fno=1 ORDER BY guid") == [
        (n[0], n[1], n[2], n[3], n[4]) for n in changed
    ]
    assert sync(source, db) == []


def test_map_out_of_scope_is_removed(source: FakeSource, db: Path) -> None:
    source.maps = {1: [node("a")], 2: [node("secret")], 3: [node("c")]}
    sync(source, db)
    del source.maps[2]
    sync(source, db)
    assert [r[0] for r in rows(db)] == [1, 3]
    # 지운 글자가 파일 어디에도 남지 않는다
    connection = sqlite3.connect(db)
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    assert b"secret" not in db.read_bytes()


def test_empty_or_collapsed_manifest_keeps_copy(source: FakeSource, db: Path) -> None:
    source.maps = {n: [node("a")] for n in range(1, 6)}
    sync(source, db)
    before = rows(db)
    for broken in ({}, {1: [node("a")], 2: [node("a")]}, {n: [node("a")] for n in range(11, 20)}):
        source.maps = broken
        with pytest.raises(RejectedError):
            sync(source, db)
        assert rows(db) == before
    assert "받는 쪽" in WebMapStore(db).state()["last_error"]


def test_failed_replace_keeps_previous_map_and_retries(source: FakeSource, db: Path) -> None:
    source.maps = {1: [node("a", title="옛 제목")]}
    sync(source, db)
    source.maps[1] = [node("a", title="새 제목"), [*node("b", "a")[:3], None, *node("b")[4:]]]
    with pytest.raises(Exception):
        sync(source, db)
    assert rows(db) == [(1, "a", "옛 제목", "")]
    source.maps[1] = [node("a", title="새 제목")]
    assert sync(source, db) == [1]
    assert rows(db) == [(1, "a", "새 제목", "")]
    assert "last_error" not in WebMapStore(db).state()


def test_constraint_failure_midway_rolls_back(source: FakeSource, db: Path) -> None:
    source.maps = {1: [node("a", title="옛 제목")]}
    sync(source, db)
    bad = node("b", "a")
    bad[7] = None  # 넣는 도중에 NOT NULL 위반 → 이미 지운 옛 가지가 되살아나야 한다
    source.maps[1] = [node("a", title="새 제목"), bad]
    with pytest.raises(sqlite3.IntegrityError):
        sync(source, db)
    assert rows(db) == [(1, "a", "옛 제목", "")]


def test_map_not_in_manifest_is_refused(source: FakeSource, db: Path) -> None:
    source.maps = {1: [node("a")]}
    sync(source, db)
    with pytest.raises(RejectedError):
        WebMapStore(db).replace_maps([{"fno": 99, "print": "p", "nodes": [node("z")]}], "t")
    assert [r[0] for r in rows(db)] == [1]


def test_detached_and_cyclic_nodes_are_counted_not_stored() -> None:
    kept, detached = build_tree(
        [node("a"), node("b", "a"), node("lost", "gone"), node("under", "lost"),
         node("x", "y"), node("y", "x"), node("self", "self")]
    )
    assert sorted(n[0] for n in kept) == ["a", "b"]
    assert detached == 5


def test_very_deep_tree_does_not_recurse() -> None:
    chain = [node("n0")] + [node(f"n{i}", f"n{i-1}") for i in range(1, 3000)]
    kept, detached = build_tree(chain)
    assert (len(kept), detached) == (3000, 0)


def test_long_ancestor_title_is_cut_only_in_path() -> None:
    kept, _ = build_tree([node("a", title="가" * 5000), node("b", "a")])
    by_guid = {n[0]: n for n in kept}
    assert len(by_guid["a"][4]) == 5000
    assert by_guid["b"][5] == "가" * 80 + "…"


def test_receiver_rejects_garbage(db: Path) -> None:
    store = WebMapStore(db)
    for data in (b"", b"plain", gzip.compress(b"[]"), gzip.compress(b'{"schema":2}'),
                 gzip.compress(b'{"schema":1,"kind":"other"}')):
        with pytest.raises(Exception):
            receive(data, store, NOW)


def test_parse_batch_keeps_carriage_return_and_rejects_short_rows() -> None:
    assert export.parse_batch("a\t첫\r둘\n".encode(), 2) == [["a", "첫\r둘"]]
    with pytest.raises(RuntimeError):
        export.parse_batch(b"a\tb\nc\n", 2)


@pytest.mark.parametrize(("raw", "expected"), [
    (r'<title>"진행\n사항"</title>', "진행\n사항"),
    ('<title>"첫\r\\n둘"</title>', "첫\n둘"),
    ('<title>"A &amp; B &lt;1&gt;"</title>', "A & B <1>"),
    ('<title>""인용" 끝"</title>', '"인용" 끝'),
    (r'<title>"C:\\new"</title>', r"C:\new"),
    ('<title>""</title>', ""),
    ("", ""),
])
def test_title_text(raw: str, expected: str) -> None:
    assert export.tag_text(raw, "title") == expected


def test_manifest_scope_and_empty_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    answers = iter([[["1", "가맵.twdx", "0"], ["2", "빈맵", "0"], ["3", "잠근맵", "1"]], [["1", "3", "77", "2026-12-30 10:00:00.000"]]])
    monkeypatch.setattr(export, "run_sql", lambda sql, _c: (asked.append(sql), next(answers))[1])
    manifest = export.build_manifest(9, NOW)
    assert manifest["maps"] == [
        {"fno": 1, "name": "가맵", "print": "3:77:2026-12-30 10:00:00.000", "count": 3},
        {"fno": 2, "name": "빈맵", "print": "0", "count": 0},
    ]
    assert "pwSalt" in asked[0] and "mb_no = 9" in asked[0]
    monkeypatch.setattr(export, "run_sql", lambda _sql, _c: [])
    with pytest.raises(RuntimeError):
        export.build_manifest(9, NOW)


@pytest.mark.parametrize(("locked_ok", "exclude", "expected"), [
    (None, None, [1, 2]),                       # 비밀번호 맵은 기본으로 빠진다
    ("3  # 설명\n\n", None, [1, 2, 3]),          # 적은 것만 들어오고 4는 그대로 빠진다
    ("3\n", "2\n3\n", [1]),                     # 둘 다 적으면 빼는 쪽이 이긴다
    ("99\n", None, [1, 2]),                     # 열람 권한이 없는 맵은 적어도 들어오지 않는다
])
def test_map_number_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    locked_ok: str | None, exclude: str | None, expected: list[int],
) -> None:
    for name, text in (("LOCKED_OK_PATH", locked_ok), ("EXCLUDE_PATH", exclude)):
        path = tmp_path / name
        if text is not None:
            path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(export, name, path)
    found = [["1", "가", "0"], ["2", "나", "0"], ["3", "다", "1"], ["4", "라", "1"]]
    monkeypatch.setattr(export, "run_sql", lambda _sql, columns: found if columns == 3 else [])
    assert [m["fno"] for m in export.build_manifest(9, NOW)["maps"]] == expected


def test_broken_map_number_setting_stops_sending(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "exclude.txt"
    path.write_text("십\n", encoding="utf-8")
    monkeypatch.setattr(export, "EXCLUDE_PATH", path)
    monkeypatch.setattr(export, "run_sql", lambda _sql, _c: [["1", "가", "0"]])
    with pytest.raises(ValueError):
        export.build_manifest(9, NOW)


def test_batches_never_split_a_map() -> None:
    entries = [{"fno": n, "count": c} for n, c in enumerate([30, 30, 200, 10])]
    assert [[e["fno"] for e in g] for g in export.batches(entries, 100)] == [[0, 1], [2], [3]]
