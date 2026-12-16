#!/usr/bin/env python3
"""씽크와이즈 웹버전 서버(.15)에서 '어제(KST) 하루 가지 변경 메타데이터'를 JSON으로 내보낸다.

- **어제 기준 (2026-12-09 사용자 결정):** 직원마다 씽크와이즈를 적는 시간대가 달라(대표이사 퇴근 뒤에 몰아 적는 사람도
  있다) '오늘 지금까지'는 늦게 적는 사람을 계속 '일 안 한 사람'으로 보이게 한다. 그래서 출퇴근 카드처럼 **끝난 하루**
  (어제 KST 00:00 이상 ~ 오늘 00:00 미만)를 센다. 10분마다 같은 하루를 다시 보내므로 자정 뒤 첫 실행부터 하루 종일 같다.

- 실행 위치: 웹버전 서버의 yjsops 계정. DB 접속은 `mariadb` CLI + `~/.my.cnf`(조회 전용 계정 yjs_ro).
  SELECT만 실행한다. 표준 라이브러리만 쓴다(서버에 패키지를 설치하지 않는다).
- 내보내는 것: 시각·편집자 번호·맵 번호·가지 식별자(해시)·버전·삭제 여부·"직전 버전과 제목이 다른가"(0/1)·
  가지 제목(새 가지·제목 수정 행만), 명단 회원 번호·이름, 명단 맵 이름.
- **명단(roster) 거르기 (2026-12-08 결정):** 이 서버의 `~/yjs_worklog/roster.txt`(한 줄에 이름 하나, 레포에 없음 —
  레포가 공개라 실명을 넣지 않는다). **명단 이름으로 시작하는 맵**의 행만 내보내고, 나머지 맵(퇴사자·채용·기타)의 행은
  제목은 물론 행 자체가 이 서버 밖으로 나가지 않고 개수만 `excluded`로 알린다. 제목은 명단 직원의 행에만 붙인다.
  제목은 대시보드 서버가 직원별 한 줄 AI 요약에 쓴다(기획서 v3 결정 5, 사용자 결정 2026-12-08).
- **대표이사 맵의 오늘 가지(`plan`, 2026-12-16):** `~/yjs_worklog/plan_map.txt`에 맵 번호(Fno)가 적혀 있을 때만
  그 맵의 `M월 > … > D 요일` 가지 바로 아래 제목을 함께 내보낸다(AI 브리핑 재료).
  **그 아래 단계는 읽지 않는다** — 실측(2026-12-16)에서 인사 관련 내용이 나왔다. **파일이 없으면 조회도 전송도 하지 않는다**
  — 대표이사 동의 전에는 파일을 만들지 않는 것이 곧 '꺼짐'이다. 이 조회가 실패해도 직원별 집계는 그대로 나간다.
- 누구 몫으로 셀지(작업자 판정)는 여기서 하지 않는다. 대시보드 레포 `app/web_worklog.py`가 테스트와 함께 한다.

사용(개발 PC에서 시험):  ssh tw-prod 'python3 -' < scripts/web_worklog_export.py > data/worklog/web_worklog.json
운영(2026-12-08 설치): yjsops crontab `*/10 * * * * $HOME/yjs_worklog/send.sh 2>>$HOME/yjs_worklog/cron.err`.
  send.sh = 이 파일(`~/yjs_worklog/`)의 표준 출력을 전송 전용 키(`~/.ssh/yjs_worklog_ed25519`)로 .76에 ssh로 보낸다.
  이 파일을 고치면 .15의 사본도 scp로 다시 올려야 한다(레포와 서버 사본은 자동으로 맞춰지지 않는다).
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
SCHEMA = 2
ROSTER_PATH = Path(os.environ.get("WORKLOG_ROSTER_PATH") or Path.home() / "yjs_worklog" / "roster.txt")
PLAN_MAP_PATH = Path(os.environ.get("WORKLOG_PLAN_MAP_PATH") or Path.home() / "yjs_worklog" / "plan_map.txt")
TITLE_MAX = 120  # 요약 재료로 충분한 길이. 긴 붙여넣기 글이 통째로 나가지 않게 자른다.
MAX_ROWS = 200_000  # 하루 평소 6천~1만 행. 이보다 많으면 무언가 이상하니 잘린 결과 대신 실패로 알린다.


def run_sql(sql: str, columns: int) -> list[list[str]]:
    # --batch: 탭 구분·첫 줄 머리글. --skip-column-names로 머리글 제거. 값 안의 탭·줄바꿈은 \t \n으로 바뀐다.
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
    """mariadb --batch 출력을 행으로 나눈다.

    행 구분은 '\n' 하나뿐이다. --batch는 \n·\t·\\·\0만 바꿔 쓰고 \r 같은 다른 제어 문자는 값 안에 그대로 둔다.
    그래서 text=True(\r을 읽는 순간 \n으로 바꿈)나 splitlines()(\r·\x1c·\u2028 등에서도 자름)를 쓰면
    가지 제목에 그런 글자가 든 행이 두 조각이 된다(2026-12-08 .15 시험 실행에서 실제로 남).
    칸 수가 다른 행이 하나라도 있으면 조용히 버리지 않고 실패로 알린다(버리면 그 사람 건수가 모자라진다).
    """
    rows = [line.split("\t") for line in stdout.decode("utf-8", errors="replace").split("\n") if line]
    bad = sum(1 for row in rows if len(row) != columns)
    if bad:
        raise RuntimeError(f"칸 수가 {columns}개가 아닌 행 {bad}개")
    return rows


def unescape(value: str) -> str:
    if value == "NULL":
        return ""
    out, i = [], 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append({"t": "\t", "n": "\n", "\\": "\\", "0": ""}.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def read_roster(path: Path) -> list[str]:
    names: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if name and not name.startswith("#") and name not in names:
            names.append(name)
    if not names:
        # 명단이 비면 전부 '명단 밖'이 되어 0명처럼 보인다 → 0명이 아니라 실패로 알린다.
        raise RuntimeError("명단 파일이 비어 있습니다")
    return names


def roster_owner(map_name: str, roster: list[str]) -> str | None:
    """맵 이름이 명단의 누군가의 이름으로 시작하면 그 이름. 예: '김OO (26년하반기)', '고OO(일일업무_2026_03)'."""
    for name in roster:
        if map_name.startswith(name):
            return name
    return None


def filter_to_roster(
    raw: list[list[str]],
    members: dict[int, str],
    maps: dict[str, str],
    roster: list[str],
) -> tuple[list[list[object]], dict[str, int]]:
    """SQL 결과 행에서 명단 맵 행만 남긴다. 제목은 명단 직원의 셀 수 있는 행(새 가지·제목 수정)에만 붙인다."""
    roster_set = set(roster)
    rows: list[list[object]] = []
    excluded_maps: set[str] = set()
    excluded_rows = 0
    for at, editor, fno, guid, history, del_yn, title_changed, title in raw:
        editor_no = int(editor) if editor else None
        if roster_owner(maps.get(fno, ""), roster) is None:
            excluded_maps.add(fno)
            excluded_rows += 1
            continue
        # 명단 맵 안에서는 명단 밖 편집자의 행도 남긴다(제목 없이): 붙여넣기 사슬·대량 판정은 같은 순간·같은 사람의
        # 행 전체를 봐야 하므로, 여기서 빼면 남은 한 행이 '혼자 고친 가지'로 잘못 세질 수 있다.
        # 사람 목록은 대시보드가 명단으로 거른다.
        version = int(history)
        deleted = del_yn == "Y"
        changed = None if title_changed == "" else int(title_changed)
        in_roster = editor_no is not None and members.get(editor_no) in roster_set
        countable = in_roster and not deleted and (version == 0 or changed == 1)
        text = " ".join(unescape(title).split())[:TITLE_MAX] if countable else ""
        rows.append([
            at[:23],
            editor_no,
            int(fno),
            # 가지 식별자는 같은 가지인지 가리는 데만 쓰므로 해시로 줄인다.
            hashlib.sha1(guid.encode("utf-8")).hexdigest()[:12],
            version,
            1 if deleted else 0,
            changed,
            text,
        ])
    return rows, {"maps": len(excluded_maps), "rows": excluded_rows}


def plain_title(raw: str) -> str:
    """현재 상태 표(TB_Items)의 제목은 `<title>"…"</title>` 꼴이다. 이력 표는 글자만 있다 — 둘 다 받는다."""
    text = unescape(raw)
    match = re.fullmatch(r'\s*<title>"?(.*?)"?</title>\s*', text, re.DOTALL)
    return " ".join(html.unescape(match.group(1) if match else text).split())


def is_day_branch(titles: list[str], today: date) -> bool:
    """titles = [가지, 부모, 조부모]. '16 수'가 '12월' 아래(사이에 '3주차'가 있어도 됨)에 있으면 오늘 가지.

    맵에는 연도가 없지만 날짜와 요일이 둘 다 맞아야 하므로 작년 가지는 걸리지 않는다.
    """
    weekday = "월화수목금토일"[today.weekday()]
    if not re.fullmatch(rf"0?{today.day}\s*일?\s*\(?{weekday}(?:요일)?\)?", titles[0]):
        return False
    return any(re.fullmatch(rf"(?:{today.year}년\s*)?0?{today.month}월", title) for title in titles[1:])


def read_plan(now: datetime) -> dict[str, object] | None:
    """대표이사 맵의 오늘(KST) 가지 바로 아래 항목 제목만(그 아래 단계는 민감한 내용이 있어 읽지 않는다). 설정 파일이 없으면 None(꺼짐)."""
    if not PLAN_MAP_PATH.exists():
        return None
    today = now.astimezone(KST).date()
    try:
        fno = int(PLAN_MAP_PATH.read_text(encoding="utf-8").strip())
        candidates = run_sql(
            f"""
