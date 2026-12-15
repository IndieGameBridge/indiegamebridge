"""A user's lists of streamers, as both the site's API and the MCP server's tools read and change
them: the limits a list keeps to, and the reads and writes that keep to them."""

from dataclasses import dataclass

from django.db import transaction
from django.db.models import Count, Exists, OuterRef

from apps.streams.search import MAX_RESULTS, PAGE_SIZE, StreamerSearch
from apps.userlists.models import StreamerInList, UserListOfStreamers
from core.utils.paging import page_of

# How many lists one user may keep. A product limit, not a safety one - see the
# note on the race in check_room_for_a_list().
MAX_LISTS_PER_USER = 20

# As many as one saved search can hold, so adding to a list never makes it
# bigger than the largest list a search could have started.
MAX_STREAMERS_PER_LIST = MAX_RESULTS

# Mirror the model's column limits so oversized input is refused with a message
# rather than blowing up at the Postgres column boundary.
MAX_TITLE = 32
MAX_DESCRIPTION = 512

# Rows are written in one statement, but 10,000 of them is a lot to hold in memory
# as model instances at once.
BULK_BATCH_SIZE = 1000


class TooManyLists(Exception):
    """The user already keeps MAX_LISTS_PER_USER lists."""

    def __init__(self):
        super().__init__(f"You already have the maximum of {MAX_LISTS_PER_USER} lists.")


class ListTooLong(Exception):
    """A change that would take a list past MAX_STREAMERS_PER_LIST streamers."""

    def __init__(self, streamers_count: int):
        super().__init__(
            f"A list holds at most {MAX_STREAMERS_PER_LIST:,} streamers,"
            f" and this would bring it to {streamers_count:,}."
        )


def clean(value) -> str:
    """Trim, and strip the NUL bytes Postgres text columns reject."""
    return str(value or "").replace("\x00", "").strip()


def clean_title(data) -> tuple[str, dict | None]:
    """A list's title from request data, or the 400 payload saying what's wrong with it."""
    title = clean(data.get("title"))
    if not title:
        return title, {"title": "Give the list a title."}
    if len(title) > MAX_TITLE:
        return title, {"title": f"At most {MAX_TITLE} characters."}
    return title, None


def clean_description(data) -> tuple[str, dict | None]:
    """A list's note from request data, or the 400 payload saying what's wrong with it."""
    description = clean(data.get("description"))
    if len(description) > MAX_DESCRIPTION:
        return description, {"description": f"At most {MAX_DESCRIPTION} characters."}
    return description, None


def lists_of(owner, holding: int | None = None):
    """The owner's lists, newest first, each with its streamers_count. With `holding`, a
    streamer's profile id, each also says in contains_streamer whether it holds them."""
    lists_of_streamers = (
        UserListOfStreamers.objects.filter(owner=owner)
        .annotate(streamers_count=Count("entries"))
        .prefetch_related("labels")
        # Django ignores Meta.ordering once annotate() adds a GROUP BY, so
        # without this the lists would come back in no fixed order.
        .order_by(*UserListOfStreamers._meta.ordering)
    )
    if holding is not None:
        lists_of_streamers = lists_of_streamers.annotate(contains_streamer=Exists(
            StreamerInList.objects.filter(list_of_streamers=OuterRef("pk"), streamer_profile_id=holding)
        ))
    return lists_of_streamers


def list_search(list_of_streamers) -> StreamerSearch | None:
    """The search a list was saved from; None for a list made by hand, which has none."""
    return StreamerSearch(list_of_streamers.search_filters) if list_of_streamers.search_filters else None


@dataclass(frozen=True)
class ListPage:
    """A page of a list's entries, in the order they were added, with each streamer's stats."""

    streamers_count: int
    page: int
    pages: int
    entries: list
    # Keyed by profile id: each in the list's language, the one its search ran in, else
    # in their main one, as StreamerSearch.stats_for_list gives them.
    stats: dict
    search: StreamerSearch | None


