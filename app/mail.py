from __future__ import annotations

import imaplib
import logging
import re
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

# 보낸 사람 헤더를 한 번에 읽는 메일 수. 명령 한 줄 길이를 서버 한도 안에 두려고 나눈다.
_FROM_FETCH_CHUNK = 100
_UID_IN_FETCH = re.compile(rb"\bUID (\d+)")
# 광고 메일 표시. 정보통신망법상 광고 메일은 제목 맨 앞에 "(광고)"를 붙인다(2026-12-09 사용자 요청:
# 제목에 "(광고)"가 들어가면 화면에서 뺀다). 괄호 안 공백 정도만 허용하고 "[광고]" 등 다른 모양은 보지 않는다.
_AD_SUBJECT = re.compile(r"\(\s*광고\s*\)")


def literal_parts_with_uid(data: list) -> list[tuple[bytes | None, bytes]]:
    """UID FETCH 응답에서 (UID, 내용 조각) 쌍을 뽑는다. UID를 못 찾으면 None.

    UID가 응답 어디에 붙는지는 서버마다 다르다(RFC 3501은 순서를 정하지 않음).
    다우·Gmail·한메일은 내용 앞(`1 (UID 5 BODY[...] {n}`)에, 네이버는 내용 뒤의
    별도 조각(`b' UID 5)'`)에 붙인다(2026-12-10 실측). 그래서 앞에서 못 찾으면 바로 다음
    조각에서 찾는다. 다음 조각이 다음 메일의 시작(tuple)이면 보지 않는다 — 남의 UID를 붙이지 않게.
    """
    results: list[tuple[bytes | None, bytes]] = []
    for index, part in enumerate(data):
        if not (isinstance(part, tuple) and isinstance(part[1], bytes)):
            continue
        match = _UID_IN_FETCH.search(part[0]) if isinstance(part[0], bytes) else None
        if match is None and index + 1 < len(data) and isinstance(data[index + 1], bytes):
            match = _UID_IN_FETCH.search(data[index + 1])
        results.append((match.group(1) if match else None, part[1]))
    return results


