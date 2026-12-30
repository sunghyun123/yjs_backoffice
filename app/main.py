from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, RedirectResponse

from app.briefing import (
    BriefingGenerator,
    BriefingRuntime,
    BriefingSnapshot,
    ClaudeBriefingGenerator,
    DemoBriefingGenerator,
)
from app.attendance import AttendanceSnapshot, AttendanceSource, DemoAttendanceSource, GroupRules
from app.config import PROJECT_ROOT, Settings, get_settings
from app.domain import (
    DashboardSnapshot,
    GoogleWorkspaceSnapshot,
    MailDayResult,
    MailboxLink,
    ProjectMarkUpdate,
    StatusThresholds,
    TodoCreate,
    TodoItem,
)
from app.google_oauth import GoogleOAuthManager
from app.google_runtime import GoogleCollector, GoogleWorkspaceRuntime
from app.google_workspace import DemoGoogleWorkspaceCollector, GoogleWorkspaceCollector
from app.mail import MailAccount, MailCollector
from app.mail_day import MailDayReader
from app.news import (
    ClaudeNewsClassifier,
    DemoFeedFetcher,
    FeedFetcher,
    HttpFeedFetcher,
    KeywordNewsClassifier,
    NewsClassifier,
    NewsRuntime,
    NewsSnapshot,
)
from app.repository import DashboardRepository, ThinkWiseRepository
from app.runtime import DashboardRuntime
from app.security import install_security_middleware
from app.service import DashboardService, DemoRepository
from app.shortcuts import ShortcutsSnapshot, load_shortcuts
from app.state_store import DashboardStateStore
from app.today_plan import PlanSource, WebPlanSource, demo_plan
from app.web_map_query import (
    MapList,
    NotFoundError,
    Outline,
    RecentResult,
    SearchResult,
    WebMapReader,
)
from app.web_worklog import DemoWorklogSource, WebWorklogSource, WorklogSnapshot
from app.worklog_summary import (
    ClaudeSummaryGenerator,
    DemoSummaryGenerator,
    SummaryGenerator,
    WorklogSummaryRuntime,
)
from app.worklog_index import SQLiteWorkLogIndex


# v3 한 화면 구조(승인 목업 `경영대시보드_예시화면_v3.html`)의 서비스판. 이전 탭 구조 v2는 되돌릴 때 쓰도록 남겨 둔다.
FRONTEND_FILE = PROJECT_ROOT / "경영대시보드_화면.html"


