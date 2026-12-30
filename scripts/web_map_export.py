#!/usr/bin/env python3
"""씽크와이즈 웹버전 서버(.15)에서 대표이사가 열 수 있는 맵의 현재 내용을 대시보드 서버(.76)로 보낸다.

설계: `씽크와이즈MCP_설계.md` 4절. SELECT만 실행하고 표준 라이브러리만 쓴다(서버에 패키지를 설치하지 않는다).

- **바뀐 가지가 아니라 바뀐 맵을 통째로 보낸다.** 웹버전은 가지를 지우면 TB_Items에서 행을 없앤다(2026-12-30 실측:
  하루 272건 모두). 수정 시각으로 증분을 뜨면 지운 내용이 사본에 영원히 남는다.
- 순서: 목록(맵 번호·이름·지문)을 보냄 → 받는 쪽이 필요한 맵 번호를 답함 → 그 맵만 보냄.
  무엇을 보냈는지 여기에 기록하지 않는다. 사본이 지워지거나 전송이 끊겨도 다음 주기에 저절로 맞는다.
- 범위: 설정한 회원이 열 수 있고, 삭제되지 않고, 비밀번호가 없는 맵. 맵 번호로 더하고 빼는 것은 아래 설정 파일로 한다.
- 보내지 않는 것: 첨부파일(있는지만), 서식, 회원 정보, 비밀번호 관련 값.

설정(웹버전 서버에만 둔다. 레포가 공개라 값은 적지 않는다):
  ~/yjs_webmap/member_no.txt   범위를 정하는 회원 번호 하나
  ~/yjs_webmap/locked_ok.txt   비밀번호가 있어도 보낼 맵 번호(한 줄에 하나, 없으면 비밀번호 맵은 모두 뺀다)
  ~/yjs_webmap/exclude.txt     보내지 않을 맵 번호(한 줄에 하나)
  ~/yjs_webmap/target.txt      받는 쪽 ssh 주소(user@host)
  ~/.ssh/yjs_webmap_ed25519    전송 전용 키

사용: web_map_export.py sync                  운영(cron). ssh로 보낸다
      web_map_export.py manifest              목록을 표준 출력으로(gzip)
      web_map_export.py maps all | 10 20 ...  맵 내용을 표준 출력으로(gzip)
"""
from __future__ import annotations

import gzip
import html
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
SCHEMA = 1
HOME = Path.home()
MEMBER_PATH = HOME / "yjs_webmap" / "member_no.txt"
LOCKED_OK_PATH = HOME / "yjs_webmap" / "locked_ok.txt"
EXCLUDE_PATH = HOME / "yjs_webmap" / "exclude.txt"
TARGET_PATH = HOME / "yjs_webmap" / "target.txt"
KEY_PATH = HOME / ".ssh" / "yjs_webmap_ed25519"
# 한 번에 보내는 가지 수. 맵 하나가 이보다 커도 쪼개지 않는다(받는 쪽이 맵 단위로 교체한다).
BATCH_NODES = 50_000

Send = Callable[[bytes], bytes]


def run_sql(sql: str, columns: int) -> list[list[str]]:
    completed = subprocess.run(
        ["mariadb", "thinkwise", "--batch", "--skip-column-names"],
        input=sql.encode("utf-8"),
        capture_output=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"mariadb 실패 (코드 {completed.returncode})")
    return parse_batch(completed.stdout, columns)


def parse_batch(stdout: bytes, columns: int) -> list[list[str]]:
    """행 구분은 '\\n' 하나뿐이다. 제목에 \\r이 실제로 들어 있어 splitlines()를 쓰면 행이 쪼개진다.

    칸 수가 다른 행은 버리지 않고 실패로 알린다. 버리면 가지가 조용히 빠진다.
    """
    rows = [line.split("\t") for line in stdout.decode("utf-8", "replace").split("\n") if line]
    bad = sum(1 for row in rows if len(row) != columns)
    if bad:
        raise RuntimeError(f"칸 수가 {columns}개가 아닌 행 {bad}개")
    return rows


