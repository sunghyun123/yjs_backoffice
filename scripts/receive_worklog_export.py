r"""대시보드 서버(.76)에서 웹버전 서버가 ssh로 보낸 집계 JSON을 받아 파일 하나로 저장한다.

웹버전 서버 전용 키의 authorized_keys 줄에 forced command로 건다(2026-12-08 설치, `C:\ProgramData\ssh\administrators_authorized_keys` 2번째 줄):
  restrict,command="C:\apps\yjs_backoffice\.venv\Scripts\python.exe C:\apps\yjs_backoffice\scripts\receive_worklog_export.py" ssh-ed25519 AAAA... yjs-worklog@thinkwise-web
- 키를 가진 쪽이 무슨 명령을 보내든(SSH_ORIGINAL_COMMAND) 이 스크립트만 돈다. 인자는 받지 않는다.
- 하는 일은 표준 입력 → 크기·형식 검사 → 정해진 경로에 원자적 교체뿐이다. 다른 파일을 쓰거나 지우지 않는다.
- `restrict`는 포트 포워딩·pty·에이전트 전달을 모두 끈다.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TARGET = PROJECT_ROOT / "data" / "worklog" / "web_worklog.json"
MAX_BYTES = 20 * 1024 * 1024


def receive(data: bytes, target: Path = TARGET) -> None:
    if len(data) > MAX_BYTES:
        raise ValueError("너무 큽니다")
    payload = json.loads(data.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") not in (1, 2) or "generated_at" not in payload:
        raise ValueError("형식이 다릅니다")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_bytes(data)
    # 같은 폴더 안 교체라 원자적이다: 대시보드가 읽는 도중 반쪽 파일을 보지 않는다.
    os.replace(temp, target)


def main() -> int:
    try:
        receive(sys.stdin.buffer.read(MAX_BYTES + 1))
    except Exception as exc:
        print(f"거부: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
