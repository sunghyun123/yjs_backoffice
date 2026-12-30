"""씽크와이즈 맵 사본에서 찾아 읽는다(읽기 전용). 설계: `씽크와이즈MCP_설계.md` 5절.

받는 쪽은 Claude다. 그래서 세 가지를 지킨다.
- 답마다 기준 시각(as_of)과 상태를 붙인다. 오래된 사본을 지금 내용처럼 말하지 않게 한다.
- 한도로 잘린 것은 잘렸다고 알린다. 빠진 것을 '없음'으로 말하지 않게 한다.
- 가지마다 맵 이름과 경로를 붙인다. 사람이 씽크와이즈에서 찾아가 확인할 수 있게 한다.
"""
from __future__ import annotations

import sqlite3
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

# 한 답에 담는 글자 수. 맵 하나가 수만 가지라 한도가 없으면 Claude의 대화가 한 번에 찬다.
CHAR_BUDGET = 40_000
# 검색·최근 변경은 목록이라 긴 제목을 자른다. 전문은 가지 읽기로 본다.
LIST_TEXT_MAX = 300

Status = Literal["ok", "stale", "waiting"]


class Reply(BaseModel):
    """as_of = 사본이 원본과 같았던 마지막 시각(KST). waiting이면 자료가 없는 것이지 맵이 빈 것이 아니다."""

    status: Status = "waiting"
    as_of: str | None = None


class MapItem(BaseModel):
    fno: int
    name: str
    nodes: int
    updated_at: str


class MapList(Reply):
    maps: list[MapItem] = Field(default_factory=list)


class Hit(BaseModel):
    fno: int
    map_name: str
    guid: str
    path: str
    title: str
    note: str
    attached: bool
    created_at: str
    updated_at: str
    cut: bool  # 제목이나 메모를 잘랐다


class SearchResult(Reply):
    total: int = 0  # 한도와 상관없이 맞은 가지 전부
    hits: list[Hit] = Field(default_factory=list)


class MapChange(BaseModel):
    fno: int
    name: str
    changed: int


class RecentResult(Reply):
    since: date
    total: int = 0
    maps: list[MapChange] = Field(default_factory=list)
    hits: list[Hit] = Field(default_factory=list)


class OutlineNode(BaseModel):
    guid: str
    depth: int  # 읽기 시작한 곳이 0
    title: str
    note: str
    attached: bool
    updated_at: str
    hidden_children: int  # 바로 아래 가지 중 이 답에 담지 않은 수


class Outline(Reply):
    fno: int
    map_name: str = ""
    path: str = ""  # 시작 가지의 조상
    truncated: bool = False  # 개수·글자 한도 때문에 요청한 단계까지 다 담지 못했다
    nodes: list[OutlineNode] = Field(default_factory=list)


class NotFoundError(LookupError):
    pass


