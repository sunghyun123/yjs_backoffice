import base64
import re
import imaplib
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import Settings
from app.domain import MailSnapshot
from app.mail import MailAccount, MailCollector, decode_mime_header, literal_parts_with_uid
from app.service import DashboardService, DemoRepository
from app.state_store import DashboardStateStore


class FakeImap:
    def __init__(self, *, fail: bool = False, date_header: str | None = None) -> None:
        self.fail = fail
        self.date_header = date_header or "Mon, 18 Aug 2026 09:30:00 +0900"
        self.readonly = None
        self.fetch_parts: list[str] = []

    def login(self, user: str, password: str):
        if self.fail:
            raise imaplib.IMAP4.error("login failed")
        return "OK", [b"logged in"]

    def select(self, mailbox: str = "INBOX", readonly: bool = False):
        self.readonly = readonly
        return "OK", [b"2"]

    def search(self, charset, *criteria):
        return "OK", [b"1 2"]

    def fetch(self, message_set, message_parts):
        self.fetch_parts.append(message_parts)
        return "OK", [(b"header", self._header()), b")"]

    def _header(self) -> bytes:
        subject = "=?UTF-8?B?7YWM7Iqk7Yq4IOuplOydvA==?="
        return (
            f"From: Example Sender <sender@example.test>\r\n"
            f"Subject: {subject}\r\n"
            f"Date: {self.date_header}\r\n\r\n"
        ).encode()

    def response(self, code):
        return code, [b"1"]

    def uid(self, command, *args):
        # 모든 계정이 UID로 검색·조회한다(사내·광고 판정). 일반 메일함 흉내: UID 1, 2.
        if command == "SEARCH":
            return self.search(*args)
        message_set, parts = args
        self.fetch_parts.append(parts)
        data: list = []
        for uid in message_set.split(b","):
            data += [(b"1 (UID " + uid + b" BODY[...] {1}", self._header()), b")"]
        return "OK", data

    def logout(self):
        return "BYE", [b"logout"]


def test_mail_collector_preserves_unread_state_and_decodes_headers() -> None:
    fake = FakeImap()
    collector = MailCollector(
        [
            MailAccount(
                "daou",
                "imap.example.test",
                993,
                "user@example.test",
                "secret",
                "https://mail.example.test/",
            )
        ],
        ZoneInfo("Asia/Seoul"),
        300,
        imap_factory=lambda host, port, timeout: fake,
    )

    snapshot = collector.collect()

    assert fake.readonly is True
    assert all("BODY.PEEK" in parts for parts in fake.fetch_parts)
    assert snapshot.unread_total == 2
    assert snapshot.unread_by_account == {"daou": 2}
    assert snapshot.items[0].subject == "테스트 메일"
    assert snapshot.items[0].sender == "Example Sender"
    assert snapshot.items[0].at == datetime(2026, 8, 18, 9, 30, tzinfo=ZoneInfo("Asia/Seoul"))
    assert snapshot.stale is False


def test_mail_collector_keeps_other_accounts_when_one_fails() -> None:
    calls = 0

    def factory(host: str, port: int, timeout: int):
        nonlocal calls
        calls += 1
        return FakeImap(fail=calls == 1)

    collector = MailCollector(
        [
            MailAccount("daou", "a", 993, "u", "p", "#"),
            MailAccount("gmail", "b", 993, "u", "p", "#"),
        ],
        ZoneInfo("Asia/Seoul"),
        300,
        imap_factory=factory,
    )

    snapshot = collector.collect()

    assert snapshot.stale is True
    assert snapshot.error == "1개 메일 계정 갱신 실패"
    assert snapshot.unread_by_account == {"daou": 0, "gmail": 2}
    assert len(snapshot.items) == 2


def test_decode_mime_header_handles_plain_and_empty_values() -> None:
    assert decode_mime_header("plain subject") == "plain subject"
    assert decode_mime_header(None) == ""


def test_mail_collector_records_date_parse_failure_without_personal_data(
    caplog,
) -> None:
    fake = FakeImap(date_header="not-a-date")
    collector = MailCollector(
        [MailAccount("daou", "host", 993, "user", "password", "https://mail.test/")],
        ZoneInfo("Asia/Seoul"),
        300,
        imap_factory=lambda host, port, timeout: fake,
    )

    with caplog.at_level(logging.WARNING, logger="app.mail"):
        snapshot = collector.collect()

    assert all(item.at is None for item in snapshot.items)
    assert "메일 날짜 헤더 2건" in caplog.text
    assert "Example Sender" not in caplog.text
    assert "테스트 메일" not in caplog.text


def test_dashboard_service_uses_mail_collector_in_real_data_mode() -> None:
    settings = Settings(
        _env_file=None,
        app_demo_mode=False,
        db_user="readonly",
        db_password="secret",
        sqlite_path=":memory:",
    )
    store = DashboardStateStore(settings.resolved_sqlite_path, settings.timezone)

    class StubCollector:
        def collect(self) -> MailSnapshot:
            return MailSnapshot(unread_total=3, unread_by_account={"daou": 3})

    service = DashboardService(
        DemoRepository(settings),
        settings,
        store,
        StubCollector(),  # type: ignore[arg-type]
    )

    try:
        assert service.load_mail().unread_total == 3
    finally:
        service.close()


