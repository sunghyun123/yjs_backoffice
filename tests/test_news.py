from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.news import (
    MAX_DAILY_CALLS,
    NewsRuntime,
    outbound_lines,
    parse_feed,
)


KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 10, 14, 0, tzinfo=KST)


def feed(*items: tuple[str, str, str], description: str = "") -> bytes:
    body = "".join(
        f"<item><title>{t}</title><link>{link}</link><pubDate>{when}</pubDate>"
        f"<description>{description}</description></item>"
        for t, link, when in items
    )
    return f"<rss><channel>{body}</channel></rss>".encode("utf-8")


def link(n: int) -> str:
    return f"https://www.electimes.com/news/articleView.html?idxno={n}"


class StaticFetcher:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.fail = False

    def fetch(self) -> bytes:
        if self.fail:
            raise ConnectionError("down")
        return self.data


class FakeClassifier:
    """relevant 번호는 '한전', 나머지는 '무관'. omit 번호는 답에서 뺀다(모델이 빠뜨린 경우)."""

    def __init__(self, relevant: set[int] | None = None, omit: set[int] | None = None) -> None:
        self.relevant = relevant or set()
        self.omit = omit or set()
        self.calls: list[list[str]] = []
        self.fail = False

    def classify(self, lines: list[str]) -> dict[int, str]:
        self.calls.append(lines)
        if self.fail:
            raise RuntimeError("api down")
        return {
            n: ("한전" if n in self.relevant else "무관")
            for n in range(len(lines)) if n not in self.omit
        }


def runtime(fetcher, classifier, now=NOW) -> NewsRuntime:
    return NewsRuntime(fetcher=fetcher, classifier=classifier, timezone=KST, clock=lambda: now)


def test_naive_pub_date_is_read_as_kst_not_server_zone() -> None:
    [article] = parse_feed(feed(("한전 배전", link(1), "2026-12-10 08:40:35")), KST)
    assert article.published_at == datetime(2026, 12, 10, 8, 40, 35, tzinfo=KST)
    assert article.published_at.utcoffset() == timedelta(hours=9)


def test_links_outside_electimes_are_dropped_and_http_becomes_https() -> None:
    articles = parse_feed(
        feed(
            ("악성", "javascript:alert(1)", "2026-12-10 08:00:00"),
            ("남의 사이트", "https://evil.example/x", "2026-12-10 08:00:00"),
            ("정상", "http://www.electimes.com/news/articleView.html?idxno=9", "2026-12-10 08:00:00"),
        ),
        KST,
    )
    assert [a.link for a in articles] == ["https://www.electimes.com/news/articleView.html?idxno=9"]


def test_ai_picks_only_what_it_judged_relevant() -> None:
    data = feed(
        ("계통 접속권 입찰 우선 구상", link(1), "2026-12-10 09:43:00"),
        ("산재 사각지대…지중해 사업", link(2), "2026-12-10 13:00:00"),
    )
    classifier = FakeClassifier({0})  # 최신순으로 보내므로 0 = 지중해 기사(13:00)
    rt = runtime(StaticFetcher(data), classifier)
    rt.tick()
    snap = rt.snapshot()
    assert snap.ai == "ok" and snap.unjudged == 0
    assert [i.link for i in snap.items] == [link(2)]
    assert snap.items[0].picked_by == "ai"
    assert snap.items[0].category == "한전"


def test_article_missing_from_ai_answer_stays_unknown_not_irrelevant() -> None:
    data = feed(
        ("한전 배전 예산", link(1), "2026-12-10 09:00:00"),
        ("전기차 신차", link(2), "2026-12-10 10:00:00"),
    )
    classifier = FakeClassifier(omit={1})  # 최신순 1 = 한전 기사를 답에서 빠뜨림
    rt = runtime(StaticFetcher(data), classifier)
    rt.tick()
    snap = rt.snapshot()
    assert snap.ai == "partial" and snap.unjudged == 1
    assert [(i.link, i.picked_by) for i in snap.items] == [(link(1), "keyword")]
    rt.tick()
    assert classifier.calls[-1] == ["0. 한전 배전 예산"]  # 빠진 기사만 다시 묻는다


