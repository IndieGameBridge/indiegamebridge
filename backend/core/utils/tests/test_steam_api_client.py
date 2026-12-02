"""The Steam client, answered by a fake transport instead of Steam."""

import json

import httpx
from django.test import SimpleTestCase

from core.utils.steam_api_client import (
    APP_DETAILS_FILTERS,
    SteamApiClient,
    SteamRateLimited,
    StoreFacts,
    store_facts_of,
)


def _client(status=200, body=None, seen=None):
    def answer(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=json.dumps(body if body is not None else {}))
    return SteamApiClient(transport=httpx.MockTransport(answer))


class CurrentPlayersTests(SimpleTestCase):
    def test_the_count(self):
        seen = []
        with _client(body={"response": {"player_count": 1234, "result": 1}}, seen=seen) as client:
            self.assertEqual(client.current_players(413150), 1234)
        self.assertEqual(seen[0].url.params["appid"], "413150")

    def test_zero_players_is_a_count(self):
        with _client(body={"response": {"player_count": 0, "result": 1}}) as client:
            self.assertEqual(client.current_players(10), 0)

    def test_none_for_an_app_steam_keeps_no_count_for(self):
        with _client(status=404, body={"response": {"result": 42}}) as client:
            self.assertIsNone(client.current_players(1))
        with _client(body={"response": {"result": 42}}) as client:
            self.assertIsNone(client.current_players(1))

    def test_a_429_is_raised_as_rate_limited(self):
        with _client(status=429) as client, self.assertRaises(SteamRateLimited):
            client.current_players(10)

    def test_a_server_error_is_raised(self):
        with _client(status=500) as client, self.assertRaises(httpx.HTTPStatusError):
            client.current_players(10)


class AppDetailsTests(SimpleTestCase):
    def test_the_page_data(self):
        seen = []
        body = {"413150": {"success": True, "data": {"is_free": False, "name": "Stardew Valley"}}}
        with _client(body=body, seen=seen) as client:
            self.assertEqual(client.app_details(413150), {"is_free": False, "name": "Stardew Valley"})
        params = seen[0].url.params
        self.assertEqual((params["appids"], params["cc"], params["filters"]), ("413150", "us", APP_DETAILS_FILTERS))

    def test_none_when_the_store_has_no_page(self):
        with _client(body={"5": {"success": False}}) as client:
            self.assertIsNone(client.app_details(5))

    def test_a_403_or_429_is_raised_as_rate_limited(self):
        for status in (403, 429):
            with _client(status=status) as client, self.assertRaises(SteamRateLimited):
                client.app_details(5)


class StoreFactsTests(SimpleTestCase):
    def test_a_paid_game_on_sale(self):
        data = {
            "is_free": False,
            "price_overview": {"initial": 1499, "final": 1049, "discount_percent": 30},
            "recommendations": {"total": 909135},
            "metacritic": {"score": 89},
            "release_date": {"coming_soon": False, "date": "26 Feb, 2016"},
            "genres": [{"id": "23", "description": "Indie"}, {"id": "70", "description": "Early Access"}],
        }
        self.assertEqual(store_facts_of(data), StoreFacts(
            reviews=909135, price_cents=1499, discount_percent=30, is_free=False,
            early_access=True, coming_soon=False, metacritic=89,
        ))

    def test_a_free_game_coming_soon_with_nothing_else(self):
        data = {"is_free": True, "release_date": {"coming_soon": True}, "genres": [{"id": "1"}]}
        self.assertEqual(store_facts_of(data), StoreFacts(
            reviews=None, price_cents=None, discount_percent=0, is_free=True,
            early_access=False, coming_soon=True, metacritic=None,
        ))

    def test_odd_values_are_left_out(self):
        data = {"price_overview": {"initial": "1499", "discount_percent": -5}, "recommendations": {"total": True}}
        facts = store_facts_of(data)
        self.assertEqual((facts.price_cents, facts.discount_percent, facts.reviews), (None, 0, None))