class SenderImap(FakeImap):
    """보낸 사람이 메일마다 다른 IMAP(UID 기준). 2026-12-08 운영 실측한 다우처럼
    검색의 FROM 판정은 믿을 수 없다고 보고, 수집기가 SEARCH에 FROM을 쓰지 않는지 기록한다."""

    def __init__(self, senders: dict[bytes, str], *, validity: bytes = b"7") -> None:
        super().__init__()
        self.senders = senders
        self.validity = validity
        self.drop_from_fetch: set[bytes] = set()  # 응답에서 빠뜨릴 UID(서버 오동작 흉내)
        self.searches: list[tuple] = []
        self.sender_fetches: list[bytes] = []
        self.subjects: dict[bytes, str] = {}

    def search(self, charset, *criteria):
        raise AssertionError("판정은 UID 검색만 써야 한다")

    def fetch(self, message_set, message_parts):
        raise AssertionError("판정은 UID 조회만 써야 한다")

    def response(self, code):
        return code, [self.validity]

    def uid(self, command, *args):
        if command == "SEARCH":
            self.searches.append(tuple(arg for arg in args if arg is not None))
            return "OK", [b" ".join(self.senders)]
        message_set, parts = args
        if "HEADER.FIELDS (FROM SUBJECT)" in parts:
            self.sender_fetches.append(message_set)
            data: list = []
            for seq, uid in enumerate(message_set.split(b","), start=1):
                if uid in self.drop_from_fetch:
                    continue
                subject = self.subjects.get(uid, "s")
                header = f"From: {self.senders[uid]}\r\nSubject: {subject}\r\n\r\n".encode()
                prefix = b"%d (UID %s BODY[HEADER.FIELDS (\"FROM\")] {%d}" % (seq, uid, len(header))
                data += [(prefix, header), b")"]
            return "OK", data
        header = (
            f"From: {self.senders[message_set]}\r\n"
            f"Subject: s\r\n"
            f"Date: {self.date_header}\r\n\r\n"
        ).encode()
        return "OK", [(b"1 (UID " + message_set + b" BODY[...] {1}", header), b")"]


def _daou_collector(fake: FakeImap, domains: tuple[str, ...]) -> MailCollector:
    return MailCollector(
        [MailAccount("daou", "h", 993, "ceo@yec95.com", "pw", "https://m.test/")],
        ZoneInfo("Asia/Seoul"),
        300,
        imap_factory=lambda host, port, timeout: fake,
        excluded_sender_domains={"daou": domains},
    )


def _mixed_senders() -> dict[bytes, str]:
    return {
        b"11": "Ext <a@partner.test>",
        b"12": "사내 <b@yec95.com>",
        b"13": "Sub <c@mail.yec95.com>",
        b"14": "Look <d@notyec95.com>",
        b"15": '"b@yec95.com" <e@partner.test>',
    }


def test_mail_collector_excludes_internal_mail_from_count_and_list() -> None:
    fake = SenderImap(_mixed_senders())

    snapshot = _daou_collector(fake, ("yec95.com",)).collect()

    # 서버 검색의 보낸 사람 판정(FROM·NOT FROM)을 쓰지 않는다.
    assert fake.searches == [("UNSEEN",)]
    # 주소의 도메인을 정확히 비교: 사내·하위 도메인만 빼고, 비슷한 도메인·표시 이름은 남긴다.
    # 개수와 목록이 같은 집합에서 나오므로 둘이 일치한다.
    assert snapshot.unread_by_account == {"daou": 3}
    assert [item.sender for item in snapshot.items] == ["b@yec95.com", "Look", "Ext"]
    assert snapshot.excluded_sender_domains == ["yec95.com"]
    assert fake.sender_fetches == [b"11,12,13,14,15"]


def test_mail_collector_reads_only_new_senders_on_next_cycle() -> None:
    fake = SenderImap(_mixed_senders())
    collector = _daou_collector(fake, ("yec95.com",))
    collector.collect()

    # 다음 주기: 11번은 읽음 처리돼 빠지고 사내 메일 16번이 새로 왔다.
    del fake.senders[b"11"]
    fake.senders[b"16"] = "사내2 <f@yec95.com>"
    snapshot = collector.collect()

    assert fake.sender_fetches[-1] == b"16"  # 아는 메일은 다시 읽지 않는다
    assert snapshot.unread_by_account == {"daou": 2}
    # 읽음 처리된 메일의 기억은 버린다(기억이 끝없이 커지지 않게).
    assert b"11" not in collector._sender_verdicts["daou"][1]


