from django import template

from apps.jobs.updates_page import notice

register = template.Library()


@register.inclusion_tag("admin/jobs/update_notice.html", takes_context=True)
def update_notice(context):
    """The line about updates at the top of every admin page, for staff: see notice()."""
    user = context.get("user")
    shown = user is not None and user.is_active and user.is_staff
    return {"notice": notice() if shown else None}