class WebMapReader:
    def __init__(self, path: Path, max_age_seconds: int) -> None:
        self._path = path
        self._max_age = timedelta(seconds=max_age_seconds)

    @contextmanager
    def _open(self, now: datetime) -> Iterator[tuple[sqlite3.Connection | None, Status, str | None]]:
        """읽는 동안 맵이 교체돼도 한 시점의 내용만 보이게 트랜잭션 하나로 읽는다."""
        if not self._path.is_file():
            yield None, "waiting", None
            return
        connection = sqlite3.connect(f"{self._path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        try:
            connection.isolation_level = None
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT value FROM sync_state WHERE key = 'success_at'"
            ).fetchone()
            if row is None:  # 첫 전송이 아직 끝나지 않았다. 일부 맵만 있는 상태로 답하지 않는다.
                yield None, "waiting", None
                return
            age = now - datetime.fromisoformat(row[0])
            yield connection, "stale" if age > self._max_age else "ok", row[0]
        finally:
            connection.close()

    def maps(self, now: datetime) -> MapList:
        with self._open(now) as (connection, status, as_of):
            if connection is None:
                return MapList()
            rows = connection.execute(
                "SELECT m.fno, m.name, m.node_count AS nodes, IFNULL(MAX(n.updated_at), '') AS updated_at "
                "FROM web_map m LEFT JOIN web_node n ON n.fno = m.fno "
                "GROUP BY m.fno ORDER BY updated_at DESC, m.fno"
            ).fetchall()
            return MapList(status=status, as_of=as_of, maps=[MapItem(**dict(row)) for row in rows])

    def search(self, now: datetime, query: str, fno: int | None, limit: int) -> SearchResult:
        """낱말이 모두 맞는 가지. 낱말 하나 이상은 그 가지의 제목·메모에 있어야 한다.

        나머지 낱말은 상위 가지나 맵 이름에 있어도 된다('현장 이름'은 위에, '준공'은 아래에 적는 식이라).
        그 가지에 하나도 없으면 빼는 이유: 상위 하나가 맞을 때 하위 수천 개가 모두 딸려 온다.
        """
        words = list(dict.fromkeys(query.split()))
        if not words:
            raise ValueError("찾을 낱말이 없습니다")
        patterns = ["%" + _escape(word) + "%" for word in words]
        own = "(n.title LIKE ? ESCAPE '\\' OR n.note LIKE ? ESCAPE '\\')"
        anywhere = f"({own} OR n.path LIKE ? ESCAPE '\\' OR m.name LIKE ? ESCAPE '\\')"
        where = f"({' OR '.join([own] * len(words))}) AND {' AND '.join([anywhere] * len(words))}"
        params: list[object] = [p for pattern in patterns for p in (pattern,) * 2]
        params += [p for pattern in patterns for p in (pattern,) * 4]
        if fno is not None:
            where += " AND n.fno = ?"
            params.append(fno)
        with self._open(now) as (connection, status, as_of):
            if connection is None:
                return SearchResult()
            if fno is not None:
                _map_name(connection, fno)
            total, hits = _hits(
                connection, where, params, limit,
                # 낱말이 그 가지에 많이 모인 것부터, 같으면 최근 것부터
                order=" + ".join([own] * len(words)) + " DESC, ",
                order_params=[p for pattern in patterns for p in (pattern,) * 2],
            )
            return SearchResult(status=status, as_of=as_of, total=total, hits=hits)

    def recent(self, now: datetime, days: int, fno: int | None, limit: int) -> RecentResult:
        """days=1이면 오늘(now의 시간대 달력) 0시부터. 지운 가지는 사본에 없어 나오지 않는다."""
        since = now.date() - timedelta(days=days - 1)
        where, params = "n.updated_at >= ?", [since.isoformat()]
        if fno is not None:
            where += " AND n.fno = ?"
            params.append(fno)  # type: ignore[arg-type]
        with self._open(now) as (connection, status, as_of):
            if connection is None:
                return RecentResult(since=since)
            if fno is not None:
                _map_name(connection, fno)
            total, hits = _hits(connection, where, params, limit)
            maps = connection.execute(
                "SELECT m.fno, m.name, COUNT(*) AS changed FROM web_node n JOIN web_map m ON m.fno = n.fno "
                f"WHERE {where} GROUP BY m.fno ORDER BY changed DESC, m.fno",
                params,
            ).fetchall()
            return RecentResult(
                status=status, as_of=as_of, since=since, total=total,
                maps=[MapChange(**dict(row)) for row in maps], hits=hits,
            )

    def outline(
        self, now: datetime, fno: int, guid: str | None, levels: int, limit: int
    ) -> Outline:
        """가지 하나(없으면 맵 맨 위)부터 아래로 levels 단계.

        한도에 걸리면 깊은 쪽부터 빠지도록 위 단계를 먼저 다 담는다. 돌려주는 순서는 맵에 보이는 순서다.
        """
        with self._open(now) as (connection, status, as_of):
            if connection is None:
                return Outline(fno=fno)
            name = _map_name(connection, fno)
            if guid is None:
                path, start = "", _children(connection, fno, "")
            else:
                row = connection.execute(
                    "SELECT * FROM web_node WHERE fno = ? AND guid = ?", (fno, guid)
                ).fetchone()
                if row is None:
                    raise NotFoundError("그 가지가 없습니다. 지웠거나 옮겼을 수 있습니다")
                path, start = row["path"], [row]
            kept: dict[str, list[OutlineNode]] = {}  # 부모 → 담은 가지
            by_guid: dict[str, OutlineNode] = {}
            count = chars = 0
            truncated = False
            queue = deque((row, 0) for row in start)
            while queue:
                row, depth = queue.popleft()
                size = len(row["title"]) + len(row["note"])
                # 첫 가지는 아무리 길어도 담는다. 아니면 긴 가지 하나를 영영 읽을 수 없다.
                if count and (count >= limit or chars + size > CHAR_BUDGET):
                    truncated = True
                    break
                children = _children(connection, fno, row["guid"])
                item = OutlineNode(
                    guid=row["guid"], depth=depth, title=row["title"], note=row["note"],
                    attached=bool(row["attached"]), updated_at=row["updated_at"],
                    hidden_children=len(children),
                )
                by_guid[item.guid] = item
                kept.setdefault("" if depth == 0 else row["parent"], []).append(item)
                if depth and row["parent"] in by_guid:
                    by_guid[row["parent"]].hidden_children -= 1
                count += 1
                chars += size
                if depth + 1 < levels:
                    queue.extend((child, depth + 1) for child in children)
            ordered: list[OutlineNode] = []
            stack = list(reversed(kept.get("", [])))
            while stack:
                item = stack.pop()
                ordered.append(item)
                stack.extend(reversed(kept.get(item.guid, [])))
            return Outline(
                status=status, as_of=as_of, fno=fno, map_name=name, path=path,
                truncated=truncated, nodes=ordered,
            )


def _escape(word: str) -> str:
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _map_name(connection: sqlite3.Connection, fno: int) -> str:
    row = connection.execute("SELECT name FROM web_map WHERE fno = ?", (fno,)).fetchone()
    if row is None:
        raise NotFoundError("그 번호의 맵이 없습니다")
    return str(row["name"])


def _children(connection: sqlite3.Connection, fno: int, parent: str) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM web_node WHERE fno = ? AND parent = ? ORDER BY seq, guid", (fno, parent)
    ).fetchall()


def _hits(
    connection: sqlite3.Connection,
    where: str,
    params: list[object] | list[str],
    limit: int,
    order: str = "",
    order_params: list[object] | None = None,
) -> tuple[int, list[Hit]]:
    source = f"FROM web_node n JOIN web_map m ON m.fno = n.fno WHERE {where}"
    total = connection.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
    rows = connection.execute(
        "SELECT n.fno, m.name AS map_name, n.guid, n.path, n.title, n.note, n.attached, n.created_at, "
        f"n.updated_at {source} ORDER BY {order}n.updated_at DESC, n.fno, n.guid LIMIT ?",
        [*params, *(order_params or []), limit],
    ).fetchall()
    hits: list[Hit] = []
    for row in rows:
        values = dict(row)
        cut = len(values["title"]) > LIST_TEXT_MAX or len(values["note"]) > LIST_TEXT_MAX
        values["title"] = values["title"][:LIST_TEXT_MAX]
        values["note"] = values["note"][:LIST_TEXT_MAX]
        hits.append(Hit(**values, cut=cut))
    return total, hits
