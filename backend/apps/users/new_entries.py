"""How many entries some of the admin's lists have gained since a staff user last opened them.

The admin's home page and its side menu show the number beside the list's name, and opening the
list clears it. Each staff user has numbers of their own: AdminListVisit keeps when they last
opened each list. A list counts from the moment the admin first shows it to them, so what was
there before never shows as new.
"""

from django.contrib.admin import site
from django.contrib.admin.options import IS_POPUP_VAR
from django.db import DatabaseError
from django.utils import timezone

from apps.users.models import AdminListVisit


class NewEntriesAdminMixin:
    """A ModelAdmin whose list's new entries are counted beside its name in the admin's menus.

    new_entries_field names the model's creation time. new_entries_staff, when set, is the lookup
    that's true for an entry from a staff member, such as "user__is_staff": those don't count,
    so the site's own use doesn't show as new.
    """

    new_entries_field = "created_at"
    new_entries_staff = None

    def new_entries_since(self, seen_at) -> int:
        entries = self.model._default_manager.filter(**{f"{self.new_entries_field}__gt": seen_at})
        if self.new_entries_staff:
            entries = entries.exclude(**{self.new_entries_staff: True})
        return entries.count()

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        # The list shown as a page: not a popup picking an entry for another form, nor a redirect.
        if request.method == "GET" and IS_POPUP_VAR not in request.GET and response.status_code == 200:
            mark_seen(request.user, self.model)
        return response


def mark_seen(user, model):
    """Record that the user opened the model's list just now, so its count starts again."""
    AdminListVisit.objects.bulk_create(
        [AdminListVisit(user=user, list_name=model._meta.label_lower, seen_at=timezone.now())],
        update_conflicts=True,
        unique_fields=["user", "list_name"],
        update_fields=["seen_at"],
    )


def new_entries_count(request, model) -> int:
    """How many of the model's entries came after the request's staff user last opened its list.
    0 for a list that isn't counted, and when the number can't be read, since it mustn't break
    the page it's on."""
    user = getattr(request, "user", None)
    if user is None or not (user.is_active and user.is_staff) or not site.is_registered(model):
        return 0
    model_admin = site.get_model_admin(model)
    if not isinstance(model_admin, NewEntriesAdminMixin):
        return 0
    # Worked out once a request, however many menus the page has.
    counts = getattr(request, "_new_entries", None)
    if counts is None:
        counts = request._new_entries = {}
    if model not in counts:
        try:
            counts[model] = model_admin.new_entries_since(_seen_at(request, model))
        except DatabaseError:
            counts[model] = 0
    return counts[model]


def _seen_at(request, model):
    """When the user last opened the model's list; for a list the admin hasn't counted for them
    yet, now, which it keeps as the list's start."""
    visits = getattr(request, "_admin_list_visits", None)
    if visits is None:
        visits = request._admin_list_visits = dict(
            AdminListVisit.objects.filter(user=request.user).values_list("list_name", "seen_at")
        )
    label = model._meta.label_lower
    if label not in visits:
        visits[label] = timezone.now()
        AdminListVisit.objects.bulk_create(
            [AdminListVisit(user=request.user, list_name=label, seen_at=visits[label])], ignore_conflicts=True,
        )
    return visits[label]