def test_mail_collector_forgets_senders_when_uidvalidity_changes() -> None:
    fake = SenderImap(_mixed_senders())
    collector = _daou_collector(fake, ("yec95.com",))
    collector.collect()

    # 서버가 번호 체계를 새로 매기면 같은 UID가 다른 메일일 수 있다 → 전부 다시 읽는다.
    fake.validity = b"8"
    fake.senders[b"12"] = "Now External <g@partner.test>"
    snapshot = collector.collect()

    assert fake.sender_fetches[-1] == b"11,12,13,14,15"
    assert snapshot.unread_by_account == {"daou": 4}


def test_mail_collector_fails_account_when_sender_cannot_be_checked() -> None:
    # 응답에서 빠진 메일은 사내인지 알 수 없다: 부분 개수를 내지 않고 계정 실패로 알린다.
    fake = SenderImap(_mixed_senders())
    fake.drop_from_fetch = {b"13"}

    snapshot = _daou_collector(fake, ("yec95.com",)).collect()

    assert snapshot.stale is True
    assert snapshot.unread_by_account == {"daou": 0}
    assert snapshot.items == []


def test_mail_collector_hides_ad_subjects_from_count_and_list_on_every_account() -> None:
    # 제외 도메인이 없는 계정(Gmail·네이버)도 제목의 "(광고)"로 뺀다. 개수·목록·광고 수가 같은 판정에서 나온다.
    fake = SenderImap(_mixed_senders())
    encoded = base64.b64encode("[안내] ( 광고 ) 쿠폰".encode()).decode()
    fake.subjects = {
        b"11": "(광고) 연말 특가",
        b"14": f"=?UTF-8?B?{encoded}?=",  # MIME 인코딩된 제목·괄호 안 공백
        b"15": "광고 문의 드립니다",  # 괄호 없는 '광고'는 업무 메일일 수 있어 남긴다
    }

    snapshot = _daou_collector(fake, ()).collect()

    assert snapshot.unread_by_account == {"daou": 3}
    assert [item.sender for item in snapshot.items] == ["b@yec95.com", "Sub", "사내"]
    assert snapshot.excluded_ad_count == 2
    assert snapshot.excluded_sender_domains == []


def test_mail_collector_counts_sender_exclusion_before_ad() -> None:
    # 사내 발신이면서 광고 제목인 메일은 사내로 센다(광고 수에 이중으로 안 들어간다).
    fake = SenderImap(_mixed_senders())
    fake.subjects = {b"12": "(광고) 사내 공지", b"11": "(광고) 외부"}

    snapshot = _daou_collector(fake, ("yec95.com",)).collect()

    assert snapshot.unread_by_account == {"daou": 2}
    assert snapshot.excluded_ad_count == 1


def test_ad_count_is_not_added_when_account_fails() -> None:
    fake = SenderImap(_mixed_senders())
    fake.subjects = {b"11": "(광고) 외부"}
    fake.drop_from_fetch = {b"13"}

    snapshot = _daou_collector(fake, ()).collect()

    assert snapshot.stale is True
    assert snapshot.excluded_ad_count == 0


def test_daou_excluded_sender_domains_are_normalized() -> None:
    settings = Settings(mail_daou_exclude_sender_domains=" @YEC95.com, ,yec95.com,b.test ")

    assert settings.daou_excluded_sender_domains == ("yec95.com", "b.test")
    assert Settings().daou_excluded_sender_domains == ("yec95.com",)


class NaverStyleImap(SenderImap):
    """네이버 실측(2026-12-10): UID를 헤더 내용 앞이 아니라 뒤의 별도 조각에 붙인다."""

    def uid(self, command, *args):
        status, data = super().uid(command, *args)
        if command == "SEARCH":
            return status, data
        moved: list = []
        for part in data:
            if isinstance(part, tuple):
                uid = re.search(rb"UID (\d+) ", part[0]).group(1)
                moved += [(re.sub(rb"UID \d+ ", b"", part[0]), part[1]), b" UID " + uid + b")"]
        return status, moved


def test_mail_collector_reads_uid_placed_after_header_literal() -> None:
    # 고치기 전에는 UID를 앞에서만 찾아 네이버 안 읽은 819통이 전부 '판정 못 함' → 계정 실패였다.
    fake = NaverStyleImap(_mixed_senders())

    snapshot = _daou_collector(fake, ("yec95.com",)).collect()

    assert snapshot.stale is False
    assert snapshot.unread_by_account == {"daou": 3}
    assert [item.sender for item in snapshot.items] == ["b@yec95.com", "Look", "Ext"]


def test_trailing_uid_is_never_borrowed_from_the_next_message() -> None:
    # 앞에도 뒤에도 UID가 없는 메일은 다음 메일의 UID를 빌려 오지 않고 None으로 남는다(→ 계정 실패).
    data = [
        (b"1 (BODY[HEADER] {1}", b"a"),
        (b"2 (UID 7 BODY[HEADER] {1}", b"b"),
        b")",
        (b"3 (BODY[HEADER] {1}", b"c"),
        b" UID 9)",
    ]
    assert literal_parts_with_uid(data) == [(None, b"a"), (b"7", b"b"), (b"9", b"c")]
