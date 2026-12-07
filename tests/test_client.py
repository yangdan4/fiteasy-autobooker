"""FitEasy client: the post-login policy page must never read as 'no slots'."""
import asyncio

import pytest

from backend.fiteasy_client import FitEasyClient, NoCalendar

TERMS = "<html><body>キャンセルポリシー 同意して次へ</body></html>"
CAL = '<table class="p-calendar__table"></table>'


class FakeResp:
    def __init__(self, text):
        self.text, self.status_code = text, 200

        class U:
            path = "/mypage/sauna60-room"
        self.url = U()


class FakeHTTP:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = 0

    async def get(self, url):
        self.calls += 1
        return FakeResp(self.pages.pop(0))


def client_with(pages):
    c = FitEasyClient()
    c.http = FakeHTTP(pages)
    c.logged_in = True
    return c


def test_policy_interstitial_is_retried():
    c = client_with([TERMS, CAL])
    assert "p-calendar__table" in asyncio.run(c.fetch_week(0))
    assert c.http.calls == 2


def test_no_calendar_raises_instead_of_empty():
    c = client_with([TERMS, TERMS, TERMS])
    with pytest.raises(NoCalendar):
        asyncio.run(c.fetch_week(0))


def test_scan_fails_loudly_when_current_week_missing():
    c = client_with([TERMS, TERMS, TERMS])
    with pytest.raises(NoCalendar):
        asyncio.run(c.scan(3))
