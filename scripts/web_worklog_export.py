#!/usr/bin/env python3
"""씽크와이즈 웹버전 서버(.15)에서 '오늘(KST) 가지 변경 메타데이터'를 JSON으로 내보낸다.

- 실행 위치: 웹버전 서버의 yjsops 계정. DB 접속은 `mariadb` CLI + `~/.my.cnf`(조회 전용 계정 yjs_ro).
  SELECT만 실행한다. 표준 라이브러리만 쓴다(서버에 패키지를 설치하지 않는다).
- 내보내는 것: 시각·편집자 번호·맵 번호·가지 식별자(해시)·버전·삭제 여부·"직전 버전과 제목이 다른가"(0/1),
  회원 번호·이름, 맵 이름. **가지 제목·본문은 SQL 안에서 비교만 하고 밖으로 내보내지 않는다**
  (기획서 v3 3.1 개인정보 — 본문 표시는 대표이사 결정 전).
- 누구 몫으로 셀지(작업자 판정)는 여기서 하지 않는다. 대시보드 레포 `app/web_worklog.py`가 테스트와 함께 한다.

사용(개발 PC에서 시험):  ssh tw-prod 'python3 -' < scripts/web_worklog_export.py > data/worklog/web_worklog.json
운영(2026-12-08 설치): yjsops crontab `*/10 * * * * $HOME/yjs_worklog/send.sh 2>>$HOME/yjs_worklog/cron.err`.
  send.sh = 이 파일(`~/yjs_worklog/`)의 표준 출력을 전송 전용 키(`~/.ssh/yjs_worklog_ed25519`)로 .76에 ssh로 보낸다.
  이 파일을 고치면 .15의 사본도 scp로 다시 올려야 한다(레포와 서버 사본은 자동으로 맞춰지지 않는다).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
SCHEMA = 1
MAX_ROWS = 200_000  # 하루 평소 6천~1만 행. 이보다 많으면 무언가 이상하니 잘린 결과 대신 실패로 알린다.


def run_sql(sql: str) -> list[list[str]]:
    # --batch: 탭 구분·첫 줄 머리글. --skip-column-names로 머리글 제거. 값 안의 탭·줄바꿈은 \t \n으로 바뀐다.
    completed = subprocess.run(
        ["mariadb", "thinkwise", "--batch", "--skip-column-names"],
        input=sql,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"mariadb 실패 (코드 {completed.returncode})")
    lines = completed.stdout.splitlines()
    return [line.split("\t") for line in lines if line]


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


def build(now: datetime) -> dict[str, object]:
    # 오늘 = KST 00:00 ~ 지금. DB의 CURDATE()/NOW()에 기대지 않고 이 스크립트가 KST로 정한 리터럴을 넘긴다.
    # (DB는 time_zone=SYSTEM(KST)이라 저장값이 KST 벽시계 시각이다 — 2026-12-08 확인)
    # his_reg_dttm 범위로 읽는다: indx(기본키) 순서는 시각 순서가 아니다(기획서 v3 3.1 조건 4).
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = day_start.strftime("%Y-%m-%d %H:%M:%S")
    end = (now + timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
    rows_sql = f"""
SELECT DATE_FORMAT(h.his_reg_dttm, '%Y-%m-%dT%H:%i:%s.%f'), IFNULL(h.editor, ''), h.Fno, IFNULL(h.guid, ''),
       h.history, IFNULL(h.del_yn, 'N'),
       CASE WHEN p.indx IS NULL THEN '' WHEN p.title <=> h.title THEN '0' ELSE '1' END
  FROM TB_Items_History h
  LEFT JOIN TB_Items_History p ON p.Fno = h.Fno AND p.guid = h.guid AND p.history = h.history - 1
 WHERE h.his_reg_dttm >= '{start}' AND h.his_reg_dttm < '{end}'
 LIMIT {MAX_ROWS + 1};
"""
    raw = run_sql(rows_sql)
    if len(raw) > MAX_ROWS:
        raise RuntimeError(f"오늘 행이 {MAX_ROWS}행을 넘었습니다")
    rows: list[list[object]] = []
    fnos: set[int] = set()
    for at, editor, fno, guid, history, del_yn, title_changed in raw:
        fnos.add(int(fno))
        rows.append([
            at[:23],
            int(editor) if editor else None,
            int(fno),
            # 가지 식별자는 같은 가지인지 가리는 데만 쓰므로 해시로 줄인다.
            hashlib.sha1(guid.encode("utf-8")).hexdigest()[:12],
            int(history),
            1 if del_yn == "Y" else 0,
            None if title_changed == "" else int(title_changed),
        ])
    # 회원은 번호·이름 두 칼럼만 읽는다(비밀번호·전화 칼럼 금지).
    members = [
        {"no": int(no), "name": unescape(name)}
        for no, name in run_sql("SELECT mb_no, mb_name FROM tb_member ORDER BY mb_no;")
    ]
    maps: dict[str, str] = {}
    if fnos:
        id_list = ",".join(str(f) for f in sorted(fnos))
        for fno, filename in run_sql(f"SELECT Fno, filename FROM TB_MapFiles WHERE Fno IN ({id_list});"):
            name = unescape(filename)
            maps[fno] = name[:-5] if name.lower().endswith(".twdx") else name
    return {
        "schema": SCHEMA,
        "source": "thinkwise-web",
        "generated_at": now.isoformat(timespec="seconds"),
        "day": day_start.date().isoformat(),
        "row_fields": ["at", "editor", "fno", "item", "version", "deleted", "title_changed"],
        "rows": rows,
        "members": members,
        "maps": maps,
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
            "day": now.date().isoformat(),
            "error": str(exc)[:200],
        }
        json.dump(payload, sys.stdout, ensure_ascii=False, separators=(",", ":"))
        return 1
    json.dump(payload, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
