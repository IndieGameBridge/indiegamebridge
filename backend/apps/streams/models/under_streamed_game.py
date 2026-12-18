from django.db import models

from apps.streams.evening_windows import EVENING_WINDOWS
from apps.streams.models.game import Game


class UnderStreamedGame(models.Model):
    """A game many people play on Steam and few stream on Twitch, in one broadcast language and
    evening window: one row of that language's and window's list.

    rebuild_under_streamed_games replaces every row every 6 hours, right after rebuild_game_stats,
    from the last 14 days of Steam readings and of the Games page's hours; the rules are in
    apps.streams.under_streamed. A Steam app is listed once per list, under its page with the most
    streams in the window, with the streams of every page that shares it added up.
    """

    game = models.ForeignKey(
        Game,
        on_delete=models.CASCADE,
        related_name="under_streamed",
        help_text="The game whose page the row links to: of the pages sharing the Steam app, the one with the most"
            " streams in the window.",
    )

    language = models.CharField(
        max_length=2,
        help_text="The broadcast language whose streams are counted, by ISO 639-1 code.",
    )

    window = models.CharField(
        max_length=8,
        choices=[(window.code, window.label) for window in EVENING_WINDOWS],
        help_text="The evening window: the 8 hours of the day, in UTC, whose streams are counted, and in whose middle"
            " the Steam players are read.",
    )

    position = models.PositiveIntegerField(
        help_text="Place in its language's and window's list, from 1: the most Steam players per stream first.",
    )

    steam_app_id = models.PositiveIntegerField(
        help_text="The Steam app whose players are counted.",
    )

    steam_players = models.PositiveIntegerField(
        help_text="People playing it on Steam in the middle of the window, worldwide: the median of the 14 days'"
            " readings.",
    )

    twitch_viewers = models.PositiveIntegerField(
        help_text="Its viewers on Twitch at the same readings, in every language collected, added up over the pages"
            " sharing the app: the median.",
    )

    streams_per_hour = models.FloatField(
        help_text="Its streams live in the language in an hour of the window, on average over the 14 days.",
    )

    players_per_stream = models.PositiveIntegerField(
        help_text="Steam players per stream, counting one stream more than there were, so that a game nobody streams"
            " doesn't come first by its players alone. The list's order.",
    )

    indie = models.BooleanField(
        help_text="Whether IGDB lists the game in its Indie genre.",
    )

    class Meta:
        verbose_name = "under-streamed game"
        verbose_name_plural = "under-streamed games"
        constraints = [
            models.UniqueConstraint(fields=["language", "window", "steam_app_id"], name="unique_under_streamed_app"),
        ]
        indexes = [
            # What reads one list in its order.
            models.Index(fields=["language", "window", "position"], name="under_streamed_list_idx"),
        ]

    def __str__(self):
        return f"UnderStreamedGame(game_id={self.game_id}, {self.language}, {self.window}, #{self.position})"
