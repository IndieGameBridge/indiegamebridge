"""Text for the AI apps page, /ai-apps: how to connect Claude, Claude Code or another AI app to
IndieGameBridge's MCP server, what an app can do there, and within which limits.

A %name% in a text is a link, from "links"."""

from apps.mcp.access import DEFAULT_SCOPE, resource_url
from apps.mcp.tools import SearchThrottle, abilities
from apps.streams.search import MAX_RESULTS
from apps.userlists.lists import MAX_LISTS_PER_USER, MAX_STREAMERS_PER_LIST

from .base import BaseCachedPageBuilder

# Claude's own pages: its connectors, and its guide to adding a custom one.
CLAUDE_CONNECTORS_URL = "https://claude.ai/customize/connectors"
CLAUDE_GUIDE_URL = "https://claude.com/docs/connectors/custom/add-unlisted"

# The name Claude Code knows the server by.
CLAUDE_CODE_NAME = "indiegamebridge"


class AiAppsPageBuilder(BaseCachedPageBuilder):
    key = "ai_apps"
    log_label = "AI apps page"

    def build_content(self) -> dict:
        address = resource_url()
        searches = SearchThrottle().num_requests
        return {
            # Short words only: on a phone, the heading's size breaks a long one like IndieGameBridge.
            "title": f"Connect Your AI App",
            "description": f"Use IndieGameBridge in Claude or another AI app, and ask it about Twitch streamers and"
                f" games in plain words.",
            "seo_description": f"IndieGameBridge's MCP server: connect Claude, Claude Code or another AI app, sign in"
                f" with Twitch, and ask about Twitch streamers, games and your lists of streamers.",
            "intro": f"IndieGameBridge has an MCP server, so an AI app that speaks the Model Context Protocol, such as"
                f" Claude, can use it for you. You sign in with Twitch, allow the app, and then ask in plain words:"
                f" the app searches streamers and games, finds games few others stream, reads profiles and game"
                f" pages, and works with your lists of streamers, with the same numbers and limits as this site. An"
                f" account is free: it's your Twitch login.",
            "address": {
                "label": f"The server's address",
                "url": address,
                "copy_btn": f"Copy",
                "copied": f"Copied",
            },
            "links": {
                "connectors": {"text": "claude.ai/customize/connectors", "href": CLAUDE_CONNECTORS_URL},
                "claude_guide": {"text": "Claude's own guide", "href": CLAUDE_GUIDE_URL},
                "account": {"text": "Account page", "href": "/account"},
                "privacy": {"text": "Privacy Policy", "href": "/privacy"},
            },
            "sections": [
                {
                    "heading": f"Connect Claude",
                    "steps": [
                        f"Open %connectors%, or in Claude's desktop app, Customize, then Connectors.",
                        f"Choose Add, then Add custom connector.",
                        f"Enter the address above, and IndieGameBridge as its name if Claude asks for one, then click"
                            f" Continue.",
                        f"Keep the sign-in choice Claude marks Detected, and click Add.",
                        f"Click Connect. IndieGameBridge's page opens: sign in with Twitch if it asks, check what"
                            f" Claude asks to do, and click Allow.",
                        f"In a chat, click + and turn IndieGameBridge on under Connectors.",
                    ],
                    "after": f"On Claude's Free plan you can add one custom connector. In a Team or Enterprise"
                        f" organization, an Owner adds custom connectors for everyone. More in %claude_guide%.",
                },
                {
                    "heading": f"Connect Claude Code",
                    "before": f"Add the server once, for all your projects:",
                    "code": f"claude mcp add --transport http {CLAUDE_CODE_NAME} --scope user {address}",
                    "after": f"Then run /mcp in Claude Code, choose {CLAUDE_CODE_NAME}, and follow the steps in your"
                        f" browser: sign in with Twitch and click Allow.",
                },
                {
                    "heading": f"Other AI apps",
                    "before": f"An app that can add a remote MCP server with a sign-in connects the same way: give it"
                        f" the address above, and it opens IndieGameBridge's page, where you sign in with Twitch and"
                        f" click Allow.",
                },
                {
                    "heading": f"What you can ask",
                    "items": [
                        f"Which games are streamed most on Twitch right now, according to IndieGameBridge?",
                        f"I stream in German in the evening. Which indie games do many people play on Steam and few"
                            f" stream on Twitch, according to IndieGameBridge?",
                        f"Find English streamers with 21–50 peak viewers who played Hades II, and put the top 10"
                            f" into a new IndieGameBridge list called Hades II outreach.",
                        f"Read IndieGameBridge's page for Stardew Valley: who streams it, and how do its Steam"
                            f" players compare with its Twitch streams?",
                        f"Show me my IndieGameBridge lists, and add the streamers you found to the newest one.",
                    ],
                },
                {
                    "heading": f"What an app can do",
                    "items": abilities(DEFAULT_SCOPE),
                    "after": f"It can't delete your lists or take streamers out of them, and can't change anything"
                        f" else in your account. IndieGameBridge's page shows what an app asks to do before you"
                        f" allow it.",
                },
                {
                    "heading": f"Limits",
                    "before": f"An app works within this site's limits, counted together with your own use of the"
                        f" site: {searches} streamer searches a minute, up to {MAX_RESULTS:,} results a search, and"
                        f" {MAX_LISTS_PER_USER} lists of up to {MAX_STREAMERS_PER_LIST:,} streamers each.",
                },
                {
                    "heading": f"Your account and data",
                    "before": f"Your %account% lists the AI apps you connected, and disconnects any of them at once."
                        f" Unless you turned feature-usage tracking off, each call an app makes is recorded without"
                        f" your name, as the site's searches are; the %privacy% says what is kept and for how long."
                        f" What IndieGameBridge sends an app is then handled under that app's own privacy policy.",
                },
                {
                    "heading": f"Using the numbers",
                    "before": f"The numbers come from Twitch's API, IGDB and Steam, so IndieGameBridge can't license"
                        f" them for reuse: they're for reading, in your app as on this site.",
                },
            ],
        }
