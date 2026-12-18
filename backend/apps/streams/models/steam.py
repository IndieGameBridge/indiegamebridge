from django.contrib.postgres.indexes import BrinIndex
from django.db import models

from apps.streams.models.game import Game


class SteamReading(models.Model):
    """A game's players on Steam at one moment, with its streams and viewers on Twitch at the
    same moment: the history behind the game pages' Steam numbers.

    read_steam_players takes a reading three times a day, in the middle of the evening in each
    evening window, right after that hour's Twitch fetch, for every game with a page and a Steam
    app. One row per game per reading; the rows of one reading share taken_at. Kept for good:
    Steam only ever tells how many play now, so a reading not taken is lost.
    """

    game = models.ForeignKey(
        Game,
        on_delete=models.CASCADE,
        related_name="steam_readings",
        # The unique constraint leads with this column, so it serves lookups by game.
        db_index=False,
    )

    taken_at = models.DateTimeField(
        help_text="When the reading's Steam calls began; the same for every game in one reading.",
    )

    app_id = models.PositiveIntegerField(
        help_text="The Steam app asked about: the game's Steam app at the time.",
    )

    steam_players = models.PositiveIntegerField(
        help_text="People playing it on Steam, as Steam counted them at the time.",
    )

    twitch_streams = models.PositiveIntegerField(
        help_text="Its streams live on Twitch in the Twitch fetch just before, in every language collected.",
    )

    twitch_viewers = models.PositiveIntegerField(
        help_text="Those streams' viewers at that fetch, added up.",
    )

    class Meta:
        constraints = [
            # Also what reads one game's readings in time order.
            models.UniqueConstraint(fields=["game", "taken_at"], name="unique_game_steam_reading"),
        ]
        indexes = [
            # For rebuild_under_streamed_games, which reads every game's readings of the last 14 days.
            # Rows are only ever added, in time order, so a BRIN index stays a few pages small while
            # the table grows by about 20,000 rows a day.
            BrinIndex(fields=["taken_at"], name="steamreading_taken_at_brin"),
        ]

    def __str__(self):
        return f"SteamReading(game_id={self.game_id}, {self.taken_at:%Y-%m-%d %H:%M})"


class SteamStoreReading(models.Model):
    """A game's Steam store page on one day: its reviews, price and state.

    read_steam_store reads a seventh of the games with a page and a Steam app each day, so each
    is read about once a week. One row per game per reading, kept for good.
    """

    game = models.ForeignKey(
        Game,
        on_delete=models.CASCADE,
        related_name="steam_store_readings",
        # The unique constraint leads with this column, so it serves lookups by game.
        db_index=False,
    )

    taken_on = models.DateField(
        help_text="The day it was read (UTC).",
    )

    app_id = models.PositiveIntegerField(
        help_text="The Steam app read: the game's Steam app at the time.",
    )

    reviews = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Steam's count of its user reviews; empty when the store gives none.",
    )

    price_cents = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Its regular price in the US store, in cents, before any discount; empty when it has none: free,"
            " not out yet, or not sold there.",
    )

    discount_percent = models.PositiveSmallIntegerField(
        default=0,
        help_text="The discount it was on that day, if any.",
    )

    is_free = models.BooleanField(
        default=False,
        help_text="Whether the store lists it as free to play.",
    )

    early_access = models.BooleanField(
        default=False,
        help_text="Whether it was in Early Access: the store lists it in that genre.",
    )

    coming_soon = models.BooleanField(
        default=False,
        help_text="Whether the store said it's coming soon, not out yet.",
    )

    metacritic = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Its Metacritic score as the store shows it; empty when it shows none.",
    )

    class Meta:
        constraints = [
            # Also what finds one game's newest reading.
            models.UniqueConstraint(fields=["game", "taken_on"], name="unique_game_steam_store_reading"),
        ]

    def __str__(self):
        return f"SteamStoreReading(game_id={self.game_id}, {self.taken_on})"
