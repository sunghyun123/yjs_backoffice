import json

from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, Settings
from app.main import create_app
from app.shortcuts import MAX_SHORTCUTS, load_shortcuts


def test_committed_shortcuts_file_is_valid() -> None:
    snapshot = load_shortcuts(PROJECT_ROOT / "data" / "shortcuts.json")
    assert snapshot.status == "ok"
    assert snapshot.skipped == 0
    assert [item.title for item in snapshot.items] == ["현장 대시보드", "ERP", "다우오피스", "씽크와이즈 웹"]
    assert all(item.url.startswith("https://") for item in snapshot.items)


def test_missing_or_broken_file_is_an_error_not_an_empty_list(tmp_path) -> None:
    missing = load_shortcuts(tmp_path / "none.json")
    assert missing.status == "error" and missing.items == []

    broken = tmp_path / "broken.json"
    broken.write_text("[{", encoding="utf-8")
    assert load_shortcuts(broken).status == "error"

    not_list = tmp_path / "obj.json"
    not_list.write_text('{"title": "x"}', encoding="utf-8")
    assert load_shortcuts(not_list).status == "error"


def test_bad_rows_are_skipped_and_counted(tmp_path) -> None:
    path = tmp_path / "s.json"
    rows = [
        {"title": "ERP", "url": "https://erp.yjsboard.com"},
        {"title": "스크립트", "url": "javascript:alert(1)"},
        {"title": "", "url": "https://a.example"},
        {"title": "주소 없음"},
        "문자열",
        {"title": "  " + "가" * 30 + "  ", "url": " http://b.example/x "},
    ]
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8-sig")  # 메모장 BOM 저장도 읽는다
    snapshot = load_shortcuts(path)
    assert snapshot.status == "ok"
    assert [item.url for item in snapshot.items] == ["https://erp.yjsboard.com", "http://b.example/x"]
    assert len(snapshot.items[1].title) == 20
    assert snapshot.skipped == 4


def test_list_is_capped(tmp_path) -> None:
    path = tmp_path / "s.json"
    rows = [{"title": f"s{i}", "url": f"https://s{i}.example"} for i in range(MAX_SHORTCUTS + 3)]
    path.write_text(json.dumps(rows), encoding="utf-8")
    snapshot = load_shortcuts(path)
    assert len(snapshot.items) == MAX_SHORTCUTS
    assert snapshot.skipped == 3


def test_api_reads_file_on_every_request(tmp_path) -> None:
    path = tmp_path / "s.json"
    path.write_text('[{"title": "ERP", "url": "https://erp.yjsboard.com"}]', encoding="utf-8")
    settings = Settings(
        _env_file=None, app_demo_mode=True, app_trust_tailscale_headers=False,
        sqlite_path=":memory:", shortcuts_path=path,
    )
    with TestClient(create_app(settings)) as client:
        first = client.get("/api/shortcuts").json()
        path.write_text("[]", encoding="utf-8")
        second = client.get("/api/shortcuts").json()
    assert first["status"] == "ok" and first["items"][0]["title"] == "ERP"
    assert second == {"status": "ok", "items": [], "skipped": 0, "error": None}
