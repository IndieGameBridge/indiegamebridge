"""Sittings: one person's usage records made close together, grouped without naming them.

A usage record (a streamer search, a Games search, a streamer lookup) holds no user. While
someone keeps using a feature, the cache remembers their current sitting under their user
id, until SITTING_GAP after their last record; after that nothing links their next record
to the earlier ones.
"""

import hashlib
import json
from datetime import timedelta

from django.core.cache import cache

# The same search again this soon counts once: a reload, Back to the results, or the first
# page again after paging on.
REPEAT_WINDOW = timedelta(minutes=30)

# One person's records less than this far apart make one sitting.
SITTING_GAP = timedelta(minutes=30)


def record_in_sitting(model, kind: str, user, repeat_of=None, **fields):
    """Store a `model` row for the user, in their current sitting of `kind` or as the first of a
    new one, and return it.

    The row gets the sitting's number and the user's staff mark, never the user. A new sitting
    is numbered by its first row's id, which no other sitting of `model` has. With `repeat_of`,
    a search as a JSON-able dict, nothing is stored and None comes back when the user ran the
    same search within REPEAT_WINDOW. If the cache is down, each row is a sitting of its own.
    """
    repeat_key = None
    if repeat_of is not None:
        search = hashlib.sha256(json.dumps(repeat_of, sort_keys=True).encode()).hexdigest()
        repeat_key = f"{kind}-repeat:{user.pk}:{search}"
        if cache.get(repeat_key):
            return None

    sitting_key = f"{kind}-sitting:{user.pk}"
    sitting = cache.get(sitting_key)
    row = model.objects.create(sitting=sitting or 0, staff=user.is_staff, **fields)
    if sitting is None:
        sitting = row.sitting = row.pk
        model.objects.filter(pk=row.pk).update(sitting=sitting)

    if repeat_key:
        cache.set(repeat_key, True, int(REPEAT_WINDOW.total_seconds()))
    cache.set(sitting_key, sitting, int(SITTING_GAP.total_seconds()))
    return row
