from django.db import models

from apps.users.sittings import record_in_sitting


class StreamerLookupSnapshot(models.Model):
    """One use of the Home page's streamer finder, and whether it found a streamer.

    Kept to see whether and when the finder gets used, and how often one person looks up
    several streamers. It keeps neither whom they looked for nor what they typed: only the
    outcome. The lookup endpoint records each lookup of a signed-in user who allows
    feature-usage tracking. Deleted after 12 months.

    Like a search, it names no one: a person's lookups close together share a sitting (see
    apps.users.sittings).
    """

    class Outcome(models.TextChoices):
        FOUND = "found", "Found"
        NOT_FOUND = "not_found", "Not in our data"
        NOT_A_LOGIN = "not_a_login", "Not a Twitch login or channel link"

    sitting = models.PositiveBigIntegerField(
        help_text="The sitting the lookup was part of, numbered by its first lookup.",
    )

    outcome = models.CharField(
        max_length=16,
        choices=Outcome.choices,
        help_text="Whether the lookup found a streamer, found none by that login, or read no login in the text.",
    )

    staff = models.BooleanField(
        default=False,
        help_text="Whether a staff member looked, so the site's own lookups can be left out.",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
        help_text="When the lookup ran (stored in UTC).",
    )

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "streamer lookup"
        verbose_name_plural = "streamer lookups"
        indexes = [
            # A sitting's lookups in order: the admin's numbering.
            models.Index(fields=["sitting", "created_at"], name="users_lookup_sitting_idx"),
        ]

    def __str__(self):
        return f"Sitting {self.sitting} @ {self.created_at:%Y-%m-%d %H:%M:%S} UTC"

    @classmethod
    def record(cls, user, outcome: str):
        """Store a lookup's outcome without its user. Every lookup counts: each is a submitted
        form, which neither a reload nor Back sends again."""
        return record_in_sitting(cls, "streamer-lookup", user, outcome=outcome)
