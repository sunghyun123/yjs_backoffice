from __future__ import annotations

import imaplib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email import policy
from email.header import decode_header
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from app.domain import MailAccountName, MailItem, MailSnapshot


logger = logging.getLogger(__name__)


def _is_excluded_sender(address: str, domains: tuple[str, ...]) -> bool:
    """보낸 사람 주소의 도메인이 제외 목록(또는 그 하위 도메인)에 속하는지."""
    if not domains or "@" not in address:
        return False
    domain = address.rsplit("@", 1)[1].strip().lower()
    return any(domain == d or domain.endswith("." + d) for d in domains)


@dataclass(frozen=True)
class MailAccount:
    name: MailAccountName
    host: str
    port: int
    username: str
    password: str
    mailbox_url: str


class ImapConnection(Protocol):
    def login(self, user: str, password: str): ...

    def select(self, mailbox: str = "INBOX", readonly: bool = False): ...

    def search(self, charset, *criteria): ...

    def fetch(self, message_set, message_parts): ...

    def logout(self): ...

    def list(self, directory: str = '""', pattern: str = "*"): ...

    def uid(self, command: str, *args): ...


ImapFactory = Callable[[str, int, int], ImapConnection]


def default_imap_factory(host: str, port: int, timeout: int) -> ImapConnection:
    return imaplib.IMAP4_SSL(host, port, timeout=timeout)


def decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for content, charset in decode_header(value):
        if isinstance(content, bytes):
            for encoding in (charset, "utf-8", "cp949"):
                if not encoding:
                    continue
                try:
                    parts.append(content.decode(encoding, errors="strict"))
                    break
                except (LookupError, UnicodeDecodeError):
                    continue
            else:
                parts.append(content.decode("utf-8", errors="replace"))
        else:
            parts.append(content)
    return "".join(parts).strip()