SELECT i.guid, IFNULL(i.title, ''), IFNULL(p.title, ''), IFNULL(g.title, '')
  FROM TB_Items i
  LEFT JOIN TB_Items p ON p.Fno = i.Fno AND p.guid = i.parent_guid
  LEFT JOIN TB_Items g ON g.Fno = i.Fno AND g.guid = p.parent_guid
 WHERE i.Fno = {fno} AND i.del_yn = 'N' AND CHAR_LENGTH(i.title) < 60
   AND i.title REGEXP '(^|[^0-9])0?{today.day}[^0-9]*[월화수목금토일]';
""",
            4,
        )
        days = [row[0] for row in candidates if is_day_branch([plain_title(t) for t in row[1:]], today)]
        items = [title[:TITLE_MAX] for title in read_child_titles(fno, days) if title]
        # day_branches 0 = 오늘 가지를 아직 안 만듦(정상일 수 있음). 조회 실패(error)와 구분된다.
        return {"day": today.isoformat(), "day_branches": len(days), "items": items}
    except Exception as exc:  # noqa: BLE001 - 이 실패가 직원별 집계까지 막으면 안 된다
        return {"day": today.isoformat(), "error": str(exc)[:200]}


def read_child_titles(fno: int, parents: list[str]) -> list[str]:
    """바로 아래 가지의 제목을 맵에 놓인 순서로."""
    if not parents:
        return []
    if not all(re.fullmatch(r"[0-9A-Za-z{}_-]+", guid) for guid in parents):
        raise RuntimeError("가지 식별자 형식이 다릅니다")
    id_list = ",".join(f"'{guid}'" for guid in parents)
    rows = run_sql(
        f"""
