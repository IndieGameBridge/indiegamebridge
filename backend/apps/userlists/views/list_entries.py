"""Add streamers to one of the owner's lists: one at a time, or every result of a search."""

from django.http import Http404, QueryDict
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from apps.streams.models import StreamerProfile
from apps.streams.search import StreamerSearch
from apps.userlists.lists import ListTooLong, add_streamers
from apps.userlists.models import UserListOfStreamers


@method_decorator(csrf_protect, name="dispatch")
class ListEntriesView(APIView):
    """POST adds streamers to the end of the owner's list.

    The body names one streamer, {"profile_id": id}, as a result row or a
    profile page does, or a whole search, {"search": "<query string>"}, re-run
    here the way saving a search as a new list re-runs it.

    Streamers already in the list are skipped, so adding one twice is harmless,
    and the answer says how many were new. An add that would take the list past
    its most streamers is refused whole rather than cut short, since which
    results made it in would be arbitrary (apps.userlists.lists.add_streamers).
    Another user's list is a 404, the same as a missing one.
    """

    permission_classes = [IsAuthenticated]
    throttle_scope = "userlists_write"

    def get_throttles(self):
        # One streamer is a light write. A search is re-run and can write
        # MAX_RESULTS rows, so it spends the budget saving a new list does.
        if "search" in self.request.data:
            return [UserRateThrottle(), ScopedRateThrottle()]
        return [UserRateThrottle()]

    def post(self, request, list_id):
        profile_ids, error = self._profile_ids_to_add(request.data)
        if error:
            return Response(error, status=status.HTTP_400_BAD_REQUEST)

        try:
            added = add_streamers(request.user, list_id, profile_ids)
        except UserListOfStreamers.DoesNotExist:
            raise Http404
        except ListTooLong as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            "added": added.added,
            "already_in_list": added.already_in_list,
            "streamers_count": added.streamers_count,
        })

    @staticmethod
    def _profile_ids_to_add(data) -> tuple[list[int], dict | None]:
        """The streamers a request asks to add, in order, or the 400 payload saying what's wrong."""
        if ("profile_id" in data) == ("search" in data):
            return [], {"detail": "Send either a streamer or a search."}

        if "search" in data:
            raw_search = data["search"]
            if not isinstance(raw_search, str):
                return [], {"search": "Expected the search's query string."}
            return StreamerSearch.from_query_params(QueryDict(raw_search)).profile_ids(), None

        profile_id = data["profile_id"]
        # bool is an int subclass, and True would otherwise resolve to id 1.
        if isinstance(profile_id, bool) or not isinstance(profile_id, int):
            return [], {"profile_id": "Expected a streamer id."}
        # Gone once the streamer opted out, possibly after the page was rendered.
        if not StreamerProfile.objects.filter(id=profile_id).exists():
            return [], {"profile_id": "This streamer is no longer available."}
        return [profile_id], None