class MailCollector:
    def __init__(
        self,
        accounts: list[MailAccount],
        timezone: ZoneInfo,
        refresh_interval_sec: int,
        *,
        max_items_per_account: int = 10,
        timeout_seconds: int = 10,
        imap_factory: ImapFactory = default_imap_factory,
        excluded_sender_domains: Mapping[str, tuple[str, ...]] | None = None,
    ) -> None:
        self._accounts = accounts
        # 계정 이름 → 화면에서 뺄 보낸 사람 도메인. MailAccount에 두지 않은 이유: MailAccount는
        # AI 요약(mail_day)과 공유하는데, 이 필터는 화면 카드에만 적용하기로 했기 때문이다.
        self._excluded_sender_domains = dict(excluded_sender_domains or {})
        self._timezone = timezone
        self._refresh_interval_sec = refresh_interval_sec
        self._max_items_per_account = max_items_per_account
        self._timeout_seconds = timeout_seconds
        self._imap_factory = imap_factory
        self._date_parse_failures = 0

    @property
    def configured(self) -> bool:
        return bool(self._accounts)

    def collect(self) -> MailSnapshot:
        if not self._accounts:
            return MailSnapshot(refresh_interval_sec=self._refresh_interval_sec)

        fetched_at = datetime.now(self._timezone)
        self._date_parse_failures = 0
        unread_by_account: dict[str, int] = {}
        items: list[MailItem] = []
        failed_accounts: list[str] = []

        for account in self._accounts:
            try:
                count, account_items = self._collect_account(account)
                unread_by_account[account.name] = count
                items.extend(account_items)
            except (imaplib.IMAP4.error, OSError, ValueError):
                unread_by_account[account.name] = 0
                failed_accounts.append(account.name)

        items.sort(
            key=lambda item: item.at or datetime.min.replace(tzinfo=self._timezone),
            reverse=True,
        )
        error = (
            f"{len(failed_accounts)}개 메일 계정 갱신 실패"
            if failed_accounts
            else None
        )
        if self._date_parse_failures:
            logger.warning(
                "메일 날짜 헤더 %d건을 해석하지 못했습니다.",
                self._date_parse_failures,
            )
        return MailSnapshot(
            refresh_interval_sec=self._refresh_interval_sec,
            fetched_at=fetched_at,
            stale=bool(failed_accounts),
            error=error,
            unread_total=sum(unread_by_account.values()),
            unread_by_account=unread_by_account,
            items=items[: max(1, self._max_items_per_account * len(self._accounts))],
            excluded_sender_domains=sorted(
                {
                    domain
                    for account in self._accounts
                    for domain in self._excluded_sender_domains.get(account.name, ())
                }
            ),
        )

    def _collect_account(self, account: MailAccount) -> tuple[int, list[MailItem]]:
        connection = self._imap_factory(
            account.host,
            account.port,
            self._timeout_seconds,
        )
        try:
            status, _ = connection.login(account.username, account.password)
            if status != "OK":
                raise ValueError("IMAP 로그인 실패")
            status, _ = connection.select("INBOX", readonly=True)
            if status != "OK":
                raise ValueError("INBOX 선택 실패")
            excluded = self._excluded_sender_domains.get(account.name, ())
            # 1차: IMAP 서버 검색에서 제외한다. 안 읽은 수와 목록이 같은 검색 결과에서 나오므로
            # "숫자는 사내 메일을 세는데 목록은 뺐다" 같은 어긋남이 생길 수 없다.
            criteria = ["UNSEEN"]
            for domain in excluded:
                criteria += ["NOT", "FROM", f'"@{domain}"']
            status, data = connection.search(None, *criteria)
            if status != "OK":
                raise ValueError("안 읽은 메일 검색 실패")
            message_ids = data[0].split() if data and data[0] else []
            selected_ids = message_ids[-self._max_items_per_account :]
            items: list[MailItem] = []
            leaked = 0
            for message_id in reversed(selected_ids):
                item, sender_address = self._fetch_header(connection, message_id, account)
                # 2차: 서버가 NOT FROM을 무시하면 1차가 조용히 꺼진다. 받아온 주소를 정확히
                # 비교해 목록에서는 빼고, 그 사실을 로그로 남겨 서버 검색을 의심하게 만든다.
                if _is_excluded_sender(sender_address, excluded):
                    leaked += 1
                    continue
                items.append(item)
            if leaked:
                logger.warning(
                    "%s 계정: 서버 검색이 제외 도메인 메일 %d건을 거르지 않았습니다. "
                    "안 읽은 수가 실제보다 많을 수 있습니다.",
                    account.name,
                    leaked,
                )
            return len(message_ids), items
        finally:
            try:
                connection.logout()
            except (imaplib.IMAP4.error, OSError):
                pass

    def _fetch_header(
        self,
        connection: ImapConnection,
        message_id: bytes,
        account: MailAccount,
    ) -> tuple[MailItem, str]:
        status, data = connection.fetch(
            message_id,
            "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])",
        )
        if status != "OK":
            raise ValueError("메일 헤더 조회 실패")
        header_bytes = next(
            (
                part[1]
                for part in data
                if isinstance(part, tuple) and isinstance(part[1], bytes)
            ),
            None,
        )
        if header_bytes is None:
            raise ValueError("메일 헤더가 비어 있습니다")
        message = BytesParser(policy=policy.default).parsebytes(header_bytes)
        sender_header = decode_mime_header(message.get("From"))
        sender_name, sender_address = parseaddr(sender_header)
        sender = sender_name.strip() or sender_address.strip() or "발신자 없음"
        subject = decode_mime_header(message.get("Subject")) or "(제목 없음)"
        at = self._parse_date(message.get("Date"))
        return (
            MailItem(
                account=account.name,
                sender=sender,
                subject=subject,
                at=at,
                mailbox_url=account.mailbox_url,
            ),
            sender_address.strip(),
        )

    def _parse_date(self, value: str | None) -> datetime | None:
        if not value:
            self._date_parse_failures += 1
            return None
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            self._date_parse_failures += 1
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=self._timezone)
        return parsed.astimezone(self._timezone)