def is_ad_subject(subject: str) -> bool:
    return bool(_AD_SUBJECT.search(subject))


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

    def response(self, code: str): ...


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
        # 계정 이름 -> (UIDVALIDITY, {UID: 판정}). 판정 = "sender"(사내 발신) | "ad"(광고 제목) | None(보임).
        # 한 프로세스 안에서만 살아 재시작 후 첫 주기는 전부 읽는다.
        self._sender_verdicts: dict[str, tuple[bytes, dict[bytes, str | None]]] = {}
        self._ad_hidden = 0

    @property
    def configured(self) -> bool:
        return bool(self._accounts)

    def collect(self) -> MailSnapshot:
        if not self._accounts:
            return MailSnapshot(refresh_interval_sec=self._refresh_interval_sec)

        fetched_at = datetime.now(self._timezone)
        self._date_parse_failures = 0
        self._ad_hidden = 0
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
            excluded_ad_count=self._ad_hidden,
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
            # 모든 계정이 같은 길: 안 읽은 메일마다 보낸 사람·제목을 읽어 사내 발신·광고를 뺀다.
            message_ids, ad_count = self._unseen_without_excluded(connection, account.name, excluded)
            # 개수와 목록이 같은 집합(message_ids)에서 나오므로 둘이 어긋나지 않는다.
            selected_ids = message_ids[-self._max_items_per_account :]
            items = [
                self._fetch_header(connection, message_id, account, use_uid=True)
                for message_id in reversed(selected_ids)
            ]
            # 계정이 끝까지 성공했을 때만 더한다(실패한 계정의 광고 수가 화면 문구에 섞이지 않게).
            self._ad_hidden += ad_count
            return len(message_ids), items
        finally:
            try:
                connection.logout()
            except (imaplib.IMAP4.error, OSError):
                pass

    @staticmethod
    def _search(connection: ImapConnection, *criteria: str, use_uid: bool = False) -> list[bytes]:
        if use_uid:
            status, data = connection.uid("SEARCH", None, *criteria)
        else:
            status, data = connection.search(None, *criteria)
        if status != "OK":
            raise ValueError("안 읽은 메일 검색 실패")
        return data[0].split() if data and data[0] else []

    def _unseen_without_excluded(
        self,
        connection: ImapConnection,
        account_name: str,
        domains: tuple[str, ...],
    ) -> tuple[list[bytes], int]:
        """(안 읽은 메일 UID 중 사내 발신(제외 도메인)도 광고 제목도 아닌 것(오래된 순), 광고로 뺀 수)."""
        # 다우 IMAP 실측(2026-12-08, 안 읽은 931통): ① NOT FROM은 에러 없이 무시한다(결과 931통
        # 그대로). ② SEARCH가 주는 일반 번호는 '검색 결과 안의 순번'(1~931)이라 FETCH의 메일 번호와
        # 맞지 않는다 → 이 계정은 UID로만 검색·조회한다. 검색 조건이 서버마다 다르게 해석될 수 있어
        # 보낸 사람은 헤더를 직접 읽어 정확히 비교한다(하위 도메인 포함, 표시 이름은 보지 않음).
        # 헤더 읽기가 느리므로(931통에 약 36초) UID별 판정을 기억해 두고 새 메일만 읽는다.
        # 보낸 사람은 바뀌지 않으므로 기억이 낡지 않는다. 번호표 UID는 세션이 바뀌어도 유지되고,
        # 서버가 번호 체계를 새로 매기면(UIDVALIDITY 변경) 기억을 버린다.
        _, validity_data = connection.response("UIDVALIDITY")
        validity = validity_data[0] if validity_data and validity_data[0] else None
        cached_validity, verdicts = self._sender_verdicts.get(account_name, (None, {}))
        if validity is None or validity != cached_validity:
            verdicts = {}
        unseen = self._search(connection, "UNSEEN", use_uid=True)
        # 읽음 처리돼 목록에서 빠진 UID는 버려서 기억이 끝없이 커지지 않게 한다.
        verdicts = {uid: verdicts[uid] for uid in unseen if uid in verdicts}
        if validity is not None:
            self._sender_verdicts[account_name] = (validity, verdicts)
        unknown = [uid for uid in unseen if uid not in verdicts]
        for start in range(0, len(unknown), _FROM_FETCH_CHUNK):
            chunk = unknown[start : start + _FROM_FETCH_CHUNK]
            # BODY.PEEK: 헤더를 읽어도 읽음 표시가 남지 않는다(readonly SELECT와 이중 보호).
            status, data = connection.uid(
                "FETCH", b",".join(chunk), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])"
            )
            if status != "OK":
                raise ValueError("메일 보낸 사람 조회 실패")
            # 덩어리마다 바로 기억한다: 첫 주기가 중간에 실패해도 다음 주기는 이어서 읽는다.
            for uid, header in literal_parts_with_uid(data):
                if uid is None:
                    continue  # 판정 못 한 메일은 아래 missing 검사가 실패로 올린다
                message = BytesParser(policy=policy.default).parsebytes(header)
                _, address = parseaddr(decode_mime_header(message.get("From")))
                if _is_excluded_sender(address.strip(), domains):
                    verdict: str | None = "sender"
                elif is_ad_subject(decode_mime_header(message.get("Subject"))):
                    verdict = "ad"
                else:
                    verdict = None
                verdicts[uid] = verdict
        missing = sum(1 for uid in unseen if uid not in verdicts)
        if missing:
            # 응답에서 빠진 메일은 판정할 수 없다. 사내 메일이 섞일 수 있으니 실패로 알린다.
            raise ValueError(f"보낸 사람을 확인하지 못한 메일 {missing}건")
        ads = sum(1 for uid in unseen if verdicts[uid] == "ad")
        return [uid for uid in unseen if verdicts[uid] is None], ads

    def _fetch_header(
        self,
        connection: ImapConnection,
        message_id: bytes,
        account: MailAccount,
        *,
        use_uid: bool = False,
    ) -> MailItem:
        parts = "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
        if use_uid:
            status, data = connection.uid("FETCH", message_id, parts)
        else:
            status, data = connection.fetch(message_id, parts)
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
        return MailItem(
            account=account.name,
            sender=sender,
            subject=subject,
            at=at,
            mailbox_url=account.mailbox_url,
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