def create_app(
    settings: Settings | None = None,
    repository: DashboardRepository | None = None,
    google_collector: GoogleCollector | None = None,
    google_oauth_manager: Any | None = None,
    mail_day_reader: MailDayReader | None = None,
    briefing_generator: BriefingGenerator | None = None,
    worklog_summary_generator: SummaryGenerator | None = None,
    news_fetcher: FeedFetcher | None = None,
    news_classifier: NewsClassifier | None = None,
) -> FastAPI:
    runtime_settings = settings or get_settings()
    runtime_repository = repository or _make_repository(runtime_settings)
    state_store = DashboardStateStore(
        runtime_settings.resolved_sqlite_path,
        runtime_settings.timezone,
    )
    service = DashboardService(
        runtime_repository,
        runtime_settings,
        state_store,
        _make_mail_collector(runtime_settings),
    )
    runtime = DashboardRuntime(service, runtime_repository, runtime_settings)
    day_reader = mail_day_reader or MailDayReader(
        _mail_accounts(runtime_settings),
        runtime_settings.timezone,
    )
    runtime_google_collector = google_collector or _make_google_collector(runtime_settings)
    google_runtime = GoogleWorkspaceRuntime(
        runtime_google_collector,
        refresh_interval_sec=runtime_settings.google_refresh_seconds,
        timezone=runtime_settings.timezone,
        eager_initial=runtime_settings.app_demo_mode,
    )
    briefing_runtime = BriefingRuntime(
        store=state_store,
        google_snapshot=google_runtime.snapshot,
        generator=briefing_generator or _make_briefing_generator(runtime_settings),
        timezone=runtime_settings.timezone,
        start_hour=runtime_settings.briefing_start_hour,
        plan_source=_make_plan_source(runtime_settings),
        plan_enabled=runtime_settings.briefing_plan_enabled,
    )
    worklog_source = _make_worklog_source(runtime_settings)
    attendance_source = _make_attendance_source(runtime_settings)
    summary_runtime = WorklogSummaryRuntime(
        store=state_store,
        worklog_snapshot=worklog_source.snapshot,
        generator=worklog_summary_generator or _make_summary_generator(runtime_settings),
        timezone=runtime_settings.timezone,
    )
    webmap_reader = WebMapReader(
        runtime_settings.resolved_webmap_db_path,
        runtime_settings.webmap_max_age_seconds,
    )
    news_runtime = NewsRuntime(
        fetcher=news_fetcher or _make_news_fetcher(runtime_settings),
        classifier=news_classifier or _make_news_classifier(runtime_settings),
        timezone=runtime_settings.timezone,
        refresh_interval_sec=runtime_settings.news_refresh_seconds,
    )
    oauth_manager = google_oauth_manager or GoogleOAuthManager(
        runtime_settings,
        service,
        PROJECT_ROOT / ".env",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.dashboard_runtime = runtime
        app.state.google_runtime = google_runtime
        await runtime.start()
        await google_runtime.start()
        await briefing_runtime.start()
        await summary_runtime.start()
        if runtime_settings.news_enabled:
            await news_runtime.start()
        try:
            yield
        finally:
            await news_runtime.stop()
            await summary_runtime.stop()
            await briefing_runtime.stop()
            await google_runtime.stop()
            await runtime.stop()

    app = FastAPI(
        title="YJ 경영 대시보드",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    install_security_middleware(app, runtime_settings)

    @app.get("/", include_in_schema=False)
    async def dashboard_page() -> FileResponse:
        return FileResponse(FRONTEND_FILE, media_type="text/html; charset=utf-8")

    @app.get("/api/dashboard", response_model=DashboardSnapshot)
    async def dashboard_data(request: Request) -> DashboardSnapshot:
        dashboard_runtime: DashboardRuntime = request.app.state.dashboard_runtime
        snapshot = dashboard_runtime.snapshot()
        snapshot.mail.mailboxes = [
            MailboxLink(account=account, url=url)
            for account, url in runtime_settings.mailbox_links
        ]
        return snapshot

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, object]:
        dashboard_runtime: DashboardRuntime = request.app.state.dashboard_runtime
        result = dashboard_runtime.health()
        result["google"] = google_runtime.health()
        briefing_state = briefing_runtime.snapshot()
        result["briefing"] = {"status": briefing_state.status, "calls": briefing_state.calls}
        result["worklog_summary"] = {"enabled": summary_runtime.enabled}
        news_state = news_runtime.snapshot()
        result["news"] = {"status": news_state.status, "ai": news_state.ai, "fetch_error": news_state.fetch_error}
        return result

    @app.get("/api/google", response_model=GoogleWorkspaceSnapshot)
    async def google_data() -> GoogleWorkspaceSnapshot:
        return google_runtime.snapshot()

    @app.get("/api/briefing", response_model=BriefingSnapshot)
    async def briefing() -> BriefingSnapshot:
        # 저장된 결과만 읽는다. AI 호출은 서버 루프(BriefingRuntime.tick)에서만 일어난다.
        return briefing_runtime.snapshot()

    @app.get("/api/worklog", response_model=WorklogSnapshot)
    def worklog() -> WorklogSnapshot:
        # 웹버전 서버가 보낸 집계 파일을 읽기만 한다(파일이 바뀔 때만 다시 계산).
        # 가지 제목은 응답에 싣지 않고(PersonWork.titles exclude), 저장된 AI 요약 한 줄만 붙인다.
        return summary_runtime.apply(worklog_source.snapshot())

    @app.get("/api/attendance", response_model=AttendanceSnapshot)
    def attendance() -> AttendanceSnapshot:
        # 개발 PC가 보낸 전날 근태 파일을 읽기만 한다. 볼 수 있는 사람 = 대시보드 허용 목록(대표이사, 인가 A안).
        return attendance_source.snapshot()

    @app.get("/api/news", response_model=NewsSnapshot)
    async def news() -> NewsSnapshot:
        # 쌓아 둔 목록만 읽는다. 피드 받기·AI 판정은 서버 루프(NewsRuntime.tick)에서만 일어난다.
        return news_runtime.snapshot()

    @app.get("/api/shortcuts", response_model=ShortcutsSnapshot)
    def shortcuts() -> ShortcutsSnapshot:
        # 설정 파일을 요청마다 읽는다(작은 파일). 파일만 고치면 재시작 없이 반영된다.
        return load_shortcuts(runtime_settings.resolved_shortcuts_path)

    @app.get("/api/mail/day", response_model=MailDayResult)
    def mail_day(days_ago: int = Query(default=1, ge=0, le=30)) -> MailDayResult:
        # async가 아닌 def: IMAP 조회가 길어져도 FastAPI가 별도 스레드에서 돌려 다른 요청을 막지 않는다.
        # '오늘'은 이 PC 시계의 순간을 설정 시간대(Asia/Seoul) 달력으로 읽어 정한다.
        today = datetime.now(runtime_settings.timezone).date()
        return day_reader.read_day(today - timedelta(days=days_ago))

    def webmap_now(request: Request) -> datetime:
        """맵 조회 문지기. 대시보드 허용 목록을 통과한 사람 중에서도 따로 허용한 계정만 지나간다."""
        if not runtime_settings.may_read_webmap(request.headers.get("Tailscale-User-Login", "")):
            raise HTTPException(status_code=403, detail="맵 조회가 허용되지 않은 계정입니다.")
        return datetime.now(runtime_settings.timezone)

    # 아래 넷은 async가 아닌 def: 사본 전체를 훑는 검색이 다른 요청을 막지 않게 별도 스레드에서 돈다.
    @app.get("/api/webmap/maps", response_model=MapList)
    def webmap_maps(now: datetime = Depends(webmap_now)) -> MapList:
        return webmap_reader.maps(now)

    @app.get("/api/webmap/search", response_model=SearchResult)
    def webmap_search(
        q: str = Query(min_length=1, max_length=100),
        fno: int | None = Query(default=None, ge=1),
        limit: int = Query(default=30, ge=1, le=100),
        now: datetime = Depends(webmap_now),
    ) -> SearchResult:
        try:
            return webmap_reader.search(now, q, fno, limit)
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/webmap/nodes", response_model=Outline)
    def webmap_nodes(
        fno: int = Query(ge=1),
        guid: str | None = Query(default=None, min_length=1, max_length=100),
        levels: int = Query(default=3, ge=1, le=20),
        limit: int = Query(default=300, ge=1, le=1000),
        now: datetime = Depends(webmap_now),
    ) -> Outline:
        try:
            return webmap_reader.outline(now, fno, guid, levels, limit)
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/webmap/recent", response_model=RecentResult)
    def webmap_recent(
        days: int = Query(default=1, ge=1, le=31),
        fno: int | None = Query(default=None, ge=1),
        limit: int = Query(default=50, ge=1, le=200),
        now: datetime = Depends(webmap_now),
    ) -> RecentResult:
        try:
            return webmap_reader.recent(now, days, fno, limit)
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/google/oauth/start", include_in_schema=False)
    async def google_oauth_start() -> RedirectResponse:
        if not oauth_manager.configured:
            raise HTTPException(status_code=503, detail="Google OAuth 설정이 필요합니다.")
        try:
            authorization_url = oauth_manager.authorization_url()
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Google OAuth 요청을 시작하지 못했습니다.",
            ) from exc
        return RedirectResponse(authorization_url, status_code=status.HTTP_302_FOUND)

    @app.get("/api/google/oauth/callback", include_in_schema=False)
    async def google_oauth_callback(
        state: str = "",
        code: str = "",
        error: str = "",
    ) -> RedirectResponse:
        if error:
            if not oauth_manager.discard_state(state):
                raise HTTPException(
                    status_code=400,
                    detail="유효하지 않거나 만료된 Google OAuth 요청입니다.",
                )
            return RedirectResponse(
                "/?google=denied#weekly",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        try:
            refresh_token = await asyncio.to_thread(oauth_manager.complete, state, code)
            await google_runtime.authorize(refresh_token)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail="Google 계정 연결을 완료하지 못했습니다.",
            ) from exc
        return RedirectResponse(
            "/?google=connected#weekly",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @app.get("/api/settings", response_model=StatusThresholds)
    async def dashboard_settings() -> StatusThresholds:
        return service.get_thresholds()

    @app.put("/api/settings", response_model=StatusThresholds)
    async def update_dashboard_settings(
        thresholds: StatusThresholds,
    ) -> StatusThresholds:
        service.set_thresholds(thresholds)
        await runtime.refresh_core()
        return service.get_thresholds()

    def require_project(hashfname: str) -> None:
        if not any(
            project.hashfname == hashfname for project in runtime.snapshot().projects
        ):
            raise HTTPException(status_code=404, detail="프로젝트를 찾을 수 없습니다.")

    @app.put(
        "/api/project/{hashfname}/mark",
        response_model=DashboardSnapshot,
    )
    async def update_project_mark(
        hashfname: str,
        payload: ProjectMarkUpdate,
    ) -> DashboardSnapshot:
        require_project(hashfname)
        service.set_mark(hashfname, payload.mark, payload.memo)
        await runtime.refresh_core()
        return runtime.snapshot()

    @app.delete(
        "/api/project/{hashfname}/mark",
        response_model=DashboardSnapshot,
    )
    async def delete_project_mark(hashfname: str) -> DashboardSnapshot:
        require_project(hashfname)
        service.delete_mark(hashfname)
        await runtime.refresh_core()
        return runtime.snapshot()

    @app.get("/api/todos", response_model=list[TodoItem])
    async def list_todos() -> list[TodoItem]:
        return service.list_todos()

    @app.post(
        "/api/todos",
        response_model=TodoItem,
        status_code=status.HTTP_201_CREATED,
    )
    async def add_todo(payload: TodoCreate) -> TodoItem:
        return service.add_todo(payload.text)

    @app.delete("/api/todos/{todo_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_todo(todo_id: int) -> Response:
        if not service.delete_todo(todo_id):
            raise HTTPException(status_code=404, detail="할 일을 찾을 수 없습니다.")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


def _make_repository(settings: Settings) -> DashboardRepository:
    if settings.app_demo_mode:
        return DemoRepository(settings)
    index_path = settings.resolved_thinkwise_index_path
    work_log_index = (
        SQLiteWorkLogIndex(
            index_path,
            settings.timezone,
            max_age_seconds=settings.thinkwise_index_max_age_seconds,
        )
        if index_path is not None
        else None
    )
    return ThinkWiseRepository(settings, work_log_index)


def _make_mail_collector(settings: Settings) -> MailCollector:
    return MailCollector(
        _mail_accounts(settings),
        settings.timezone,
        settings.mail_refresh_seconds,
        excluded_sender_domains={"daou": settings.daou_excluded_sender_domains},
    )


def _mail_accounts(settings: Settings) -> list[MailAccount]:
    accounts: list[MailAccount] = []
    candidates = (
        (
            "daou",
            settings.mail_daou_enabled,
            settings.mail_daou_host,
            settings.mail_daou_port,
            settings.mail_daou_user,
            settings.mail_daou_password.get_secret_value(),
            settings.mail_daou_url,
        ),
        (
            "gmail",
            settings.mail_gmail_enabled,
            settings.mail_gmail_host,
            settings.mail_gmail_port,
            settings.mail_gmail_user,
            settings.mail_gmail_password.get_secret_value(),
            settings.mail_gmail_url,
        ),
        (
            "gmail_work",
            settings.mail_gmail_work_enabled,
            settings.mail_gmail_work_host,
            settings.mail_gmail_work_port,
            settings.mail_gmail_work_user,
            settings.mail_gmail_work_password.get_secret_value(),
            settings.mail_gmail_work_url,
        ),
        (
            "naver",
            settings.mail_naver_enabled,
            settings.mail_naver_host,
            settings.mail_naver_port,
            settings.mail_naver_user,
            settings.mail_naver_password.get_secret_value(),
            settings.mail_naver_url,
        ),
        (
            "hanmail",
            settings.mail_hanmail_enabled,
            settings.mail_hanmail_host,
            settings.mail_hanmail_port,
            settings.mail_hanmail_user,
            settings.mail_hanmail_password.get_secret_value(),
            settings.mail_hanmail_url,
        ),
    )
    for name, enabled, host, port, username, password, mailbox_url in candidates:
        if enabled:
            accounts.append(
                MailAccount(name, host, port, username, password, mailbox_url)
            )
    return accounts


def _make_google_collector(settings: Settings) -> GoogleCollector:
    if settings.app_demo_mode:
        return DemoGoogleWorkspaceCollector(
            settings.timezone,
            settings.google_refresh_seconds,
        )
    return GoogleWorkspaceCollector(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        refresh_token=settings.google_refresh_token.get_secret_value(),
        timezone=settings.timezone,
        refresh_interval_sec=settings.google_refresh_seconds,
        configured=settings.google_enabled,
        shared_drive_id=settings.google_shared_drive_id,
    )


def _make_worklog_source(settings: Settings) -> WebWorklogSource | DemoWorklogSource:
    path = settings.resolved_worklog_export_path
    if path is None and settings.app_demo_mode:
        return DemoWorklogSource(settings.timezone, settings.worklog_excluded_members)
    return WebWorklogSource(
        path,
        settings.timezone,
        max_age_seconds=settings.worklog_max_age_seconds,
        exclude_member_nos=settings.worklog_excluded_members,
    )


def _make_plan_source(settings: Settings) -> PlanSource:
    path = settings.resolved_worklog_export_path
    if path is None and settings.app_demo_mode:
        return demo_plan
    return WebPlanSource(path, settings.timezone, max_age_seconds=settings.worklog_max_age_seconds)


def _make_attendance_source(settings: Settings) -> AttendanceSource | DemoAttendanceSource:
    path = settings.resolved_attendance_export_path
    if path is None and settings.app_demo_mode:
        return DemoAttendanceSource(settings.timezone)
    rules = GroupRules(
        field_depts=settings.attendance_field_dept_set,
        exclude_titles=settings.attendance_exclude_title_set,
        pin_last=settings.attendance_pin_last.strip(),
    )
    return AttendanceSource(path, settings.timezone, rules)


def _make_summary_generator(settings: Settings) -> SummaryGenerator | None:
    if settings.app_demo_mode:
        return DemoSummaryGenerator()
    if not settings.worklog_summary_ai_ready:
        return None
    return ClaudeSummaryGenerator(settings.anthropic_api_key.get_secret_value())


def _make_briefing_generator(settings: Settings) -> BriefingGenerator | None:
    if settings.app_demo_mode:
        return DemoBriefingGenerator()
    if not settings.briefing_ai_ready:
        return None
    return ClaudeBriefingGenerator(settings.anthropic_api_key.get_secret_value())


def _make_news_fetcher(settings: Settings) -> FeedFetcher:
    if settings.app_demo_mode:
        return DemoFeedFetcher(settings.timezone)
    return HttpFeedFetcher()


def _make_news_classifier(settings: Settings) -> NewsClassifier | None:
    if settings.app_demo_mode:
        return KeywordNewsClassifier()
    if not settings.news_ai_ready:
        return None
    return ClaudeNewsClassifier(settings.anthropic_api_key.get_secret_value())
