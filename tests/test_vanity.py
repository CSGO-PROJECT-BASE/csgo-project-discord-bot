"""Custom /id/ Steam links (28 Sep 2026): the Steam API first, then the
profile's public XML page when the API won't answer."""
import asyncio

from cogs import profiles as P

SID = "76561198000000042"


class Resp:
    def __init__(self, status, json_body=None, text=""):
        self.status, self._json, self._text = status, json_body, text
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def json(self, content_type=None): return self._json
    async def text(self): return self._text


class Session:
    def __init__(self, api_status=200, api_ok=True, xml=True):
        self.api_status, self.api_ok, self.xml = api_status, api_ok, xml
    def get(self, url, params=None, timeout=None):
        if "ResolveVanityURL" in url:
            body = {"response": {"success": 1, "steamid": SID}} if self.api_ok else {"response": {"success": 42}}
            return Resp(self.api_status, body)
        if "GetPlayerSummaries" in url:
            return Resp(200, {"response": {"players": [{"personaname": "the owner"}]}})
        if "steamcommunity.com/id/" in url:
            return Resp(200, text=f"<profile><steamID64>{SID}</steamID64></profile>" if self.xml else "<response><error>The specified profile could not be found.</error></response>")
        raise AssertionError(url)


def resolve(link, session, key="k"):
    P.STEAM_API_KEY = key
    P._get_session = lambda: session
    return asyncio.run(P.resolve_steam_input(link))


def test_vanity_through_api():
    assert resolve("https://steamcommunity.com/id/exampleplayer/", Session()) == (SID, "the owner")


def test_vanity_when_key_is_refused():
    assert resolve("https://steamcommunity.com/id/exampleplayer", Session(api_status=403)) == (SID, "the owner")


def test_vanity_without_any_key():
    assert resolve("steamcommunity.com/id/exampleplayer", Session(), key=None) == (SID, None)


def test_unknown_vanity_says_why():
    assert resolve("https://steamcommunity.com/id/nobody", Session(api_ok=False, xml=False)) == (None, None)
    assert "nobody" in P.LAST_RESOLVE_ERROR


def test_refused_key_is_named():
    assert resolve("https://steamcommunity.com/id/nobody", Session(api_status=403, xml=False)) == (None, None)
    assert "STEAM_API_KEY" in P.LAST_RESOLVE_ERROR


def test_not_a_link():
    assert resolve("hello", Session()) == (None, None)
    assert "isn't a Steam profile link" in P.LAST_RESOLVE_ERROR
