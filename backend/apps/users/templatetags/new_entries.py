from django import template
from django.apps import apps

from apps.users.new_entries import new_entries_count

register = template.Library()


@register.simple_tag(takes_context=True)
def new_entries(context, app_label, model_name):
    """The number beside a list's name in the admin's menus, with its tooltip; None while the list
    has nothing new for the user, or isn't counted. See apps.users.new_entries.

    The list's model comes by name: a template would call the class it was given, making an
    instance of it."""
    request = context.get("request")
    try:
        model = apps.get_model(app_label, model_name)
    except LookupError:
        return None
    count = new_entries_count(request, model) if request is not None else 0
    if not count:
        return None
    return {"number": f"{count:,}", "title": f"{count:,} new since you last opened this list"}