def unescape(value: str) -> str:
    table = {"t": "\t", "n": "\n", "0": ""}
    return re.sub(r"\\(.)", lambda m: table.get(m.group(1), m.group(1)), value, flags=re.DOTALL)


def tag_text(raw: str, tag: str) -> str:
    """`<title>"…"</title>`·`<plainnote>…</plainnote>`에서 글자만. 줄바꿈은 살린다(제목 안의 문단이다)."""
    text = unescape(raw)
    match = re.fullmatch(rf"\s*<{tag}>(.*?)</{tag}>\s*", text, re.DOTALL)
    if match:
        text = match.group(1)
        if tag == "title" and len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        text = html.unescape(text)
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def map_name(raw: str) -> str:
    name = unescape(raw)
    return name[:-5] if name.lower().endswith(".twdx") else name


def read_member_no(path: Path | None = None) -> int:
    raw = os.environ.get("WEBMAP_MEMBER_NO") or (path or MEMBER_PATH).read_text(encoding="utf-8")
    return int(raw.strip())


def read_map_numbers(path: Path) -> set[int]:
    """`#` 뒤는 설명. 숫자가 아닌 줄은 실패로 알린다: 넘기면 빼려던 맵이 조용히 나간다."""
    if not path.exists():
        return set()
    lines = (line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {int(line) for line in lines if line}


def build_manifest(member_no: int, now: datetime) -> dict[str, object]:
    found = run_sql(
        f"""
SELECT DISTINCT m.Fno, IFNULL(m.filename, ''), IFNULL(m.header_summary, '') LIKE '%pwSalt=%'
  FROM TB_MemberJoins j JOIN TB_MapFiles m ON m.Fno = j.Fno
 WHERE j.mb_no = {member_no} AND j.UseYN = 'Y' AND j.del_yn = 'N'
   AND m.del_yn = 'N'
 ORDER BY m.Fno;
""",
        3,
    )
    locked_ok, exclude = read_map_numbers(LOCKED_OK_PATH), read_map_numbers(EXCLUDE_PATH)
    maps = [
        (fno, name) for fno, name, locked in found
        if int(fno) not in exclude and (locked == "0" or int(fno) in locked_ok)
    ]
    if not maps:
        # 회원 번호가 틀렸거나 권한표가 바뀐 것이다. 0개로 보내면 받는 쪽 사본이 전부 지워진다.
        raise RuntimeError("보낼 맵이 없습니다")
    ids = ",".join(str(int(fno)) for fno, _ in maps)
    # 지문: 내보내는 칸이 하나라도 바뀌거나 행이 없어지면 달라진다.
    prints = {
        fno: (int(count), f"{count}:{crc}:{last}")
        for fno, count, crc, last in run_sql(
            f"""
SELECT Fno, COUNT(*),
       BIT_XOR(CRC32(CONCAT_WS('|', guid, IFNULL(parent_guid, ''), IFNULL(sequence, 0), IFNULL(title, ''),
                               IFNULL(plainnote, ''), IFNULL(attachments, '') LIKE '%<attachment %'))),
       IFNULL(MAX(update_dttm), '')
  FROM TB_Items WHERE del_yn = 'N' AND type = 'item' AND Fno IN ({ids}) GROUP BY Fno;
""",
            4,
        )
    }
    return {
        "schema": SCHEMA,
        "kind": "manifest",
        "generated_at": now.isoformat(timespec="seconds"),
        "maps": [
            {"fno": int(fno), "name": map_name(name), "print": prints.get(fno, (0, "0"))[1],
             "count": prints.get(fno, (0, "0"))[0]}
            for fno, name in maps
        ],
    }


def read_nodes(fno: int) -> list[list[object]]:
    rows = run_sql(
        f"""
SELECT guid, IFNULL(parent_guid, ''), IFNULL(sequence, 0), IFNULL(title, ''), IFNULL(plainnote, ''),
       IFNULL(attachments, '') LIKE '%<attachment %',
       IFNULL(DATE_FORMAT(reg_dttm, '%Y-%m-%dT%H:%i:%s'), ''),
       IFNULL(DATE_FORMAT(update_dttm, '%Y-%m-%dT%H:%i:%s'), '')
  FROM TB_Items WHERE Fno = {int(fno)} AND del_yn = 'N' AND type = 'item';
""",
        8,
    )
    return [
        [guid, parent, int(seq), tag_text(title, "title"), tag_text(note, "plainnote"),
         int(attached), created, updated]
        for guid, parent, seq, title, note, attached, created, updated in rows
    ]


def batches(
    entries: Iterable[dict[str, object]], limit: int = BATCH_NODES
) -> Iterator[list[dict[str, object]]]:
    """맵을 순서대로 읽어 묶는다. 묶음의 가지 수가 한도를 넘지 않게 자르되 맵은 쪼개지 않는다."""
    group: list[dict[str, object]] = []
    size = 0
    for entry in entries:
        count = int(entry["count"])  # type: ignore[call-overload]
        if group and size + count > limit:
            yield group
            group, size = [], 0
        group.append(entry)
        size += count
    if group:
        yield group


def maps_payload(entries: Iterable[dict[str, object]], now: datetime) -> dict[str, object]:
    # 지문은 목록을 만들 때의 값이다. 그 사이 맵이 바뀌었으면 다음 주기에 지문이 달라 다시 받는다.
    return {
        "schema": SCHEMA,
        "kind": "maps",
        "generated_at": now.isoformat(timespec="seconds"),
        "maps": [
            {"fno": e["fno"], "print": e["print"], "nodes": read_nodes(int(e["fno"]))}  # type: ignore[call-overload]
            for e in entries
        ],
    }


def pack(payload: dict[str, object]) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw, compresslevel=1)


