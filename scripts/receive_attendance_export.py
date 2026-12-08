r"""대시보드 서버(.76)에서 개발 PC가 ssh로 보낸 근태 JSON(전날 출퇴근)을 받아 파일 하나로 저장한다.

근태 전송 전용 키의 authorized_keys 줄에 forced command로 건다(`C:\ProgramData\ssh\administrators_authorized_keys`):
  restrict,command="C:\apps\yjs_backoffice\.venv\Scripts\python.exe C:\apps\yjs_backoffice\scripts\receive_attendance_export.py" ssh-ed25519 AAAA... yjs-attendance@dev-pc
- 키를 가진 쪽이 무슨 명령을 보내든 이 스크립트만 돈다. 인자는 받지 않는다.
- 하는 일: 표준 입력 → 크기·형식 검사(알려진 칸만 남김) → 날짜 검사 → 받은 시각 기록 → 정해진 경로에 원자적 교체.
- 날짜 검사: KST 오늘이거나 그 이후 날짜는 거부한다(하루가 끝나지 않은 기록). 이미 받은 자료보다 이전 날짜도 거부한다
  (실수로 옛 파일을 넣어 새 자료를 덮어쓰지 않게). 같은 날짜는 다시 받는다(잘못 받은 파일 고치기).
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.attendance import MAX_BYTES, validate_payload, yesterday  # noqa: E402

TARGET = PROJECT_ROOT / "data" / "attendance" / "attendance.json"
KST = ZoneInfo("Asia/Seoul")


def receive(data: bytes, target: Path = TARGET, now: datetime | None = None) -> dict:
    if len(data) > MAX_BYTES:
        raise ValueError("너무 큽니다")
    payload = validate_payload(json.loads(data.decode("utf-8")))
    current = (now or datetime.now(KST)).astimezone(KST)
    day = date.fromisoformat(payload["day"])
    if day > yesterday(current, KST):
        raise ValueError("어제보다 늦은 날짜입니다(오늘 자료는 받지 않습니다)")
    if target.exists():
        try:
            stored = date.fromisoformat(json.loads(target.read_text(encoding="utf-8"))["day"])
        except Exception:
            stored = None  # 깨진 파일은 새 자료로 덮어쓴다
        if stored and day < stored:
            raise ValueError(f"이미 받은 자료({stored.isoformat()})보다 이전 날짜입니다")
    payload["received_at"] = current.isoformat(timespec="seconds")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    # 같은 폴더 안 교체라 원자적이다: 대시보드가 읽는 도중 반쪽 파일을 보지 않는다.
    os.replace(temp, target)
    return payload


def main() -> int:
    try:
        payload = receive(sys.stdin.buffer.read(MAX_BYTES + 1))
    except Exception as exc:
        print(f"거부: {exc}", file=sys.stderr)
        return 1
    # 보내는 쪽이 결과 줄에 쓸 수 있게 날짜와 인원 수만 돌려준다(이름은 돌려주지 않는다).
    print(f"ok {payload['day']} {len(payload['people'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
