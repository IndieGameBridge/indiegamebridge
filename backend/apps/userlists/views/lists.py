"""The owner's lists of streamers: read them for the dashboard, or create one - from a search, or empty."""

from django.http import QueryDict
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from apps.streams.search import StreamerSearch
from apps.userlists.lists import (
    TooManyLists,
    check_room_for_a_list,
    clean_description,
    clean_title,
    create_list,
    lists_of,
)
from apps.userlists.models import UserLabelForListOfStreamers


@method_decorator(csrf_protect, name="dispatch")
class ListsView(APIView):
    """The signed-in user's lists of streamers.

    GET returns all of them, newest first, for the dashboard's cards and the
    add-to-list menus. With ?contains=<profile id> each list also says whether
    it holds that streamer; every list is still returned. POST saves the
    streamers matching a search as a new list, or - sent without a search -
    starts an empty one for adding streamers to by hand.

    POST carries the search's query string rather than thousands of ids: the ids
    would not fit in a URL, and re-running the search server-side keeps one
    definition of what the filters mean. The trade is that the stats table
    rebuilds roughly daily, so a list saved long after the page was rendered can
    differ from it by a row or two.
    """

    permission_classes = [IsAuthenticated]
    # Tighter than the global per-user ceiling, and spent by POST only: one call
    # re-runs the search and writes up to MAX_RESULTS rows, making it the
    # heaviest write in the app.
    throttle_scope = "userlists_write"

    def get_throttles(self):
        # Reads stay on the global ceiling, so loading the dashboard never counts
        # against saving a list.
        if self.request.method == "POST":
            return [UserRateThrottle(), ScopedRateThrottle()]
        return [UserRateThrottle()]

    def get(self, request):
        raw_contains = request.GET.get("contains")
        contains = None
        if raw_contains is not None:
            try:
                contains = int(raw_contains)
            except ValueError:
                return self._bad_request({"contains": "Expected a streamer id."})
        lists_of_streamers = lists_of(request.user, holding=contains)

        return Response({
            "lists": [
                {
                    "id": one_list.id,
                    "title": one_list.title,
                    "description": one_list.description,
                    "labels": [
                        {"id": label.id, "title": label.title, "color": label.color}
                        for label in one_list.labels.all()
                    ],
                    # Anonymized entries count too: the list still holds them,
                    # notes and all.
                    "streamers_count": one_list.streamers_count,
                    "created_at": one_list.created_at.isoformat(),
                    **(
                        {"contains": one_list.contains_streamer}
                        if raw_contains is not None
                        else {}
                    ),
                }
                for one_list in lists_of_streamers
            ],
        })

    def post(self, request):
        title, error = clean_title(request.data)
        if error:
            return self._bad_request(error)
        description, error = clean_description(request.data)
        if error:
            return self._bad_request(error)

        # No search at all starts an empty list, made by hand. An empty string is
        # still a search: the default one a bare /streamers page runs and saves.
        raw_search = request.data.get("search")
        if raw_search is not None and not isinstance(raw_search, str):
            return self._bad_request({"search": "Expected the search's query string."})

        labels, label_error = self._resolve_labels(request)
        if label_error:
            return self._bad_request(label_error)

        try:
            # Before the search, which is the costly part.
            check_room_for_a_list(request.user)
            if raw_search is None:
                # Nothing to refresh from later, which is what tells the two kinds apart.
                search_filters, profile_ids = {}, []
            else:
                search = StreamerSearch.from_query_params(QueryDict(raw_search))
                search_filters, profile_ids = search.explicit_filters(), search.profile_ids()
            list_of_streamers = create_list(
                request.user, title, description,
                search_filters=search_filters, profile_ids=profile_ids, labels=labels,
            )
        except TooManyLists as exc:
            return self._bad_request({"detail": str(exc)})

        return Response(
            {
                "id": list_of_streamers.id,
                "title": list_of_streamers.title,
                "streamers_count": list_of_streamers.streamers_count,
            },
            status=status.HTTP_201_CREATED,
        )

    def _resolve_labels(self, request) -> tuple[list, dict | None]:
        """The owner's labels for the given ids, or an error describing what's wrong.

        A label belonging to someone else and a label that doesn't exist get the
        same answer, so this can't be used to probe for other users' label ids.
        """
        raw = request.data.get("labels") or []
        if not isinstance(raw, list):
            return [], {"labels": "Expected a list of label ids."}

        label_ids = set()
        for one_raw in raw:
            # bool is an int subclass, and True would otherwise resolve to id 1.
            if isinstance(one_raw, bool) or not isinstance(one_raw, int):
                return [], {"labels": "Expected a list of label ids."}
            label_ids.add(one_raw)

        if not label_ids:
            return [], None

        labels = list(
            UserLabelForListOfStreamers.objects.filter(owner=request.user, id__in=label_ids)
        )
        if len(labels) != len(label_ids):
            return [], {"labels": "Unknown label."}
        return labels, None

    @staticmethod
    def _bad_request(payload: dict) -> Response:
        return Response(payload, status=status.HTTP_400_BAD_REQUEST)
