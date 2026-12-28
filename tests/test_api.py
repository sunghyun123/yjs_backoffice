from datetime import datetime

from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.domain import GoogleWorkspaceSnapshot, MailSnapshot
from app.main import create_app


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_demo_mode": True,
        "app_trust_tailscale_headers": False,
        "db_refresh_seconds": 60,
        "work_log_refresh_seconds": 300,
        "mail_refresh_seconds": 300,
        "sqlite_path": ":memory:",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_module_uses_an_explicit_application_factory() -> None:
    assert callable(main_module.create_app)
    assert not hasattr(main_module, "app")


def test_dashboard_and_health_are_ready_in_demo_mode() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        dashboard = client.get("/api/dashboard")
        health = client.get("/api/health")
        google = client.get("/api/google")

    assert dashboard.status_code == 200
    assert dashboard.headers["cache-control"] == "no-store"
    assert dashboard.headers["x-content-type-options"] == "nosniff"
    assert dashboard.headers["x-frame-options"] == "DENY"
    assert dashboard.headers["referrer-policy"] == "no-referrer"
    assert dashboard.headers["content-security-policy"].startswith("default-src 'self'")
    assert "access-control-allow-origin" not in dashboard.headers
    assert "strict-transport-security" not in dashboard.headers
    payload = dashboard.json()
    assert payload["stale"] is False
    assert payload["kpi"]["online_now"] == 4
    assert payload["kpi"]["active_users_30d"] == 7
    assert payload["kpi"]["idle"] == 5
    assert len(payload["recent_edits"]) == 4
    assert payload["projects"][0]["creator"]
    assert "owner" not in payload["projects"][0]

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["demo_mode"] is True
    assert health.json()["google"]["status"] == "ok"
    assert google.status_code == 200
    assert google.json()["drive_scope"] == "shared"
    assert len(google.json()["events"]) == 2
    assert len(google.json()["files"]) == 2


def test_dashboard_page_serves_single_screen_layout() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    assert "access-control-allow-origin" not in response.headers
    text = response.text
    # v3 한 화면 구조: 탭 없음, 카드 + 상세 서랍, 준비 중 카드 3개
    # 페이지 탭(v2)은 없고, 출퇴근 카드 안의 사무실/현장팀 탭 하나만 있다.
    assert text.count('role="tablist"') == 1 and 'id="attTabs" role="tablist"' in text
    assert 'data-detail="calendar"' in text
    assert 'data-detail="mail"' in text
    assert 'data-detail="worklog"' in text
    assert 'id="drawer"' in text
    assert text.count("준비 중") >= 3
    # 기존 API를 그대로 쓴다
    for api in ("fetch('/api/dashboard'", "fetch('/api/google'", "fetch('/api/todos'", "fetch('/api/health'"):
        assert api in text
    assert "setInterval(loadDashboard, 60000)" in text
    # 밖에서 온 문자열은 textContent로만 출력
    assert "innerHTML" not in text
    # 실패는 0이 아니라 '불러오지 못함 · 마지막 성공'
    assert "'불러오지 못함'" in text
    assert "마지막 성공" in text
    # 오늘 = KST 달력으로 거른다(서버 dday를 쓰지 않음)
    assert "timeZone: KST" in text
    assert "T00:00:00+09:00" in text
    assert "eventOverlapsDay(event, todayKey)" in text
    # v2 기능은 서랍으로 옮겨 유지
    for marker in ('id="todoInput"', 'id="googleConnectLink"', 'id="mailboxLinks"'):
        assert marker in text
    # Drive는 2026-12-09 대표이사 요청으로 뺐다.
    assert 'id="driveList"' not in text
    # 직원별 한 일은 어제 하루, 서랍은 사람별 요약 한 줄만(시각 줄·세는 기준·명단 밖 흔적 없음).
    assert "직원별 오늘 한 일" not in text
    assert "어떻게 세나" not in text
    assert "sessionText" not in text
    # 프로젝트 현황은 2026-12-08 사용자 요청으로 화면에서 뺐다(서버 수집은 유지)
    for removed in ('id="projectsCard"', 'data-detail="projects"', 'id="thinkwiseUpdated"', 'renderProjects('):
        assert removed not in text
    assert "(mail.items || []).slice(0, 10)" in text


def test_mailbox_links_do_not_depend_on_collected_mail() -> None:
    app = create_app(
        make_settings(mail_daou_url="https://mail.example.test/app/mail/inbox")
    )
    with TestClient(app) as client:
        app.state.dashboard_runtime._snapshot.mail = MailSnapshot(  # noqa: SLF001
            stale=True, error="1개 메일 계정 갱신 실패"
        )
        mail = client.get("/api/dashboard").json()["mail"]

    assert mail["items"] == [] and mail["stale"] is True
    # 수집을 켠 계정이 없어도 나오고, Gmail은 2계정이지만 하나만 나온다.
    assert mail["mailboxes"] == [
        {"account": "daou", "url": "https://mail.example.test/app/mail/inbox"},
        {"account": "naver", "url": "https://mail.naver.com/"},
        {"account": "hanmail", "url": "https://mail.daum.net/"},
        {"account": "gmail", "url": "https://mail.google.com/"},
    ]