SELECT IFNULL(title, '') FROM TB_Items
 WHERE Fno = {fno} AND del_yn = 'N' AND parent_guid IN ({id_list}) ORDER BY parent_guid, sequence;
""",
        1,
    )
    return [plain_title(title) for (title,) in rows]


def target_window(now: datetime) -> tuple[datetime, datetime]:
    """센 하루 = 어제(KST) 00:00 이상 ~ 오늘(KST) 00:00 미만. now는 KST로 바꿔 달력을 읽는다(서버 시간대와 무관)."""
    today_start = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    # 날짜를 하루 빼고 자정을 다시 붙인다(서머타임 없는 KST라 24시간 빼기와 같지만 의도를 드러낸다).
    day_start = datetime.combine(today_start.date() - timedelta(days=1), datetime.min.time(), tzinfo=KST)
    return day_start, today_start


def build(now: datetime) -> dict[str, object]:
    # 어제 하루(KST). DB의 CURDATE()/NOW()에 기대지 않고 이 스크립트가 KST로 정한 리터럴을 넘긴다.
    # (DB는 time_zone=SYSTEM(KST)이라 저장값이 KST 벽시계 시각이다 — 2026-12-08 확인)
    # his_reg_dttm 범위로 읽는다: indx(기본키) 순서는 시각 순서가 아니다(기획서 v3 3.1 조건 4).
    roster = read_roster(ROSTER_PATH)
    day_start, day_end = target_window(now)
    start = day_start.strftime("%Y-%m-%d %H:%M:%S")
    end = day_end.strftime("%Y-%m-%d %H:%M:%S")
    rows_sql = f"""
