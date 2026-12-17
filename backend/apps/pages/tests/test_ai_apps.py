"""Tests for the AI apps page's text, apps.pages.cached_pages.ai_apps: the MCP server's address,
what an app can be allowed and the limits all come from the code, every link a text names exists,
and the footer links to the page for search engines too."""

import re

from django.test import SimpleTestCase, override_settings

from apps.mcp.tools import ABILITIES
from apps.pages.cached_pages import AiAppsPageBuilder, PageFooterBuilder


@override_settings(API_URL="https://api.example.test")
class AiAppsPageTests(SimpleTestCase):
    def setUp(self):
        self.content = AiAppsPageBuilder().build_content()
        self.sections = {section["heading"]: section for section in self.content["sections"]}

    def test_the_servers_address_is_the_apis(self):
        self.assertEqual(self.content["address"]["url"], "https://api.example.test/mcp")
        self.assertEqual(
            self.sections["Connect Claude Code"]["code"],
            "claude mcp add --transport http indiegamebridge --scope user https://api.example.test/mcp",
        )

    def test_it_lists_everything_an_app_can_be_allowed(self):
        self.assertEqual(self.sections["What an app can do"]["items"], [*ABILITIES["read"], *ABILITIES["lists"]])

    def test_the_limits_are_the_sites(self):
        self.assertIn(
            "30 streamer searches a minute, up to 10,000 results a search, and 20 lists of up to 10,000 streamers each",
            self.sections["Limits"]["before"],
        )

    def test_every_link_a_text_names_exists(self):
        texts = [self.content["intro"]]
        for section in self.content["sections"]:
            texts += [section.get("before", ""), section.get("after", ""), *section.get("steps", []), *section.get("items", [])]
        names = {name for text in texts for name in re.findall(r"%(\w+)%", text)}
        self.assertEqual(names, set(self.content["links"]))

    def test_the_footer_links_to_it_for_search_engines_too(self):
        footer_links = PageFooterBuilder().build_content()["footer_links"]
        link = next(one for one in footer_links if one["url"] == "/ai-apps")
        self.assertEqual((link["text"], link["nofollow"], link["is_internal"]), ("AI apps", 0, 1))