def test_mailbox_links_skip_non_https_urls() -> None:
    settings = make_settings(mail_daou_url="#", mail_naver_url="javascript:alert(1)")
    assert [account for account, _ in settings.mailbox_links] == ["hanmail", "gmail"]


def test_tailscale_identity_is_required_when_enabled() -> None:
    settings = make_settings(
        app_trust_tailscale_headers=True,
        app_allowed_tailscale_users="maintainer@example.test,ceo@example.test",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        denied = client.get("/api/dashboard")
        maintainer_allowed = client.get(
            "/api/dashboard",
            headers={"Tailscale-User-Login": "maintainer@example.test"},
        )
        ceo_allowed = client.get(
            "/api/dashboard",
            headers={"Tailscale-User-Login": "ceo@example.test"},
        )
        unknown_denied = client.get(
            "/api/dashboard",
            headers={"Tailscale-User-Login": "unknown@example.test"},
        )

    assert denied.status_code == 403
    assert maintainer_allowed.status_code == 200
    assert ceo_allowed.status_code == 200
    assert unknown_denied.status_code == 403
    assert denied.headers["cache-control"] == "no-store"
    assert denied.headers["x-content-type-options"] == "nosniff"
    assert denied.headers["x-frame-options"] == "DENY"
    assert denied.headers["referrer-policy"] == "no-referrer"
    assert denied.headers["content-security-policy"].startswith("default-src 'self'")
    assert denied.headers["strict-transport-security"] == "max-age=31536000"
    assert "access-control-allow-origin" not in denied.headers


def test_tailscale_protected_state_change_requires_same_origin() -> None:
    settings = make_settings(
        app_trust_tailscale_headers=True,
        app_allowed_tailscale_user="ceo@example.test",
    )
    app = create_app(settings)
    identity = {"Tailscale-User-Login": "ceo@example.test"}
    with TestClient(app) as client:
        missing_origin = client.put(
            "/api/project/demo-001/mark",
            json={"mark": "done"},
            headers=identity,
        )
        allowed = client.put(
            "/api/project/demo-001/mark",
            json={"mark": "done"},
            headers={**identity, "Origin": "http://testserver"},
        )
        allowed_through_tls_proxy = client.put(
            "/api/project/demo-001/mark",
            json={"mark": "done"},
            headers={
                **identity,
                "Host": "yj-dashboard.example.ts.net",
                "X-Forwarded-Host": "yj-dashboard.example.ts.net",
                "Origin": "https://yj-dashboard.example.ts.net",
            },
        )
        rejected_lookalike = client.put(
            "/api/project/demo-001/mark",
            json={"mark": "done"},
            headers={
                **identity,
                "Host": "yj-dashboard.example.ts.net",
                "Origin": "https://yj-dashboard.example.ts.net.evil.test",
            },
        )

    assert missing_origin.status_code == 403
    assert allowed.status_code == 200
    assert allowed_through_tls_proxy.status_code == 200
    assert rejected_lookalike.status_code == 403


def test_project_mark_and_settings_are_persisted_and_applied(tmp_path) -> None:
    settings = make_settings(sqlite_path=tmp_path / "dashboard.db")
    app = create_app(settings)
    with TestClient(app) as client:
        marked = client.put(
            "/api/project/demo-006/mark",
            json={"mark": "done", "memo": "대표 확인"},
        )
        updated_settings = client.put(
            "/api/settings",
            json={
                "active_days": 5,
                "idle_days": 10,
                "dormant_days": 20,
                "online_minutes": 30,
            },
        )
        dashboard = client.get("/api/dashboard")
        restored = client.delete("/api/project/demo-006/mark")

    assert marked.status_code == 200
    marked_project = next(
        item for item in marked.json()["projects"] if item["hashfname"] == "demo-006"
    )
    assert marked_project["mark"] == "done"
    assert marked_project["current_status"] == "done"
    assert updated_settings.status_code == 200
    assert updated_settings.json()["online_minutes"] == 30
    dashboard_project = next(
        item for item in dashboard.json()["projects"] if item["hashfname"] == "demo-006"
    )
    assert dashboard_project["auto_status"] == "dormant"
    restored_project = next(
        item for item in restored.json()["projects"] if item["hashfname"] == "demo-006"
    )
    assert restored_project["mark"] is None
    assert restored_project["current_status"] == "dormant"


def test_todos_are_shared_persisted_and_removed_on_completion(tmp_path) -> None:
    settings = make_settings(sqlite_path=tmp_path / "dashboard.db")
    first_app = create_app(settings)
    with TestClient(first_app) as client:
        created = client.post("/api/todos", json={"text": "  주간 보고 확인  "})
        listed = client.get("/api/todos")

    assert created.status_code == 201
    assert created.json()["text"] == "주간 보고 확인"
    todo_id = created.json()["id"]
    assert listed.json() == [created.json()]

    reopened_app = create_app(settings)
    with TestClient(reopened_app) as client:
        persisted = client.get("/api/todos")
        completed = client.delete(f"/api/todos/{todo_id}")
        empty = client.get("/api/todos")
        missing = client.delete(f"/api/todos/{todo_id}")

    assert persisted.json() == [created.json()]
    assert completed.status_code == 204
    assert completed.content == b""
    assert empty.json() == []
    assert missing.status_code == 404


def test_todo_input_is_validated() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        blank = client.post("/api/todos", json={"text": "   "})
        too_long = client.post("/api/todos", json={"text": "가" * 121})

    assert blank.status_code == 422
    assert too_long.status_code == 422


def test_todo_list_is_shared_by_all_allowed_tailscale_accounts() -> None:
    settings = make_settings(
        app_trust_tailscale_headers=True,
        app_allowed_tailscale_users="maintainer@example.test,ceo@example.test",
    )
    app = create_app(settings)
    maintainer = {
        "Tailscale-User-Login": "maintainer@example.test",
        "Origin": "http://testserver",
    }
    ceo = {"Tailscale-User-Login": "ceo@example.test"}
    with TestClient(app) as client:
        created = client.post(
            "/api/todos",
            json={"text": "공용 목록"},
            headers=maintainer,
        )
        listed = client.get("/api/todos", headers=ceo)

    assert created.status_code == 201
    assert listed.status_code == 200
    assert listed.json() == [created.json()]


def test_unknown_project_mark_is_rejected() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.put(
            "/api/project/not-found/mark",
            json={"mark": "done"},
        )

    assert response.status_code == 404


def test_state_changes_reject_cross_origin_requests() -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.put(
            "/api/project/demo-001/mark",
            json={"mark": "done"},
            headers={"Origin": "https://untrusted.example"},
        )

    assert response.status_code == 403


class GoogleCollectorStub:
    configured = True
    authorized = False

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def set_refresh_token(self, refresh_token: str) -> None:
        self.authorized = bool(refresh_token)

    def collect(self) -> GoogleWorkspaceSnapshot:
        return GoogleWorkspaceSnapshot(
            configured=True,
            authorized=self.authorized,
            fetched_at=datetime.now(self.settings.timezone),
        )


class GoogleOAuthManagerStub:
    configured = True

    def __init__(self) -> None:
        self.completed: tuple[str, str] | None = None
        self.discarded = ""

    def authorization_url(self) -> str:
        return "https://accounts.google.com/o/oauth2/auth?state=test-state"

    def complete(self, state: str, code: str) -> str:
        self.completed = (state, code)
        return "refresh-token"

    def discard_state(self, state: str) -> bool:
        self.discarded = state
        return state == "test-state"


def test_google_oauth_routes_connect_runtime_without_restart() -> None:
    settings = make_settings()
    collector = GoogleCollectorStub(settings)
    oauth = GoogleOAuthManagerStub()
    app = create_app(
        settings,
        google_collector=collector,
        google_oauth_manager=oauth,
    )

    with TestClient(app) as client:
        start = client.get("/api/google/oauth/start", follow_redirects=False)
        callback = client.get(
            "/api/google/oauth/callback?state=test-state&code=test-code",
            follow_redirects=False,
        )
        google = client.get("/api/google")

    assert start.status_code == 302
    assert start.headers["location"].startswith("https://accounts.google.com/")
    assert callback.status_code == 303
    assert callback.headers["location"] == "/?google=connected#weekly"
    assert oauth.completed == ("test-state", "test-code")
    assert google.json()["authorized"] is True


def test_google_oauth_start_is_unavailable_without_configuration() -> None:
    app = create_app(make_settings())

    with TestClient(app) as client:
        response = client.get("/api/google/oauth/start")

    assert response.status_code == 503
    assert response.json()["detail"] == "Google OAuth 설정이 필요합니다."


def test_google_oauth_denial_still_requires_valid_state() -> None:
    settings = make_settings()
    oauth = GoogleOAuthManagerStub()
    app = create_app(
        settings,
        google_collector=GoogleCollectorStub(settings),
        google_oauth_manager=oauth,
    )

    with TestClient(app) as client:
        invalid = client.get(
            "/api/google/oauth/callback?state=forged&error=access_denied",
            follow_redirects=False,
        )
        denied = client.get(
            "/api/google/oauth/callback?state=test-state&error=access_denied",
            follow_redirects=False,
        )

    assert invalid.status_code == 400
    assert denied.status_code == 303
    assert denied.headers["location"] == "/?google=denied#weekly"