def ssh_send(data: bytes) -> bytes:
    target = TARGET_PATH.read_text(encoding="utf-8").strip()
    completed = subprocess.run(
        ["ssh", "-i", str(KEY_PATH), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
         "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", target],
        input=data,
        capture_output=True,
        timeout=300,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()[:200]
        raise RuntimeError(f"전송 실패 (코드 {completed.returncode}): {detail}")
    return completed.stdout


def sync(send: Send, member_no: int, now: datetime) -> int:
    """보낸 맵 수를 돌려준다."""
    manifest = build_manifest(member_no, now)
    needed = set(json.loads(send(pack(manifest)))["needed"])
    entries = [e for e in manifest["maps"] if e["fno"] in needed]  # type: ignore[attr-defined]
    for group in batches(entries):
        send(pack(maps_payload(group, now)))
    return len(entries)


def main(argv: list[str]) -> int:
    now = datetime.now(KST)
    command = argv[0] if argv else ""
    if command not in {"sync", "manifest", "maps"}:
        print("사용: web_map_export.py sync | manifest | maps all|<맵 번호>...", file=sys.stderr)
        return 2
    try:
        member_no = read_member_no()
        if command == "sync":
            sync(ssh_send, member_no, now)
            return 0
        payload = build_manifest(member_no, now)
        if command == "maps":
            wanted = set(argv[1:])
            entries = [
                e for e in payload["maps"]  # type: ignore[attr-defined]
                if wanted == {"all"} or str(e["fno"]) in wanted
            ]
            payload = maps_payload(entries, now)
        sys.stdout.buffer.write(pack(payload))
        return 0
    except Exception as exc:  # noqa: BLE001 - cron에서 돈다: 이유를 한 줄로 남기고 다음 주기에 다시 한다
        message = f"{type(exc).__name__}: {exc}"[:200]
        print(f"{now:%Y-%m-%d %H:%M:%S} 실패 {message}", file=sys.stderr)
        if command == "sync":
            try:  # 받는 쪽에도 알려 '오래된 사본'의 이유가 남게 한다. 통신이 끊긴 것이면 이것도 실패한다.
                ssh_send(pack({"schema": SCHEMA, "kind": "error",
                               "generated_at": now.isoformat(timespec="seconds"), "error": message}))
            except Exception:  # noqa: BLE001
                pass
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