def list_page(list_of_streamers, page) -> ListPage:
    """Page `page` of a list, PAGE_SIZE entries to a page; a page past the end reads as the last."""
    streamers_count = list_of_streamers.entries.count()
    page, pages = page_of(page, streamers_count, PAGE_SIZE)
    offset = (page - 1) * PAGE_SIZE
    entries = list(list_of_streamers.entries.select_related("streamer_profile")[offset:offset + PAGE_SIZE])
    profile_ids = [entry.streamer_profile_id for entry in entries if entry.streamer_profile_id]
    search = list_search(list_of_streamers)
    stats = StreamerSearch.stats_for_list(profile_ids, search.filters["lang"] if search else None)
    return ListPage(streamers_count, page, pages, entries, stats, search)


def check_room_for_a_list(owner) -> None:
    """Raises TooManyLists when the owner already keeps the most lists they may.

    Not a lock: two simultaneous requests could both pass this and leave the
    user with 21 lists. The cap is there to keep the dashboard manageable,
    so a rare overshoot costs nothing that locking every create would repay.
    """
    if UserListOfStreamers.objects.filter(owner=owner).count() >= MAX_LISTS_PER_USER:
        raise TooManyLists()


def create_list(owner, title: str, description: str = "", *, search_filters=None, profile_ids=(), labels=()):
    """A new list of the owner's, holding the given streamers in the order given.

    `search_filters` is the search it's saved from, if any; without one it's a list made by
    hand. Raises TooManyLists when the owner already keeps the most they may, and ListTooLong
    for more streamers than a list holds.
    """
    # Each once, in the order given.
    profile_ids = list(dict.fromkeys(profile_ids))
    if len(profile_ids) > MAX_STREAMERS_PER_LIST:
        raise ListTooLong(len(profile_ids))
    check_room_for_a_list(owner)

    with transaction.atomic():
        list_of_streamers = UserListOfStreamers.objects.create(
            owner=owner,
            title=title,
            description=description,
            search_filters=search_filters or {},
        )
        if labels:
            list_of_streamers.labels.set(labels)
        StreamerInList.objects.bulk_create(
            [
                StreamerInList(list_of_streamers=list_of_streamers, streamer_profile_id=profile_id)
                for profile_id in profile_ids
            ],
            batch_size=BULK_BATCH_SIZE,
        )
    list_of_streamers.streamers_count = len(profile_ids)
    return list_of_streamers


@dataclass(frozen=True)
class Added:
    """What adding streamers to a list did."""

    added: int
    already_in_list: int
    streamers_count: int


def add_streamers(owner, list_id: int, profile_ids) -> Added:
    """Adds streamers to the end of the owner's list, in the order given.

    Streamers already in the list are skipped, so adding one twice is harmless. An add that
    would take the list past MAX_STREAMERS_PER_LIST raises ListTooLong and adds none, since
    which of them made it in would be arbitrary. A list that isn't the owner's raises
    UserListOfStreamers.DoesNotExist, the same as a missing one.
    """
    asked = list(dict.fromkeys(profile_ids))
    with transaction.atomic():
        # Locked, so two adds to one list can't both pass the size check or
        # both count the same streamer as new.
        list_of_streamers = UserListOfStreamers.objects.select_for_update().get(id=list_id, owner=owner)
        # Anonymized entries come back as None: they count towards the size
        # but match no streamer.
        in_list = list(list_of_streamers.entries.values_list("streamer_profile_id", flat=True))
        already_in = set(in_list)
        new_ids = [profile_id for profile_id in asked if profile_id not in already_in]

        streamers_count = len(in_list) + len(new_ids)
        if streamers_count > MAX_STREAMERS_PER_LIST:
            raise ListTooLong(streamers_count)

        # One statement per batch, in the order given, so a search's results
        # follow the existing entries ranked the way the search showed them.
        StreamerInList.objects.bulk_create(
            [
                StreamerInList(list_of_streamers=list_of_streamers, streamer_profile_id=profile_id)
                for profile_id in new_ids
            ],
            batch_size=BULK_BATCH_SIZE,
        )
    return Added(added=len(new_ids), already_in_list=len(asked) - len(new_ids), streamers_count=streamers_count)
