import logging

from django.http import Http404
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from apps.pages.models import CachedPage
from apps.streams.distribution import StreamersDistribution
from apps.streams.game_pages import page_content
from apps.streams.game_search import PAGE_SIZE as GAME_PAGE_SIZE, GameSearch
from apps.streams.models import GamePage
from apps.streams.profile import StreamerProfileStreams
from apps.streams.search import PAGE_SIZE as SEARCH_PAGE_SIZE, StreamerSearch
from apps.streams.streamer_lookup import profile_for_login, twitch_login_from
from apps.streams.under_streamed import read_list
from apps.users.authentication import OptionalJWTCookieAuthentication
from apps.users.models import AccountSettings, GameSearchSnapshot, SearchSnapshot, StreamerLookupSnapshot
from core.utils.paging import page_of

logger = logging.getLogger(__name__)


def _record_usage(request, what: str, record) -> None:
    """Feature-usage tracking: `record(user)` stores a usage record, for a signed-in user who
    allows it, and never at the cost of the response. `what` names it in the log."""
    user = request.user
    if not user.is_authenticated:
        return
    try:
        if AccountSettings.tracking_allowed(user):
            record(user)
    except Exception:
        logger.exception("Failed to record %s for %s", what, user)


class CachedPageContentView(APIView):
    """Public read-only endpoint that returns the JSON payload of a cached page by key."""

    def get(self, request, key):
        page_parts = {
            p.key: p
            for p in CachedPage.objects.filter(key__in=[key, "page_header", "page_footer"])
        }
        page = page_parts.get(key)
        if page is None:
            raise Http404
        
        if key == "streamer_profile":
            streamer_profile = profile_for_login(request.GET.get("twitch_login", ""))
            page.content["title"] = page.content["title"].replace(
                "%streamer_display_name%",
                streamer_profile.host_display_name if streamer_profile else "Not found",
            )
            payload = StreamerProfileStreams(streamer_profile).results() if streamer_profile else {"streams": [], "stats": None}
            page.content["streams"] = payload["streams"]
            page.content["stats"] = payload["stats"]
            # Absent from profile-cache entries written before the months were added; those drop
            # out within the hour.
            page.content["months"] = payload.get("months", [])
            # What the page's "Add to list" sends; None when there's no such streamer.
            page.content["profile_id"] = streamer_profile.id if streamer_profile else None

        header = page_parts.get("page_header")
        footer = page_parts.get("page_footer")
        page.content["header_content"] = header.content if header else None
        page.content["footer_content"] = footer.content if footer else None

        # Real cache-refresh time (bumped on every rebuild), so callers like the
        # sitemap can report an accurate <lastmod> instead of a build timestamp.
        page.content["updated_at"] = page.updated_at.isoformat()

        return Response(page.content)


class StreamerSearchView(APIView):
    """Run a streamer search.

    Query params mirror the form field names. Multi-valued params (e.g. genre,
    week_days) can be repeated: ?week_days=1&week_days=5. Missing params fall
    back to StreamerSearch.default_filters(). p is the page.

    A signed-in user's search is recorded from its first page, as a SearchSnapshot that
    doesn't name them.
    """

    # The page forwards the user's cookies; one that doesn't validate reads as logged out.
    authentication_classes = [OptionalJWTCookieAuthentication]

    # Stricter cap (the "search" rate), per user when signed in and per IP otherwise, on top
    # of the global anon/user ceiling, since each search runs a fresh filtered Postgres query. Listing
    # throttle_classes here replaces the project defaults, so the global
    # classes are re-included alongside the scoped one.
    throttle_classes = [AnonRateThrottle, UserRateThrottle, ScopedRateThrottle]
    throttle_scope = "search"

    def get(self, request):
        # Param handling lives on StreamerSearch so that saving a search as a
        # list goes through exactly the same rules.
        search = StreamerSearch.from_query_params(request.GET)
        total = search.total()
        page, pages = page_of(request.GET.get("p"), total, SEARCH_PAGE_SIZE)
        results = search.results(offset=(page - 1) * SEARCH_PAGE_SIZE, limit=SEARCH_PAGE_SIZE)
        # Paging on through a search isn't a new one. The match count is the one total() ran.
        if page == 1:
            _record_usage(
                request, "a search", lambda user: SearchSnapshot.record(user, search.explicit_filters(), search.matches()),
            )
        return Response({
            "filters": search.filters,
            # The game a game page's link narrowed the search to, for the results to name; None
            # without one.
            "game": search.game(),
            "results": results,
            "total": total,
            "page": page,
            "pages": pages,
            "page_size": SEARCH_PAGE_SIZE,
        })


