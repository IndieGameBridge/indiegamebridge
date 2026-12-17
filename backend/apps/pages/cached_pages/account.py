from .base import BaseCachedPageBuilder


class AccountPageBuilder(BaseCachedPageBuilder):
    key = "account"
    log_label = "Account settings page"

    def build_content(self) -> dict:
        return {
            "title": f"Account Settings",
            "description": f"Manage your tracking preferences, connected AI apps and account.",
            "tracking_label": f"Allow feature-usage tracking for service improvement",
            "exclusion_label": f"Allow streams tracking for my Twitch ID",
            "exclusion_warning": f"Turning this off removes all streams data tied to your Twitch ID and excludes it from future collection."
                f" The removed data cannot be restored, though you can turn tracking back on anytime to re-enable future collection."
                f" The public page and search results may still show your data for up to an hour while caches refresh,"
                f" and streams in our archive files are removed within a week.",
            "exclusion_confirm": f"This removes all streams data tied to your Twitch ID and excludes it from future collection."
                f" The removed data cannot be restored. Continue?",
            # Shown to an account that may connect AI apps, or has one connected.
            "ai_apps": {
                "how_to": f"How to connect an AI app",
                "title": f"Connected AI apps",
                "description": f"AI apps you connected to IndieGameBridge, such as Claude, through its MCP server."
                    f" Each one uses IndieGameBridge as you, in the ways you allowed when you connected it,"
                    f" until you disconnect it.",
                "empty": f"No AI apps are connected.",
                "allowed_label": f"Allowed",
                "connected_label": f"Connected",
                "last_used_label": f"Last used",
                "never_used": f"Not yet",
                "disconnect_btn": f"Disconnect",
                "disconnect_confirm": f"Disconnect {{app}}? It loses access to IndieGameBridge at once."
                    f" You can connect it again later.",
                "disconnect_error": f"Couldn't disconnect {{app}}. Try again.",
            },
            "danger_zone": {
                "title": f"Danger zone",
                "description": f"Permanently delete your account and account settings. This cannot be undone."
                    f" Your Twitch streams data is only removed if you tick the option below.",
                "optout_label": f"Also stop collecting and delete my Twitch streams data",
                "delete_confirm": f"This permanently deletes your account and cannot be undone. Continue?",
                "delete_btn": f"Delete account",
            },
        }
