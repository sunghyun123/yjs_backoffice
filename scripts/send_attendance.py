r"""개발 PC: `attendance_inbox\`에 넣은 다우오피스 근태 엑셀을 읽어 .76으로 보낸다(작업 스케줄러가 5분마다 실행).

사용자가 하는 일은 매일 아침 '어제 날짜' 엑셀을 이 폴더에 넣는 것뿐이다. 이 스크립트가
1) 폴더의 *.xlsx를 읽어 이름·직위·부서·출근·퇴근만 남긴다(GPS·IP·근로시간은 이 PC를 떠나지 않는다)
2) 조회기간이 KST 어제 또는 그 이전인지 검사한다 — 오늘 날짜는 하루가 끝나지 않은 기록이라 보내지 않는다
3) 가장 최근 날짜 하나를 근태 전용 제한 키로 .76에 보낸다(받는 쪽 `scripts/receive_attendance_export.py`)
4) 성공하면 보낸 파일과 그보다 오래된 파일을 **지운다**(좌표가 든 원본을 쌓아 두지 않는다)
5) 결과를 폴더의 `결과.txt`에 한 줄로 남긴다 — 이름은 적지 않고 날짜·인원 수만.

실패하면 엑셀을 지우지 않고 `결과.txt`에 사유를 적는다. 오늘 날짜 파일은 `보류_` 이름을 붙여 다음 날 자동으로 나가지 않게 한다.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.attendance import yesterday  # noqa: E402
from app.attendance_excel import parse_attendance_xlsx  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
DEFAULT_INBOX = PROJECT_ROOT / "attendance_inbox"
RESULT_FILE = "결과.txt"
HOLD_PREFIX = "보류_"
SETTLE_SECONDS = 10  # 막 복사 중인 파일은 다음 주기에 읽는다
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # pythonw로 돌 때 ssh 창이 번쩍이지 않게


def candidates(inbox: Path, now_ts: float) -> list[Path]:
    files = []
    for path in sorted(inbox.glob("*.xlsx")):
        # ~$로 시작하는 건 엑셀이 열어 둔 잠금 파일, 보류_는 이미 거른 오늘 날짜 파일.
        if path.name.startswith(("~$", HOLD_PREFIX)):
            continue
        if now_ts - path.stat().st_mtime < SETTLE_SECONDS:
            continue
        files.append(path)
    return files


def send_over_ssh(payload: dict, target: str, key: Path) -> str:
    ssh = shutil.which("ssh") or r"C:\Windows\System32\OpenSSH\ssh.exe"
    command = [
        ssh, "-i", str(key),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        # 처음 접속할 때 .76의 호스트 키를 기억하고, 이후 바뀌면 거부한다.
        "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10",
        target,
    ]
    done = subprocess.run(
        command, input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True, timeout=60, creationflags=NO_WINDOW,
    )
    out = done.stdout.decode("utf-8", "replace").strip()
    err = done.stderr.decode("utf-8", "replace").strip()
    if done.returncode != 0 or not out.startswith("ok "):
        raise RuntimeError(err.splitlines()[-1] if err else f"전송 실패(코드 {done.returncode})")
    return out


def run(inbox: Path, target: str, key: Path, now: datetime | None = None, sender=send_over_ssh) -> str:
    current = (now or datetime.now(KST)).astimezone(KST)
    limit = yesterday(current, KST)
    files = candidates(inbox, time.time())
    if not files:
        return ""
    problems: list[str] = []
    parsed: list[tuple[date, Path, dict]] = []
    for path in files:
        try:
            payload = parse_attendance_xlsx(path)
        except Exception as exc:
            problems.append(f"{path.name}: 읽지 못함 — {exc}")
            continue
        day = date.fromisoformat(payload["day"])
        if day > limit:
            path.rename(path.with_name(HOLD_PREFIX + path.name))
            problems.append(f"{path.name}: {day.isoformat()}는 어제 이후 날짜라 보내지 않음(보류_로 이름 바꿈). "
                            f"어제({limit.isoformat()}) 날짜로 다시 받아 넣어 주세요")
            continue
        parsed.append((day, path, payload))
    if parsed:
        parsed.sort(key=lambda item: item[0])
        day, path, payload = parsed[-1]
        try:
            reply = sender(payload, target, key)
        except Exception as exc:
            problems.append(f"{path.name}: .76 전송 실패 — {exc}")
        else:
            for _, old, _ in parsed:
                old.unlink()
            stamp = "" if day == limit else f" (어제 {limit.isoformat()} 아님)"
            problems.insert(0, f"전송 완료 {day.isoformat()}{stamp} · {len(payload['people'])}명 · 서버 응답 {reply}")
    line = f"[{current.strftime('%Y-%m-%d %H:%M')} KST] " + " / ".join(problems)
    (inbox / RESULT_FILE).write_text(line + "\n", encoding="utf-8-sig")
    return line


def main() -> int:
    parser = argparse.ArgumentParser(description="근태 엑셀을 .76 대시보드로 보낸다")
    parser.add_argument("--inbox", type=Path, default=DEFAULT_INBOX)
    parser.add_argument("--target", required=True, help="사용자@서버 (예: admin@192.168.0.76)")
    parser.add_argument("--key", type=Path, required=True, help="근태 전송 전용 개인 키")
    args = parser.parse_args()
    args.inbox.mkdir(parents=True, exist_ok=True)
    line = run(args.inbox, args.target, args.key)
    if line:
        print(line)
    return 1 if line and not line.split("] ", 1)[-1].startswith("전송 완료") else 0


if __name__ == "__main__":
    sys.exit(main())
