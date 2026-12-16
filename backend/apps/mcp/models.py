"""The MCP server's records: the AI apps that registered, each sign-in's one-time code, each
user's connected apps with their tokens, and the tool calls the apps made.

Tokens, codes and secrets are kept as SHA-256 hashes only, so the database never holds one that
works.
"""

from django.conf import settings
from django.db import models

from apps.users.sittings import record_in_sitting


class McpToolCall(models.Model):
    """One tool call an AI app made for a signed-in user: which tool, from which app, what it
    asked and how many results it got.

    Kept to see whether and how the MCP server gets used. Like the site's searches, it names no
    one: a person's calls close together share a sitting (see apps.users.sittings). A streamer's
    profile looked up keeps neither the login asked for nor the streamer, only whether one was
    found, as the site's streamer lookups do. A call on the user's lists keeps none of what it
    was given either, neither a list's title or note nor the streamers, only how many it read or
    added. The server records each call of a user who allows feature-usage tracking. Deleted
    after 12 months.
    """

    sitting = models.PositiveBigIntegerField(
        help_text="The sitting the call was part of, numbered by its first call.",
    )

    tool = models.CharField(
        max_length=50,
        help_text="The tool called.",
    )

    app = models.CharField(
        max_length=100,
        help_text="The app that called it, by the name it registered with.",
    )

    arguments = models.JSONField(
        default=dict,
        blank=True,
        help_text="What the call asked, as the app sent it; nothing for a streamer's profile or the user's lists.",
    )

    results = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="How many results a search found, all pages together; how many lists, or streamers in a list,"
            " were read, or streamers added to one; 1 for a page or profile found. Empty when the tool couldn't"
            " answer.",
    )

    error = models.CharField(
        max_length=300,
        blank=True,
        default="",
        help_text="What the tool answered instead, when it couldn't answer.",
    )

    staff = models.BooleanField(
        default=False,
        help_text="Whether a staff member's app called it, so the site's own use can be left out.",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
        help_text="When the call ran (stored in UTC).",
    )

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "MCP tool call"
        verbose_name_plural = "MCP tool calls"
        indexes = [
            # A sitting's calls in order: the admin's numbering.
            models.Index(fields=["sitting", "created_at"], name="mcp_toolcall_sitting_idx"),
        ]

    def __str__(self):
        return f"{self.tool} @ {self.created_at:%Y-%m-%d %H:%M:%S} UTC"

    @classmethod
    def record(cls, user, **fields):
        """Store a call without its user. Every call counts: an app calls a tool on purpose."""
        return record_in_sitting(cls, "mcp-tool-call", user, **fields)


class McpClient(models.Model):
    """An AI app that registered itself to sign users in: Claude, ChatGPT, a code editor.

    Any app can register, with no form to fill in (OAuth dynamic client registration), so its
    name is only its own claim: the sign-in page shows it beside the address the app sends the
    user back to.
    """

    client_id = models.CharField(
        max_length=64,
        unique=True,
        help_text="The id the app signs in with.",
    )

    auth_method = models.CharField(
        max_length=30,
        help_text="How the app proves itself when it asks for tokens: none (its PKCE verifier alone), or its secret"
            " in the request's body (client_secret_post) or header (client_secret_basic).",
    )

    secret_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="SHA-256 of the app's secret; empty for an app with none.",
    )

    name = models.CharField(
        max_length=100,
        help_text="The app's name, as it gave it.",
    )

    redirect_uris = models.JSONField(
        default=list,
        help_text="Where the app may send a user back to after the sign-in.",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text="When it registered.",
    )

    class Meta:
        verbose_name = "AI app"
        verbose_name_plural = "AI apps"

    def __str__(self):
        return self.name


class McpConnection(models.Model):
    """One user's AI app, connected: made when the user allows the app on the sign-in page, and
    ended by a disconnect, from the user's account page or the admin, or by its sign-in expiring
    unused. An ended one is deleted 12 months later (delete_expired_personal_data).

    It holds the connection's current access and refresh tokens. Each refresh replaces both, and
    the refresh token just replaced is kept, so it can't be used again by someone else unseen.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mcp_connections",
    )

    client = models.ForeignKey(
        McpClient,
        on_delete=models.CASCADE,
        related_name="connections",
    )

    scope = models.CharField(
        max_length=200,
        help_text="What the user allowed the app to do.",
    )

    access_hash = models.CharField(
        max_length=64,
        unique=True,
        help_text="SHA-256 of the current access token.",
    )

    access_expires_at = models.DateTimeField()

    refresh_hash = models.CharField(
        max_length=64,
        unique=True,
        help_text="SHA-256 of the current refresh token.",
    )

    refresh_expires_at = models.DateTimeField()

    previous_refresh_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        help_text="SHA-256 of the refresh token the last refresh replaced. Used again after a short grace, it ends"
            " the connection: someone else may hold it.",
    )

    refreshed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the tokens were last refreshed.",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text="When the user allowed the app.",
    )

    last_used_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the app last called the MCP server, to the minute.",
    )

    revoked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the connection was ended; empty while it's on.",
    )

    class Meta:
        verbose_name = "connected AI app"
        verbose_name_plural = "connected AI apps"

    def __str__(self):
        return f"{self.client.name} for {self.user}"


class McpAuthorizationCode(models.Model):
    """A sign-in's one-time code: what the user allowed, for the app to trade, with its PKCE
    verifier, for the connection's first tokens, within minutes. A code traded twice ends the
    connection made from it."""

    code_hash = models.CharField(
        max_length=64,
        unique=True,
        help_text="SHA-256 of the code.",
    )

    client = models.ForeignKey(
        McpClient,
        on_delete=models.CASCADE,
        related_name="codes",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mcp_codes",
    )

    redirect_uri = models.TextField(
        help_text="Where the code was sent: the app must name the same address when it trades it.",
    )

    code_challenge = models.CharField(
        max_length=128,
        help_text="The app's PKCE challenge, which its verifier must match.",
    )

    scope = models.CharField(
        max_length=200,
    )

    expires_at = models.DateTimeField()

    used_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When it was traded; empty until then.",
    )

    connection = models.ForeignKey(
        McpConnection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The connection it was traded for.",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    def __str__(self):
        return f"McpAuthorizationCode({self.client.name}, {self.user})"
