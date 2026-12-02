"""The IGDB client's readers of a game record: its Steam app, companies, platforms and site."""

from django.test import SimpleTestCase

from core.utils.igdb_api_client import (
    OFFICIAL_WEBSITE,
    STEAM_SOURCE,
    STEAM_WEBSITE,
    GameFacts,
    companies_of,
    facts_of,
    official_site_of,
    platforms_of,
    steam_app_id_of,
)


def _steam_site(app, id=1):
    return {"id": id, "type": STEAM_WEBSITE, "url": f"https://store.steampowered.com/app/{app}"}


def _steam_game(uid, name="", url=""):
    return {"external_game_source": STEAM_SOURCE, "uid": str(uid), "name": name, "url": url}


class SteamAppIdTests(SimpleTestCase):
    def test_the_steam_website_wins_over_the_external_games(self):
        game = {
            "name": "Street Fighter 6",
            "websites": [_steam_site(1364780)],
            "external_games": [_steam_game(1364780, "Street Fighter 6"), _steam_game(1952120, "Open Beta")],
        }
        self.assertEqual(steam_app_id_of(game), 1364780)

    def test_the_lowest_steam_website_when_there_are_two(self):
        game = {"websites": [_steam_site(632360, id=2), _steam_site(1180320, id=1)]}
        self.assertEqual(steam_app_id_of(game), 632360)

    def test_without_a_website_the_external_game_with_its_own_name(self):
        game = {
            "name": "Some Game",
            "external_games": [_steam_game(100, "Some Game Demo"), _steam_game(200, "some game")],
        }
        self.assertEqual(steam_app_id_of(game), 200)

    def test_without_its_own_name_the_lowest_external_game(self):
        game = {"name": "Some Game", "external_games": [_steam_game(300, "Soundtrack"), _steam_game(100, "Demo")]}
        self.assertEqual(steam_app_id_of(game), 100)

    def test_an_external_game_without_a_uid_is_read_from_its_url(self):
        game = {"external_games": [
            {"external_game_source": STEAM_SOURCE, "uid": "", "url": "https://store.steampowered.com/app/440/"},
        ]}
        self.assertEqual(steam_app_id_of(game), 440)

    def test_other_stores_are_not_steam(self):
        game = {"external_games": [{"external_game_source": 5, "uid": "1234"}]}
        self.assertIsNone(steam_app_id_of(game))

    def test_last_any_website_that_is_a_steam_store_page(self):
        game = {"websites": [{"id": 1, "type": 99, "url": "https://store.steampowered.com/app/570/Dota_2/"}]}
        self.assertEqual(steam_app_id_of(game), 570)

    def test_none_when_it_has_no_steam_app(self):
        self.assertIsNone(steam_app_id_of({"name": "Console Only"}))


class CompaniesTests(SimpleTestCase):
    def test_developers_and_publishers_in_the_order_they_were_added(self):
        game = {"involved_companies": [
            {"id": 3, "company": {"name": "Porting House"}, "developer": False, "publisher": False, "porting": True},
            {"id": 2, "company": {"name": "Big Publisher"}, "developer": False, "publisher": True},
            {"id": 1, "company": {"name": "Small Studio"}, "developer": True, "publisher": True},
            {"id": 4, "company": {"name": "Small Studio"}, "developer": True, "publisher": False},
        ]}
        self.assertEqual(companies_of(game, "developer"), ["Small Studio"])
        self.assertEqual(companies_of(game, "publisher"), ["Small Studio", "Big Publisher"])

    def test_no_companies(self):
        self.assertEqual(companies_of({}, "developer"), [])


class PlatformsTests(SimpleTestCase):
    def test_alphabetical_without_repeats_or_blanks(self):
        game = {"platforms": [
            {"name": "PC (Microsoft Windows)"}, {"name": "mac"}, {"name": "Nintendo Switch"},
            {"name": "PC (Microsoft Windows)"}, {"name": ""},
        ]}
        self.assertEqual(platforms_of(game), ["mac", "Nintendo Switch", "PC (Microsoft Windows)"])


class OfficialSiteTests(SimpleTestCase):
    def test_the_first_official_site(self):
        game = {"websites": [
            {"id": 9, "type": OFFICIAL_WEBSITE, "url": "https://second.example"},
            {"id": 3, "type": OFFICIAL_WEBSITE, "url": "https://first.example"},
            {"id": 1, "type": 2, "url": "https://wiki.example"},
        ]}
        self.assertEqual(official_site_of(game), "https://first.example")

    def test_a_steam_page_or_odd_address_is_not_an_official_site(self):
        game = {"websites": [
            {"id": 1, "type": OFFICIAL_WEBSITE, "url": "https://store.steampowered.com/app/10/"},
            {"id": 2, "type": OFFICIAL_WEBSITE, "url": "javascript:alert(1)"},
            {"id": 3, "type": OFFICIAL_WEBSITE, "url": "https://" + "a" * 1100},
        ]}
        self.assertEqual(official_site_of(game), "")


class FactsTests(SimpleTestCase):
    def test_all_facts_of_a_record(self):
        game = {
            "name": "Stardew Valley",
            "involved_companies": [
                {"id": 1, "company": {"name": "ConcernedApe"}, "developer": True, "publisher": True},
                {"id": 2, "company": {"name": "Chucklefish"}, "developer": False, "publisher": True},
            ],
            "platforms": [{"name": "PC (Microsoft Windows)"}, {"name": "Linux"}],
            "websites": [_steam_site(413150, id=5), {"id": 4, "type": OFFICIAL_WEBSITE, "url": "https://www.stardewvalley.net/"}],
        }
        self.assertEqual(facts_of(game), GameFacts(
            developers=["ConcernedApe"],
            publishers=["ConcernedApe", "Chucklefish"],
            platforms=["Linux", "PC (Microsoft Windows)"],
            steam_app_id=413150,
            website_url="https://www.stardewvalley.net/",
        ))

    def test_an_empty_record(self):
        self.assertEqual(facts_of({}), GameFacts([], [], [], None, ""))
