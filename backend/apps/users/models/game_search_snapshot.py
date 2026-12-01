from django.db import models

from apps.users.sittings import record_in_sitting

# How many of a name search's games are kept, by name: enough to tell which game "silk" or
# "hollow" was after, without keeping a page of results.
FOUND_NAMES = 3


class GameSearchSnapshot(models.Model):
    """One search of the Games page: its filters, any game name typed, and what it found.

    Kept to see which games people look for, and what they browse by: language, streamer
    size, genre and release year. The Games search endpoint records the first page of each
    search, and only for signed-in users who allow feature-usage tracking. Deleted after 12
    months.

    Like a streamer search, it names no one: a person's searches close together share a
    sitting (see apps.users.sittings).
    """

    sitting = models.PositiveBigIntegerField(
        help_text="The sitting the search was part of, numbered by its first search.",
    )

    filters = models.JSONField(
        help_text='The search, every filter spelled out: "any" for a dropdown left open, an empty name for none typed.',
    )

    matches = models.PositiveIntegerField(
        help_text="Games the search matched.",
    )

    found = models.JSONField(
        default=list,
        blank=True,
        help_text="For a search by name, the first games it found, by name and in the list's order; empty otherwise.",
    )

    staff = models.BooleanField(
        default=False,
        help_text="Whether a staff member searched, so the site's own searches can be left out.",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
        help_text="When the search ran (stored in UTC).",
    )

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "game search"
        verbose_name_plural = "game searches"
        indexes = [
            # A sitting's searches in order: the admin's numbering.
            models.Index(fields=["sitting", "created_at"], name="users_gamesearch_sitting_idx"),
        ]

    def __str__(self):
        return f"Sitting {self.sitting} @ {self.created_at:%Y-%m-%d %H:%M:%S} UTC"

    @classmethod
    def record(cls, user, filters: dict, matches: int, names: list[str]):
        """Store a search without its user, unless they ran the same one within REPEAT_WINDOW.

        `names` are the games on the results' first page, in order; a search by name keeps the
        first FOUND_NAMES of them. Returns the new row, or None for a repeat.
        """
        found = names[:FOUND_NAMES] if filters.get("name") else []
        return record_in_sitting(
            cls, "game-search", user, repeat_of=filters, filters=filters, matches=matches, found=found,
        )