def test_judged_articles_are_not_sent_again() -> None:
    classifier = FakeClassifier()
    rt = runtime(StaticFetcher(feed(("한전", link(1), "2026-12-10 09:00:00"))), classifier)
    rt.tick()
    rt.tick()
    assert len(classifier.calls) == 1


def test_ai_failure_is_unknown_not_irrelevant_and_falls_back_to_keywords() -> None:
    data = feed(
        ("한전 배전 예산 확대", link(1), "2026-12-10 09:00:00"),
        ("전기공사협회 법·제도 개선", link(2), "2026-12-10 10:00:00"),
        ("전기차 신차 출시", link(3), "2026-12-10 11:00:00"),
    )
    classifier = FakeClassifier()
    classifier.fail = True
    rt = runtime(StaticFetcher(data), classifier)
    rt.tick()
    snap = rt.snapshot()
    assert snap.ai == "partial" and snap.unjudged == 3
    assert {i.link for i in snap.items} == {link(1), link(2)}
    assert all(i.picked_by == "keyword" for i in snap.items)
    # 다음 주기에 다시 묻고, 성공하면 판정이 키워드 결과를 대신한다
    classifier.fail = False
    classifier.relevant = {1}  # 최신순: 0=전기차, 1=협회, 2=한전
    rt.tick()
    snap = rt.snapshot()
    assert snap.ai == "ok"
    assert [(i.link, i.picked_by) for i in snap.items] == [(link(2), "ai")]


def test_without_ai_every_article_uses_keywords_and_says_so() -> None:
    rt = runtime(StaticFetcher(feed(("한전 송전망", link(1), "2026-12-10 09:00:00"))), None)
    rt.tick()
    snap = rt.snapshot()
    assert snap.ai == "off"
    assert snap.items[0].picked_by == "keyword"


def test_fetch_failure_keeps_old_list_and_marks_it() -> None:
    fetcher = StaticFetcher(feed(("한전", link(1), "2026-12-10 09:00:00")))
    rt = runtime(fetcher, FakeClassifier({0}))
    rt.tick()
    fetcher.fail = True
    rt.tick()
    snap = rt.snapshot()
    assert snap.status == "ok" and snap.fetch_error
    assert snap.fetched_at == NOW
    assert [i.link for i in snap.items] == [link(1)]


def test_never_fetched_is_failed_not_empty() -> None:
    fetcher = StaticFetcher(b"")
    fetcher.fail = True
    rt = runtime(fetcher, FakeClassifier())
    rt.tick()
    assert rt.snapshot().status == "failed"


def test_articles_older_than_keep_days_are_dropped() -> None:
    data = feed(
        ("한전 오래된 기사", link(1), "2026-12-06 09:00:00"),
        ("한전 새 기사", link(2), "2026-12-10 09:00:00"),
    )
    rt = runtime(StaticFetcher(data), FakeClassifier({0, 1}))
    rt.tick()
    assert [i.link for i in rt.snapshot().items] == [link(2)]


def test_daily_call_cap_counts_failures() -> None:
    classifier = FakeClassifier()
    classifier.fail = True
    rt = runtime(StaticFetcher(feed(("한전", link(1), "2026-12-10 09:00:00"))), classifier)
    for _ in range(MAX_DAILY_CALLS + 5):
        rt.tick()
    assert len(classifier.calls) == MAX_DAILY_CALLS


def test_outbound_lines_carry_only_number_title_and_description() -> None:
    [article] = parse_feed(
        feed(("한전 소식", link(1), "2026-12-10 09:00:00"), description="요약 내용"), KST
    )
    assert outbound_lines([article]) == ["0. 한전 소식 — 요약 내용"]


def test_news_api_in_demo_mode() -> None:
    settings = Settings(
        _env_file=None,
        app_demo_mode=True,
        app_trust_tailscale_headers=False,
        sqlite_path=":memory:",
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/news")
    assert response.status_code == 200
    assert response.json()["source"] == "전기신문"
