from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8080, ge=1, le=65535)
    app_demo_mode: bool = True
    app_timezone: str = "Asia/Seoul"
    app_trust_tailscale_headers: bool = False
    app_allowed_tailscale_users: str = ""
    # Backward compatibility for already-deployed single-user environments.
    app_allowed_tailscale_user: str = ""

    db_host: str = "127.0.0.1"
    db_port: int = Field(default=3306, ge=1, le=65535)
    db_user: str = ""
    db_password: SecretStr = SecretStr("")
    db_charset: str = "utf8"
    db_refresh_seconds: int = Field(default=60, ge=30, le=3600)
    work_log_refresh_seconds: int = Field(default=60, ge=60, le=3600)
    thinkwise_index_path: str = ""
    thinkwise_index_max_age_seconds: int = Field(default=180, ge=60, le=3600)

    sqlite_path: Path = Path("data/dashboard.db")
    # 상단 바로가기 목록. 요청마다 읽으므로 파일을 고치면 서버 재시작 없이 새로고침으로 반영된다.
    shortcuts_path: Path = Path("data/shortcuts.json")
    mail_refresh_seconds: int = Field(default=300, ge=60, le=3600)
    mail_daou_enabled: bool = False
    mail_daou_host: str = "imap.daouoffice.com"
    mail_daou_port: int = Field(default=993, ge=1, le=65535)
    mail_daou_user: str = ""
    mail_daou_password: SecretStr = SecretStr("")
    mail_daou_url: str = "#"
    # 화면의 안 읽은 메일 카드에서만 뺄 보낸 사람 도메인(쉼표 구분). 사내 메일은 대표이사가
    # 다우오피스 화면에서 직접 보므로 대시보드에는 외부 메일만 남긴다(2026-12-07 결정).
    # AI 요약(/api/mail/day)은 사내 보고 메일이 필요할 수 있어 이 값을 쓰지 않는다.
    mail_daou_exclude_sender_domains: str = "yec95.com"
    mail_gmail_enabled: bool = False
    mail_gmail_host: str = "imap.gmail.com"
    mail_gmail_port: int = Field(default=993, ge=1, le=65535)
    mail_gmail_user: str = ""
    mail_gmail_password: SecretStr = SecretStr("")
    mail_gmail_url: str = "https://mail.google.com/"
    mail_gmail_work_enabled: bool = False
    mail_gmail_work_host: str = "imap.gmail.com"
    mail_gmail_work_port: int = Field(default=993, ge=1, le=65535)
    mail_gmail_work_user: str = ""
    mail_gmail_work_password: SecretStr = SecretStr("")
    mail_gmail_work_url: str = "https://mail.google.com/"
    mail_naver_enabled: bool = False
    mail_naver_host: str = "imap.naver.com"
    mail_naver_port: int = Field(default=993, ge=1, le=65535)
    mail_naver_user: str = ""
    mail_naver_password: SecretStr = SecretStr("")
    mail_naver_url: str = "https://mail.naver.com/"
    mail_hanmail_enabled: bool = False
    mail_hanmail_host: str = "imap.daum.net"
    mail_hanmail_port: int = Field(default=993, ge=1, le=65535)
    mail_hanmail_user: str = ""
    mail_hanmail_password: SecretStr = SecretStr("")
    mail_hanmail_url: str = "https://mail.daum.net/"

    google_enabled: bool = False
    google_refresh_seconds: int = Field(default=60, ge=60, le=3600)
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_refresh_token: SecretStr = SecretStr("")
    google_redirect_uri: str = ""
    google_shared_drive_id: str = ""

    # AI 오늘 브리핑(요구 3). 대표이사 동의(2026-12-08): 오늘(KST) 일정의 '시각+제목'만 Anthropic으로 보낸다.
    # 키가 비어 있으면 AI를 부르지 않고 화면은 일정 목록으로 대신한다.
    briefing_ai_enabled: bool = True
    anthropic_api_key: SecretStr = SecretStr("")
    # 이 시각(KST) 전에는 만들지 않는다. 자정 직후에 하루 2회 중 1회를 써 버리지 않게 한다.
    briefing_start_hour: int = Field(default=6, ge=0, le=23)

    # 브리핑에 대표이사 맵의 '오늘 가지' 항목을 함께 쓴다(2026-12-16). 항목 제목이 Anthropic으로 나가므로
    # **대표이사 동의를 받은 뒤에만** 켠다. 웹버전 서버(.15)의 plan_map.txt도 있어야 자료가 온다(이중 잠금).
    briefing_plan_enabled: bool = False

    # 직원별 오늘 한 일(요구 5). 웹버전 서버(.15)가 내보낸 JSON 파일 경로(scripts/web_worklog_export.py).
    # 비어 있으면 카드는 '준비 중'. 대시보드 서버는 웹버전 DB에 직접 붙지 않는다(방화벽을 넓히지 않음).
    worklog_export_path: str = ""
    # 웹버전 서버가 10분마다 보내므로, 이보다 오래된 자료는 숫자 대신 '불러오지 못함'으로 보인다.
    worklog_max_age_seconds: int = Field(default=1800, ge=300, le=86400)
    # 직원별 한 일에서 뺄 회원 번호(사람 줄·'기록 없음' 둘 다). 2026-12-08 결정: 1(관리자)·2(어드민) — 개인이 아닌 계정.
    # 2026-12-18 대표이사 지시: 9(대표이사 본인)도 뺀다("AI 브리핑이 있고 본인이 잘 안다"). 명단(.15 roster.txt)에서
    # 빼지 않는 이유: 명단은 '어느 맵을 세나'도 정해서, 빼면 직원이 대표이사 맵에서 한 일까지 사라진다(12-17 실측 439행).
    worklog_exclude_member_nos: str = "1,2,9"
    # 직원별 AI 한 줄 요약(2026-12-08 결정). 명단 직원의 '가지 제목'만 Anthropic으로 보낸다(이름·맵 이름 안 보냄).
    # 브리핑과 같은 ANTHROPIC_API_KEY를 쓴다. 꺼져 있으면 화면은 규칙 문장(가지 N건 · 맵)으로 대신한다.
    worklog_summary_ai_enabled: bool = True

    # 전기신문 관련 뉴스(2026-12-10 대표이사 요청). 전체기사 RSS를 이 주기로 받고, 관련 여부는 AI가 고른다(B안).
    # AI로 나가는 것은 공개 기사 제목·요약 앞부분뿐. 키가 없거나 꺼져 있으면 키워드로 대신 고르고 화면에 표시한다.
    news_enabled: bool = True
    news_ai_enabled: bool = True
    news_refresh_seconds: int = Field(default=1800, ge=300, le=86400)

    # 직원 출퇴근(요구 6). 개발 PC가 보낸 '전날' 근태 JSON 경로(scripts/receive_attendance_export.py가 쓰는 파일).
    # 비어 있으면 카드는 '준비 중'. 볼 수 있는 사람은 대시보드 허용 목록 = 대표이사(2026-12-08 결정, 인가 A안).
    attendance_export_path: str = ""
    # 현장팀 탭으로 보낼 부서명(쉼표 구분). 그 밖의 부서는 사무실 탭.
    attendance_field_depts: str = ""
    # 목록에서 뺄 직위(쉼표 구분). 대표이사 본인은 보는 사람이라 뺀다.
    attendance_exclude_titles: str = "대표이사"
    # 목록 맨 아래에 고정할 직원 이름 1명(사용자 요청). 실명이므로 운영 .env에만 둔다.
    attendance_pin_last: str = ""

    # 씽크와이즈 맵 조회(Claude용). scripts/receive_web_map.py가 쓰는 사본을 읽는다.
    webmap_db_path: str = "data/webmap/webmap.db"
    # 전송은 10분마다다. 이보다 오래되면 답에 '오래됨'을 붙인다(내용은 그대로 준다).
    webmap_max_age_seconds: int = Field(default=1800, ge=300, le=86400)
    # 맵을 볼 수 있는 Tailscale 로그인(쉼표 구분). 대시보드 허용 목록과 따로 둔다: 대표이사 개인 맵까지 들어 있어
    # 대시보드를 보는 다른 계정에 저절로 열리면 안 된다. 비어 있으면 아무도 못 본다.
    webmap_allowed_tailscale_users: str = ""

    @field_validator("app_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @field_validator("worklog_exclude_member_nos")
    @classmethod
    def validate_member_numbers(cls, value: str) -> str:
        for raw in value.split(","):
            if raw.strip() and not raw.strip().isdigit():
                raise ValueError("WORKLOG_EXCLUDE_MEMBER_NOS는 쉼표로 구분한 회원 번호여야 합니다.")
        return value

    @field_validator("db_charset")
    @classmethod
    def enforce_legacy_utf8(cls, value: str) -> str:
        if value.lower() != "utf8":
            raise ValueError("씽크와이즈 DB 연결 문자셋은 utf8이어야 합니다.")
        return "utf8"

    @field_validator("app_host")
    @classmethod
    def enforce_loopback_binding(cls, value: str) -> str:
        if value.strip() != "127.0.0.1":
            raise ValueError("대시보드는 보안을 위해 127.0.0.1에만 바인딩해야 합니다.")
        return "127.0.0.1"

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        if self.app_trust_tailscale_headers and not self.allowed_tailscale_users:
            raise ValueError(
                "APP_TRUST_TAILSCALE_HEADERS=true이면 APP_ALLOWED_TAILSCALE_USERS가 필요합니다."
            )
        if not self.app_demo_mode:
            if not self.db_user.strip() or not self.db_password.get_secret_value():
                raise ValueError("실데이터 모드에는 DB_USER와 DB_PASSWORD가 필요합니다.")
        if self.app_env.strip().lower() == "production":
            if self.app_demo_mode:
                raise ValueError("운영 환경에서는 APP_DEMO_MODE=false여야 합니다.")
            if not self.app_trust_tailscale_headers:
                raise ValueError(
                    "운영 환경에서는 Tailscale 사용자 헤더 검증을 활성화해야 합니다."
                )
            if not self.thinkwise_index_path.strip():
                raise ValueError("운영 환경에서는 THINKWISE_INDEX_PATH가 필요합니다.")
        mail_accounts = (
            (
                "다우오피스",
                self.mail_daou_enabled,
                self.mail_daou_host,
                self.mail_daou_user,
                self.mail_daou_password,
                self.mail_daou_url,
            ),
            (
                "Gmail",
                self.mail_gmail_enabled,
                self.mail_gmail_host,
                self.mail_gmail_user,
                self.mail_gmail_password,
                self.mail_gmail_url,
            ),
            (
                "Gmail(회사)",
                self.mail_gmail_work_enabled,
                self.mail_gmail_work_host,
                self.mail_gmail_work_user,
                self.mail_gmail_work_password,
                self.mail_gmail_work_url,
            ),
            (
                "네이버",
                self.mail_naver_enabled,
                self.mail_naver_host,
                self.mail_naver_user,
                self.mail_naver_password,
                self.mail_naver_url,
            ),
            (
                "한메일",
                self.mail_hanmail_enabled,
                self.mail_hanmail_host,
                self.mail_hanmail_user,
                self.mail_hanmail_password,
                self.mail_hanmail_url,
            ),
        )
        if self.mail_daou_enabled and "@" not in self.mail_daou_user:
            raise ValueError("다우오피스 메일 사용자는 전체 메일 주소여야 합니다.")
        for label, enabled, host, user, password, mailbox_url in mail_accounts:
            if enabled and (
                not host.strip()
                or not user.strip()
                or not password.get_secret_value()
                or not mailbox_url.lower().startswith("https://")
            ):
                raise ValueError(
                    f"{label} 메일을 활성화하려면 호스트·사용자·비밀번호·HTTPS 웹메일 주소가 필요합니다."
                )
        if self.google_enabled:
            if (
                not self.google_client_id.strip()
                or not self.google_client_secret.get_secret_value()
                or not self.google_redirect_uri.strip()
            ):
                raise ValueError(
                    "Google 연동을 활성화하려면 Client ID·Client Secret·Redirect URI가 필요합니다."
                )
            redirect_uri = self.google_redirect_uri.strip().lower()
            if self.app_env.strip().lower() == "production":
                if not redirect_uri.startswith("https://"):
                    raise ValueError("운영 Google Redirect URI는 HTTPS여야 합니다.")
                if not self.google_shared_drive_id.strip():
                    raise ValueError(
                        "운영 Google 연동에는 GOOGLE_SHARED_DRIVE_ID가 필요합니다."
                    )
            elif not redirect_uri.startswith(
                ("http://127.0.0.1", "http://localhost", "https://")
            ):
                raise ValueError("개발 Google Redirect URI는 localhost HTTP 또는 HTTPS여야 합니다.")
        return self

    @property
    def allowed_tailscale_users(self) -> frozenset[str]:
        values: set[str] = set()
        for raw_value in (
            self.app_allowed_tailscale_users,
            self.app_allowed_tailscale_user,
        ):
            values.update(
                item.strip().lower()
                for item in raw_value.split(",")
                if item.strip()
            )
        return frozenset(values)

    @property
    def daou_excluded_sender_domains(self) -> tuple[str, ...]:
        domains = []
        for raw in self.mail_daou_exclude_sender_domains.split(","):
            domain = raw.strip().lstrip("@").lower()
            if domain and domain not in domains:
                domains.append(domain)
        return tuple(domains)

    @property
    def mailbox_links(self) -> tuple[tuple[str, str], ...]:
        """메일 서랍 바로가기 (계정, 웹메일 주소). 수집을 꺼 둔 계정도 페이지는 열 수 있어 함께 낸다.

        Gmail은 개인·회사 2계정이지만 버튼은 하나다 — 들어가서 프로필만 바꾸면 된다(2026-12-28 결정).
        """
        candidates = (
            ("daou", self.mail_daou_url),
            ("naver", self.mail_naver_url),
            ("hanmail", self.mail_hanmail_url),
            ("gmail", self.mail_gmail_url),
        )
        return tuple(
            (account, url.strip())
            for account, url in candidates
            if url.strip().lower().startswith("https://")
        )

    @property
    def worklog_excluded_members(self) -> frozenset[int]:
        return frozenset(int(raw) for raw in self.worklog_exclude_member_nos.split(",") if raw.strip())

    @property
    def resolved_worklog_export_path(self) -> Path | None:
        raw_path = self.worklog_export_path.strip()
        if not raw_path:
            return None
        path = Path(raw_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def resolved_attendance_export_path(self) -> Path | None:
        raw_path = self.attendance_export_path.strip()
        if not raw_path:
            return None
        path = Path(raw_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def resolved_webmap_db_path(self) -> Path:
        path = Path(self.webmap_db_path.strip())
        return path if path.is_absolute() else PROJECT_ROOT / path

    def may_read_webmap(self, login: str) -> bool:
        if not self.app_trust_tailscale_headers:
            return True  # 개발 PC. 운영(production)은 헤더 검증 없이는 기동하지 않는다
        allowed = {user.lower() for user in self._comma_set(self.webmap_allowed_tailscale_users)}
        return login.strip().lower() in allowed

    @staticmethod
    def _comma_set(raw: str) -> frozenset[str]:
        return frozenset(part.strip() for part in raw.split(",") if part.strip())

    @property
    def attendance_field_dept_set(self) -> frozenset[str]:
        return self._comma_set(self.attendance_field_depts)

    @property
    def attendance_exclude_title_set(self) -> frozenset[str]:
        return self._comma_set(self.attendance_exclude_titles)

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)

    @property
    def resolved_sqlite_path(self) -> Path:
        path = self.sqlite_path
        if str(path) == ":memory:":
            return path
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def resolved_shortcuts_path(self) -> Path:
        path = self.shortcuts_path
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def resolved_thinkwise_index_path(self) -> Path | None:
        raw_path = self.thinkwise_index_path.strip()
        if not raw_path:
            return None
        path = Path(raw_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def briefing_ai_ready(self) -> bool:
        return self.briefing_ai_enabled and bool(self.anthropic_api_key.get_secret_value())

    @property
    def worklog_summary_ai_ready(self) -> bool:
        return self.worklog_summary_ai_enabled and bool(self.anthropic_api_key.get_secret_value())

    @property
    def news_ai_ready(self) -> bool:
        return self.news_ai_enabled and bool(self.anthropic_api_key.get_secret_value())

    @property
    def google_authorized(self) -> bool:
        return self.google_enabled and bool(self.google_refresh_token.get_secret_value())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
