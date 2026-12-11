from django.conf import settings
from django.db import models


class AdminListVisit(models.Model):
    """When a staff user last opened one of the admin's lists, so the admin can show beside the
    list's name how many entries it has gained since: see apps.users.new_entries."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="admin_list_visits",
        help_text="The staff user who opened the list.",
    )

    list_name = models.CharField(
        max_length=100,
        help_text="The list's model, by its label: users.searchsnapshot.",
    )

    seen_at = models.DateTimeField(
        help_text="When they last opened the list, or when the admin first counted it for them; "
                  "entries added later count as new.",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "list_name"], name="users_admin_list_visit_unique"),
        ]

    def __str__(self):
        return f"AdminListVisit: {self.user} {self.list_name} @ {self.seen_at:%Y-%m-%d %H:%M:%S} UTC"
