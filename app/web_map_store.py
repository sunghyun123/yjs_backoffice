"""씽크와이즈 웹버전 맵의 읽기용 사본(SQLite). 설계: `씽크와이즈MCP_설계.md` 4절.

갱신 방법은 '맵 하나를 통째로 교체' 하나뿐이다. 그래서 파생값인 경로(path)를 저장해도 어긋날 틈이 없다.
가지 하나만 고치는 기능을 넣으면 이 전제가 깨진다.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

PATH_SEPARATOR = " > "
# 제목이 5천 자인 가지가 실제로 있다. 경로는 위치를 알리는 용도라 조상 제목마다 자른다(제목 칸은 원문 그대로).
PATH_PART_MAX = 80

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS web_map (
    fno        INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    want_print TEXT NOT NULL,             -- 마지막 목록에 적힌 원본 지문
    have_print TEXT NOT NULL DEFAULT '',  -- 지금 사본의 지문. 둘이 다르면 받아야 할 맵
    node_count INTEGER NOT NULL DEFAULT 0,
    detached   INTEGER NOT NULL DEFAULT 0, -- 최상위에서 이어지지 않아 저장하지 않은 가지 수
    loaded_at  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS web_node (
    fno        INTEGER NOT NULL,
    guid       TEXT NOT NULL,
    parent     TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    depth      INTEGER NOT NULL,
    title      TEXT NOT NULL,
    path       TEXT NOT NULL,             -- 조상 제목만(자기 제목 제외)
    note       TEXT NOT NULL,
    attached   INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (fno, guid)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_web_node_parent ON web_node(fno, parent, seq);
CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class RejectedError(ValueError):
    """받은 자료가 이상해 사본을 바꾸지 않았다."""


def build_tree(nodes: list[list[Any]]) -> tuple[list[tuple[Any, ...]], int]:
    """(최상위에서 닿는 가지들, 닿지 않은 가지 수). 부모가 없어졌거나 서로를 부모로 가리키는 가지는 닿지 않는다."""
    children: dict[str, list[list[Any]]] = {}
    for node in nodes:
        children.setdefault(node[1], []).append(node)
    result: list[tuple[Any, ...]] = []
    seen: set[str] = set()
    stack = [(node, 0, "") for node in children.get("", [])]
    while stack:
        node, depth, path = stack.pop()
        guid, parent, seq, title, note, attached, created, updated = node
        if not guid or guid in seen:
            raise RejectedError("가지 식별자가 비었거나 겹칩니다")
        seen.add(guid)
        result.append(
            (guid, parent, seq, depth, title, path, note, attached, created, updated)
        )
        part = " ".join(title.split())
        if len(part) > PATH_PART_MAX:
            part = part[:PATH_PART_MAX] + "…"
        child_path = f"{path}{PATH_SEPARATOR}{part}" if path else part
        stack.extend((child, depth + 1, child_path) for child in children.get(guid, []))
    return result, len(nodes) - len(result)


class WebMapStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        connection.execute("PRAGMA journal_mode=WAL")
        # 씽크와이즈에서 지운 글이 파일 빈자리에 남지 않게 한다.
        connection.execute("PRAGMA secure_delete=ON")
        connection.executescript(SCHEMA_SQL)
        return connection

    def apply_manifest(self, maps: list[dict[str, Any]], generated_at: str) -> list[int]:
        """목록에 없는 맵을 지우고, 받아야 할 맵 번호를 돌려준다."""
        incoming = {int(m["fno"]): (str(m["name"]), str(m["print"])) for m in maps}
        if not incoming:
            raise RejectedError("맵 목록이 비었습니다")
        with closing(self._connect()) as connection, _transaction(connection):
            existing = {row[0] for row in connection.execute("SELECT fno FROM web_map")}
            # 목록이 갑자기 줄면 권한표나 조회가 잘못됐을 가능성이 크다. 정말 줄인 것이면 사본 파일을 지우면 된다.
            if len(existing & incoming.keys()) * 2 < len(existing):
                raise RejectedError(
                    f"맵이 {len(existing)}개에서 {len(existing & incoming.keys())}개로 줄어 반영하지 않았습니다"
                )
            for fno in existing - incoming.keys():
                connection.execute("DELETE FROM web_node WHERE fno = ?", (fno,))
                connection.execute("DELETE FROM web_map WHERE fno = ?", (fno,))
            connection.executemany(
                "INSERT INTO web_map(fno, name, want_print) VALUES(?, ?, ?) "
                "ON CONFLICT(fno) DO UPDATE SET name = excluded.name, want_print = excluded.want_print",
                [(fno, name, mark) for fno, (name, mark) in incoming.items()],
            )
            _set_state(connection, "manifest_at", generated_at)
            needed = _needed(connection)
            if not needed:
                _mark_success(connection)
        return needed

    def replace_maps(self, maps: list[dict[str, Any]], received_at: str) -> None:
        with closing(self._connect()) as connection:
            for item in maps:
                fno = int(item["fno"])
                nodes, detached = build_tree(item["nodes"])
                with _transaction(connection):
                    connection.execute("DELETE FROM web_node WHERE fno = ?", (fno,))
                    updated = connection.execute(
                        "UPDATE web_map SET have_print = ?, node_count = ?, detached = ?, loaded_at = ? "
                        "WHERE fno = ?",
                        (str(item["print"]), len(nodes), detached, received_at, fno),
                    )
                    if updated.rowcount != 1:
                        # 목록에 없는 맵이다. 범위 밖 내용이 사본에 들어오지 않게 막는다.
                        raise RejectedError(f"목록에 없는 맵입니다: {fno}")
                    connection.executemany(
                        "INSERT INTO web_node(fno, guid, parent, seq, depth, title, path, note, attached, "
                        "created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        ((fno, *node) for node in nodes),
                    )
            with _transaction(connection):
                if not _needed(connection):
                    _mark_success(connection)

    def record_error(self, message: str, at: str) -> None:
        with closing(self._connect()) as connection, _transaction(connection):
            _set_state(connection, "last_error", f"{at} {message}"[:300])

    def state(self) -> dict[str, str]:
        """manifest_at(마지막 목록), success_at(모든 맵이 원본과 같았던 마지막 목록 시각), last_error."""
        with closing(self._connect()) as connection:
            return dict(connection.execute("SELECT key, value FROM sync_state").fetchall())


class _transaction:
    """맵 교체가 도중에 실패하면 이전 상태로 되돌린다."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def __enter__(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")

    def __exit__(self, kind: object, *_: object) -> None:
        self._connection.execute("COMMIT" if kind is None else "ROLLBACK")


def _needed(connection: sqlite3.Connection) -> list[int]:
    rows = connection.execute(
        "SELECT fno FROM web_map WHERE have_print <> want_print ORDER BY fno"
    ).fetchall()
    return [row[0] for row in rows]


def _set_state(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute("INSERT OR REPLACE INTO sync_state(key, value) VALUES(?, ?)", (key, value))


def _mark_success(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT OR REPLACE INTO sync_state(key, value) "
        "SELECT 'success_at', value FROM sync_state WHERE key = 'manifest_at'"
    )
    connection.execute("DELETE FROM sync_state WHERE key = 'last_error'")
