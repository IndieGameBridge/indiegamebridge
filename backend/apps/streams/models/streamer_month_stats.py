from django.contrib.postgres.fields import ArrayField
from django.db import models

from apps.streams.models.streamer_profile import StreamerProfile


class StreamerMonthStats(models.Model):
    """A streamer on Twitch in one past month: the months on their profile page.

    Counted from the month's archive file, once, right after archive_streams counts the month's
    game history. One row per (streamer, month) with any approved streams, in every language
    collected. A streamer who opts out loses their profile, and these rows with it.

    The numbers count as the search does: hours add up the streams' lengths, average viewers is
    the mean of the streams' own averages, and peak viewers the most any of them had.
    """

    streamer_profile = models.ForeignKey(
        StreamerProfile,
        on_delete=models.CASCADE,
        related_name="month_stats",
        # The unique constraint leads with this column, so it serves lookups by streamer.
        db_index=False,
    )

    month = models.DateField(
        help_text="First day of the month, by when the streams finished (UTC).",
    )

    language = models.CharField(
        max_length=2,
        help_text="ISO 639-1 code of the language most of the month's streams were in; on a tie, the one listed"
            " first in LANGUAGE_NAMES.",
    )

    streams = models.PositiveIntegerField(
        help_text="Approved streams that finished in the month.",
    )

    days = models.PositiveSmallIntegerField(
        help_text="Days of the month a stream started on (UTC); a stream that started in the month before counts on"
            " the 1st.",
    )

    seconds = models.PositiveIntegerField(
        help_text="The streams' lengths added up.",
    )

    avg_viewers = models.PositiveIntegerField(
        help_text="Mean of the streams' own average viewers, rounded, as the search counts it.",
    )

    peak_viewers = models.PositiveIntegerField(
        help_text="The most viewers any of the streams had.",
    )

    game_ids = ArrayField(
        models.BigIntegerField(),
        default=list,
        blank=True,
        help_text="Game.host_game_id of the categories streamed longest in the month, at most three, the longest"
            " first. A stream's time splits between its categories by its snapshots, as the profile's 4-week game"
            " chart splits it.",
    )

    class Meta:
        constraints = [
            # Also what reads one streamer's months.
            models.UniqueConstraint(fields=["streamer_profile", "month"], name="unique_streamer_month"),
        ]

    def __str__(self):
        return f"StreamerMonthStats(streamer_profile_id={self.streamer_profile_id}, {self.month:%Y-%m})"
