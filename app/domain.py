from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


AutomaticStatus = Literal["active", "slowing", "idle", "dormant"]
ManualStatus = Literal["running", "done", "hold"]
CurrentStatus = Literal["active", "slowing", "idle", "dormant", "running", "done", "hold"]


class StatusThresholds(BaseModel):
    active_days: int = Field(default=7, ge=0)
    idle_days: int = Field(default=14, ge=1)
    dormant_days: int = Field(default=30, ge=2)
    online_minutes: int = Field(default=15, ge=1, le=1440)

    def model_post_init(self, __context: object) -> None:
        if not self.active_days < self.idle_days < self.dormant_days:
            raise ValueError("상태 기준일은 active < idle < dormant 순서여야 합니다.")


class ProjectMarkUpdate(BaseModel):
    mark: ManualStatus
    memo: str = Field(default="", max_length=500)


class TodoCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=120)


class TodoItem(BaseModel):
    id: int = Field(ge=1)
    text: str
    created_at: datetime


class GoogleCalendarEvent(BaseModel):
    id: str
    title: str
    starts_at: datetime | None = None
    start_date: date | None = None
    ends_at: datetime | None = None
    end_date: date | None = None
    all_day: bool = False
    dday: int


class GoogleDriveFile(BaseModel):
    id: str
    name: str
    mime_type: str
    kind: str
    modified_at: datetime
    open_url: str


class GoogleWorkspaceSnapshot(BaseModel):
    configured: bool = False
    authorized: bool = False
    drive_scope: Literal["personal", "shared"] = "personal"
    refresh_interval_sec: int = 300
    fetched_at: datetime | None = None
    stale: bool = False
    error: str | None = None
    week_start: date | None = None
    week_end: date | None = None
    events: list[GoogleCalendarEvent] = Field(default_factory=list)
    files: list[GoogleDriveFile] = Field(default_factory=list)


class Project(BaseModel):
    model_config = ConfigDict(extra="ignore")

    hashfname: str
    title: str
    creator: str | None = None
    members: int = 0
    tree_cnt: int = 0
    last_touch: datetime
    idle_days: int = Field(ge=0)
    auto_status: AutomaticStatus
    mark: ManualStatus | None = None
    current_status: CurrentStatus


class IdleProject(BaseModel):
    hashfname: str
    title: str
    creator: str | None = None
    members: int = 0
    last_touch: datetime
    idle_days: int = Field(ge=0)


class RecentEdit(BaseModel):
    at: datetime
    who: str
    gubun: Literal["ADD", "EDIT", "DEL", "MOVE", "PASTE", "LINK"]
    detail: str
    project: str | None = None


class OnlineUser(BaseModel):
    user_id: str
    name: str
    project: str | None = None
    at: datetime


MailAccountName = Literal["daou", "gmail", "gmail_work", "naver", "hanmail"]


class MailItem(BaseModel):
    account: MailAccountName
    sender: str
    subject: str
    at: datetime | None = None
    mailbox_url: str


class MailboxLink(BaseModel):
    account: MailAccountName
    url: str


class MailSnapshot(BaseModel):
    refresh_interval_sec: int = 300
    fetched_at: datetime | None = None
    stale: bool = False
    error: str | None = None
    unread_total: int = 0
    unread_by_account: dict[str, int] = Field(default_factory=dict)
    items: list[MailItem] = Field(default_factory=list)
    # 실제로 적용한 보낸 사람 제외 도메인. 화면이 "사내 메일 제외"를 이 값으로 밝혀,
    # 다우 화면의 안 읽은 수와 다른 이유를 사용자가 알 수 있게 한다.
    excluded_sender_domains: list[str] = Field(default_factory=list)
    # 제목에 "(광고)"가 있어 뺀 안 읽은 메일 수(전 계정 합). 사내 제외와 같은 이유로 화면에 밝힌다.
    excluded_ad_count: int = 0
    # 메일 서랍의 받은편지함 바로가기. 수집 결과가 아니라 설정에서 오며 /api/dashboard가 응답할 때 채운다
    # (안 읽은 메일이 0통이거나 수집에 실패해도 바로가기는 남아야 한다).
    mailboxes: list[MailboxLink] = Field(default_factory=list)


class MailMessage(BaseModel):
    account: MailAccountName
    folder: str = "INBOX"
    message_id: str | None = None
    sender: str
    sender_address: str = ""
    subject: str
    received_at: datetime
    body: str = ""
    body_truncated: bool = False


class MailAccountDayStatus(BaseModel):
    account: MailAccountName
    ok: bool
    count: int = 0
    # 하루 상한을 넘겨 일부만 담았는지. 잘린 결과가 전부인 것처럼 보이지 않게 한다.
    truncated: bool = False


class MailDayResult(BaseModel):
    date: date
    timezone: str
    window_start: datetime
    window_end: datetime
    fetched_at: datetime
    configured: bool = False
    accounts: list[MailAccountDayStatus] = Field(default_factory=list)
    messages: list[MailMessage] = Field(default_factory=list)


class DashboardKpi(BaseModel):
    online_now: int = 0
    active_users_30d: int = 0
    active: int = 0
    slowing: int = 0
    idle: int = 0
    dormant: int = 0
    running: int = 0
    done: int = 0
    hold: int = 0
    total_projects: int = 0


class DashboardSnapshot(BaseModel):
    generated_at: datetime
    stale: bool = False
    error: str | None = None
    kpi: DashboardKpi = Field(default_factory=DashboardKpi)
    idle_projects: list[IdleProject] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    recent_edits: list[RecentEdit] = Field(default_factory=list)
    online_users: list[OnlineUser] = Field(default_factory=list)
    mail: MailSnapshot = Field(default_factory=MailSnapshot)


def classify_project(idle_days: int, thresholds: StatusThresholds) -> AutomaticStatus:
    if idle_days <= thresholds.active_days:
        return "active"
    if idle_days < thresholds.idle_days:
        return "slowing"
    if idle_days < thresholds.dormant_days:
        return "idle"
    return "dormant"


def current_status(auto_status: AutomaticStatus, mark: ManualStatus | None) -> CurrentStatus:
    return mark or auto_status


def calculate_kpi(
    projects: list[Project], online_users: list[OnlineUser], active_users_30d: int
) -> DashboardKpi:
    counts: dict[str, int] = {
        "active": 0,
        "slowing": 0,
        "idle": 0,
        "dormant": 0,
        "running": 0,
        "done": 0,
        "hold": 0,
    }
    for project in projects:
        counts[project.current_status] += 1
    return DashboardKpi(
        online_now=len(online_users),
        active_users_30d=active_users_30d,
        total_projects=len(projects),
        **counts,
    )


def idle_project_list(projects: list[Project]) -> list[IdleProject]:
    idle = [
        IdleProject(
            hashfname=project.hashfname,
            title=project.title,
            creator=project.creator,
            members=project.members,
            last_touch=project.last_touch,
            idle_days=project.idle_days,
        )
        for project in projects
        if project.current_status == "idle"
    ]
    return sorted(idle, key=lambda item: item.idle_days, reverse=True)