SELECT DATE_FORMAT(h.his_reg_dttm, '%Y-%m-%dT%H:%i:%s.%f'), IFNULL(h.editor, ''), h.Fno, IFNULL(h.guid, ''),
       h.history, IFNULL(h.del_yn, 'N'),
       CASE WHEN p.indx IS NULL THEN '' WHEN p.title <=> h.title THEN '0' ELSE '1' END,
       IFNULL(h.title, '')
  FROM TB_Items_History h
  LEFT JOIN TB_Items_History p ON p.Fno = h.Fno AND p.guid = h.guid AND p.history = h.history - 1
 WHERE h.his_reg_dttm >= '{start}' AND h.his_reg_dttm < '{end}'
 LIMIT {MAX_ROWS + 1};
"""
    raw = run_sql(rows_sql, 8)
    if len(raw) > MAX_ROWS:
        raise RuntimeError(f"하루 행이 {MAX_ROWS}행을 넘었습니다")
    fnos = sorted({int(r[2]) for r in raw})
    # 회원은 번호·이름 두 칼럼만 읽는다(비밀번호·전화 칼럼 금지).
    members = {
        int(no): unescape(name)
        for no, name in run_sql("SELECT mb_no, mb_name FROM tb_member ORDER BY mb_no;", 2)
    }
    maps: dict[str, str] = {}
    if fnos:
        id_list = ",".join(str(f) for f in fnos)
        for fno, filename in run_sql(f"SELECT Fno, filename FROM TB_MapFiles WHERE Fno IN ({id_list});", 2):
            name = unescape(filename)
            maps[fno] = name[:-5] if name.lower().endswith(".twdx") else name
    rows, excluded = filter_to_roster(raw, members, maps, roster)
    kept_fnos = {str(r[2]) for r in rows}
    member_names = set(members.values())
    return {
        "schema": SCHEMA,
        "source": "thinkwise-web",
        "generated_at": now.isoformat(timespec="seconds"),
        "day": day_start.date().isoformat(),
        "row_fields": ["at", "editor", "fno", "item", "version", "deleted", "title_changed", "title"],
        "rows": rows,
        # 명단에 있는 회원만 내보낸다. 명단 이름이 회원 목록에 없으면(오타·개명) 따로 알린다.
        "members": [{"no": no, "name": name} for no, name in sorted(members.items()) if name in roster],
        "roster": roster,
        "roster_unmatched": [name for name in roster if name not in member_names],
        "maps": {fno: name for fno, name in maps.items() if fno in kept_fnos},
        "excluded": excluded,
    }


def main() -> int:
    now = datetime.now(KST)
    try:
        payload = build(now)
    except Exception as exc:  # 실패도 JSON으로 알린다: 받는 쪽이 '0건'과 '실패'를 가를 수 있게.
        payload = {
            "schema": SCHEMA,
            "source": "thinkwise-web",
            "generated_at": now.isoformat(timespec="seconds"),
            "day": target_window(now)[0].date().isoformat(),
            "error": str(exc)[:200],
        }
        json.dump(payload, sys.stdout, ensure_ascii=False, separators=(",", ":"))
        return 1
    plan = read_plan(now)
    if plan is not None:
        payload["plan"] = plan
    json.dump(payload, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
