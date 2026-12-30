r"""대시보드 서버(.76)에서 웹버전 서버가 ssh로 보낸 맵 자료를 받아 읽기용 사본에 넣는다.

전송 전용 키의 authorized_keys 줄에 forced command로 건다(`receive_worklog_export.py`와 같은 방식, 키는 따로):
  restrict,command="C:\apps\yjs_backoffice\.venv\Scripts\python.exe C:\apps\yjs_backoffice\scripts\receive_web_map.py" ssh-ed25519 AAAA...
- 키를 가진 쪽이 무슨 명령을 보내든 이 스크립트만 돈다. 인자는 받지 않는다.
- 하는 일은 표준 입력 → 크기·형식 검사 → `data/webmap/webmap.db` 갱신뿐이다. 목록을 받으면 필요한 맵 번호만 답한다.
"""
from __future__ import annotations

import io
import gzip
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.web_map_store import RejectedError, WebMapStore  # noqa: E402

TARGET = PROJECT_ROOT / "data" / "webmap" / "webmap.db"
MAX_PACKED = 64 * 1024 * 1024
MAX_RAW = 256 * 1024 * 1024


def unpack(data: bytes) -> dict[str, object]:
    if len(data) > MAX_PACKED:
        raise RejectedError("너무 큽니다")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        raw = stream.read(MAX_RAW + 1)
    if len(raw) > MAX_RAW:
        raise RejectedError("풀었을 때 너무 큽니다")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        raise RejectedError("형식이 다릅니다")
    return payload


def receive(data: bytes, store: WebMapStore, now: datetime) -> dict[str, object]:
    at = now.isoformat(timespec="seconds")
    try:
        payload = unpack(data)
        kind = payload.get("kind")
        if kind == "manifest":
            return {"needed": store.apply_manifest(payload["maps"], str(payload["generated_at"]))}
        if kind == "maps":
            store.replace_maps(payload["maps"], at)
            return {"ok": True}
        if kind == "error":
            store.record_error(f"보내는 쪽: {payload.get('error', '')}", at)
            return {"ok": True}
        raise RejectedError("종류를 알 수 없습니다")
    except Exception as exc:
        store.record_error(f"받는 쪽: {type(exc).__name__}: {exc}", at)
        raise


def main() -> int:
    try:
        now = datetime.now(ZoneInfo("Asia/Seoul"))
        answer = receive(sys.stdin.buffer.read(MAX_PACKED + 1), WebMapStore(TARGET), now)
    except Exception as exc:  # noqa: BLE001
        # ASCII로만 답한다: Windows 콘솔 인코딩(cp949)으로 나가면 보낸 쪽 로그에서 깨진다.
        print(f"rejected: {ascii(str(exc))[:300]}", file=sys.stderr)
        return 1
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
