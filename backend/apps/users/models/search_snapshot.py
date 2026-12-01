from django.db import models

from apps.users.sittings import record_in_sitting


class SearchSnapshot(models.Model):
    """One streamer search: its filters, and how many streamers matched.

    Kept to see how the search gets used and where the demand is: the languages,
    sizes and genres people look for, and the searches that find few streamers.
    The search endpoint records the first page of each search, and only for users
    who allow feature-usage tracking. Deleted after 12 months.

    No row names who searched. A person's searches close together share a sitting,
    so a search narrowed or widened after a thin result still reads as one person's:
    see apps.users.sittings.
    """

    sitting = models.PositiveBigIntegerField(
        help_text="The sitting the search was part of, numbered by its first search.",
    )

    filters = models.JSONField(
        help_text='The search, every filter spelled out; "any" for a filter left open.',
    )

    matches = models.PositiveIntegerField(
        help_text="Streamers the search matched, counting any past the most it shows.",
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
        # Beside the Games page's searches, which have a model of their own.
        verbose_name = "streamer search"
        verbose_name_plural = "streamer searches"
        indexes = [
            # A sitting's searches in order: the admin's numbering.
            models.Index(fields=["sitting", "created_at"], name="users_search_sitting_idx"),
        ]

    def __str__(self):
        return f"Sitting {self.sitting} @ {self.created_at:%Y-%m-%d %H:%M:%S} UTC"

    @classmethod
    def record(cls, user, filters: dict, matches: int):
        """Store a search without its user, unless they ran the same one within REPEAT_WINDOW.

        Returns the new row, or None for a repeat.
        """
        return record_in_sitting(cls, "search", user, repeat_of=filters, filters=filters, matches=matches)