class StreamerLookupView(APIView):
    """Find a streamer's profile by their Twitch login or channel link, for the Home page's finder.

    Public, so a logged-out visitor learns whether there's a profile before signing in to see
    it. It answers with the login and display name only, never a streamer's numbers.

    A signed-in user's lookup is recorded as a StreamerLookupSnapshot: whether it found someone,
    but neither whom nor who asked.
    """

    # The browser's call carries the user's cookies; one that doesn't validate reads as logged
    # out, so a stale access token can't get in its way.
    authentication_classes = [OptionalJWTCookieAuthentication]

    def get(self, request):
        login = twitch_login_from(request.GET.get("q", ""))
        profile = profile_for_login(login) if login else None
        outcome = (
            StreamerLookupSnapshot.Outcome.NOT_A_LOGIN if login is None
            else StreamerLookupSnapshot.Outcome.FOUND if profile
            else StreamerLookupSnapshot.Outcome.NOT_FOUND
        )
        _record_usage(request, "a streamer lookup", lambda user: StreamerLookupSnapshot.record(user, outcome))
        return Response({
            # False when the text holds no Twitch login at all, such as a YouTube link.
            "valid": login is not None,
            "profile": {"login": profile.host_login, "display_name": profile.host_display_name} if profile else None,
        })


class GameSearchView(APIView):
    """Run a search of the Games page.

    Query params mirror the form field names; p is the page. Public, and cheap: a list's
    order is stored, so this walks down one list.

    A signed-in user's search is recorded from its first page, as a GameSearchSnapshot that
    doesn't name them.
    """

    # The page forwards the user's cookies; one that doesn't validate reads as logged out.
    authentication_classes = [OptionalJWTCookieAuthentication]

    def get(self, request):
        search = GameSearch.from_query_params(request.GET)
        total = search.total()
        page, pages = page_of(request.GET.get("p"), total, GAME_PAGE_SIZE)
        results = search.results(offset=(page - 1) * GAME_PAGE_SIZE, limit=GAME_PAGE_SIZE)
        # Paging on through a search isn't a new one.
        if page == 1:
            _record_usage(request, "a game search", lambda user: GameSearchSnapshot.record(
                user, search.explicit_filters(), total, [row["name"] for row in results],
            ))
        return Response({
            "filters": search.filters,
            "results": results,
            "total": total,
            "page": page,
            "pages": pages,
            "page_size": GAME_PAGE_SIZE,
            "newest_hour": search.newest_hour(),
        })


class GameHoursView(APIView):
    """One game's chart: its streams in each hour, per language, for one streamer size."""

    def get(self, request, game_id):
        return Response(GameSearch.hours_of_game(game_id, request.GET.get("peak")))


class GamePageView(APIView):
    """A game's public page, /game/<slug>, from its GamePage row. A page once made always answers,
    even with nobody streaming the game lately; only an address never given out is a 404."""

    # Search engines read thousands of these one after another, and each is a few indexed reads:
    # a ceiling of its own, in place of the general one per visitor.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "game_pages"

    def get(self, request, slug):
        page = GamePage.objects.select_related("game").filter(slug=slug).first()
        if page is None:
            raise Http404
        footer = CachedPage.objects.filter(key="page_footer").first()
        return Response(page_content(page) | {
            "footer_content": footer.content if footer else None,
            "updated_at": page.updated_at.isoformat(),
        })


class UnderStreamedGamesView(APIView):
    """One list of the under-streamed games: a page language's and evening window's top games, or its
    indie ones, for /games/under-streamed. Public, like the game pages: it holds numbers of games,
    nothing about a streamer.

    lang, window and indie=1 pick the list; a language or window the pages don't offer reads as the
    default, English and the language's main window.
    """

    def get(self, request):
        listing = read_list(request.GET.get("lang"), request.GET.get("window"), request.GET.get("indie") == "1")
        return Response({
            "language": listing.language,
            "window": listing.window,
            "indie": listing.indie_only,
            "total": listing.total,
            "about": listing.about,
            "games": listing.games,
        })


class GamePagesView(APIView):
    """Every game page, the most streamed first, for the sitemap and llms.txt."""

    def get(self, request):
        pages = (
            GamePage.objects
            .order_by("-streamers", "slug")
            .values_list("slug", "name", "game__host_name")
        )
        return Response({"pages": [{"slug": slug, "name": name or host_name} for slug, name, host_name in pages]})


class StreamersDistributionView(APIView):
    """Public read-only endpoint returning the cached global peak-viewer distribution.

    The cache is built by the refresh_distribution command; until it has run there's
    nothing to serve, so we 404 (the frontend widget then simply doesn't render).
    """

    def get(self, request):
        payload = StreamersDistribution().results()
        if payload is None:
            raise Http404
        return Response(payload)
