from django.contrib.postgres.fields import ArrayField
from django.db import models


class Game(models.Model):
    class Category(models.TextChoices):
        # For newly detected game ID we insert 'placeholder' with the category 'new' - at this point we do not know if the
        # game ID has a valid IGDB game ID. We need the 'placeholder' to be assigned for the stream that introduced it during poll.
        NEW = "new", "New"

        # To get 'isgame' category the game must to have non-empty 'igdb_id' during data enrichment via Helix API.
        ISGAME = "isgame", "Is Game"

        # If game does not have 'igdb_id' during data enrichment via Helix API, then it is non-game Helix API category.
        # We still keep the game entry for future usage (other streams also may use this Helix API category).
        ISNONGAME = "isnongame", "Is non-Game"

    genres = models.ManyToManyField(
        "streams.GameGenre",
        related_name="games",
        blank=True,
    )

    host_game_id = models.BigIntegerField(
        unique=True,
        help_text="An unique identifier for mapping data from Helix API response - defined by Helix API response."
            " Set once at time of creation (the 'get streams' endpoint)."
    )

    igdb_game_id = models.BigIntegerField(
        blank=True,
        default=0,
        help_text="An unique identifier for mapping data from IGDB API response - defined by Helix API response."
            " Empty until updated during game data enrichment from Helix API (the 'get games' endpoint) - empty if not exists."
    )

    host_name = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Game readable name - defined by host. Empty until enriched from IGDB."
    )

    host_summary = models.TextField(
        blank=True,
        default="",
        help_text="Game description - defined by host. Empty until enriched from IGDB."
    )

    host_url = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        help_text="Source URL to the dedicated page of the game - defined by host. Empty until enriched from IGDB."
    )

    release_date = models.DateField(
        null=True,
        blank=True,
        help_text="First release date - defined by IGDB. Empty until enriched, and for a game IGDB has no date for.",
    )

    category = models.CharField(
        max_length=16,
        default=Category.NEW,
        choices=Category.choices,
        help_text="Current status of the game entry. 'New' on insertion, and either 'Is Game' or 'Is non-Game' on data enrichment."
    )

    # The facts the game pages show about the game itself, from IGDB. enrich_igdb_games reads
    # them with the rest and reads them again once they're FACTS_MAX_AGE old, since a game can
    # come to Steam or to a new platform after its release.

    developers = ArrayField(
        models.CharField(max_length=255),
        blank=True,
        default=list,
        help_text="The companies IGDB credits as its developers, in the order they were added to it.",
    )

    publishers = ArrayField(
        models.CharField(max_length=255),
        blank=True,
        default=list,
        help_text="The companies IGDB credits as its publishers, in the order they were added to it.",
    )

    platforms = ArrayField(
        models.CharField(max_length=64),
        blank=True,
        default=list,
        help_text="The platforms it came out on, by IGDB's names, alphabetically.",
    )

    steam_app_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Its app on Steam, from the store page IGDB links it to; empty when IGDB links none."
            " The Steam readings ask Steam about this app.",
    )

    website_url = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        help_text="Its official website, as IGDB lists it; empty when it lists none.",
    )

    facts_read_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the facts above were last read from IGDB; empty until they first are.",
    )

    class Meta:
        indexes = [
            models.Index(fields=["category"], name="game_category_idx"),
        ]
