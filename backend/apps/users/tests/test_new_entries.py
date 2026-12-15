"""Tests for the numbers of new entries beside the lists' names in the admin's menus."""

import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.template import Context, Template
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.contact.models import ContactMessage
from apps.exports.models import Export
from apps.jobs.models import JobRun
from apps.mcp.models import McpToolCall
from apps.userlists.models import UserListOfStreamers
from apps.users.models import (
    AdminListVisit,
    GameSearchSnapshot,
    LoginSnapshot,
    SearchSnapshot,
    StreamerLookupSnapshot,
    TwitchExclusion,
)

User = get_user_model()

# The counted lists: their row's id in the menus, and the name their visits are kept under.
COUNTED = {
    "contact-contactmessage": "contact.contactmessage",
    "exports-export": "exports.export",
    "userlists-userlistofstreamers": "userlists.userlistofstreamers",
    "users-user": "users.user",
    "users-loginsnapshot": "users.loginsnapshot",
    "users-searchsnapshot": "users.searchsnapshot",
    "users-gamesearchsnapshot": "users.gamesearchsnapshot",
    "users-streamerlookupsnapshot": "users.streamerlookupsnapshot",
    "users-twitchexclusion": "users.twitchexclusion",
    "mcp-mcptoolcall": "mcp.mcptoolcall",
}


def numbers(response) -> dict[str, str]:
    """The number beside each list's name, by the row's id: {"contact-contactmessage": "2"}."""
    return dict(re.findall(
        r'<th scope="row" id="([\w-]+)">\s*<a [^>]*>[^<]*</a> <span class="new-entries" title="[^"]*">([\d,]+)<',
        response.content.decode(),
    ))


class NewEntriesTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username="admin", password="unused")
        # This records a login by a staff member, which never counts.
        self.client.force_login(self.admin)
        self.index = reverse("admin:index")

    def opened(self, list_name, ago=timedelta(hours=1), user=None):
        """The user last opened the list `ago`."""
        AdminListVisit.objects.update_or_create(
            user=user or self.admin, list_name=list_name, defaults={"seen_at": timezone.now() - ago},
        )

    def message(self):
        return ContactMessage.objects.create(name="Ann", email="ann@example.com", message="Hello")

    def test_a_list_counts_from_when_the_admin_first_shows_it(self):
        self.message()
        self.assertEqual(numbers(self.client.get(self.index)), {})
        self.assertEqual(
            set(AdminListVisit.objects.filter(user=self.admin).values_list("list_name", flat=True)),
            set(COUNTED.values()),
        )
        start = AdminListVisit.objects.get(user=self.admin, list_name="contact.contactmessage").seen_at
        later = self.message()
        ContactMessage.objects.filter(pk=later.pk).update(created_at=start + timedelta(seconds=1))
        self.assertEqual(numbers(self.client.get(self.index)), {"contact-contactmessage": "1"})

    def test_each_counted_list_shows_its_new_entries(self):
        for list_name in COUNTED.values():
            self.opened(list_name)
        reader = User.objects.create_user(username="reader")
        self.message()
        Export.objects.create(user=reader, source=Export.Source.SEARCH, file_format=Export.FileFormat.CSV, rows=5)
        UserListOfStreamers.objects.create(owner=reader, title="shooters")
        LoginSnapshot.objects.create(user=reader)
        SearchSnapshot.objects.create(sitting=1, filters={}, matches=0)
        GameSearchSnapshot.objects.create(sitting=1, filters={}, matches=0)
        StreamerLookupSnapshot.objects.create(sitting=1, outcome=StreamerLookupSnapshot.Outcome.FOUND)
        TwitchExclusion.objects.create(twitch_id=123)
        McpToolCall.objects.create(sitting=1, tool="search_games", app="Claude")
        self.assertEqual(numbers(self.client.get(self.index)), {row: "1" for row in COUNTED})

    def test_what_staff_members_do_doesnt_count(self):
        for list_name in COUNTED.values():
            self.opened(list_name)
        colleague = User.objects.create_user(username="colleague", is_staff=True)
        Export.objects.create(user=self.admin, source=Export.Source.SEARCH, file_format=Export.FileFormat.CSV, rows=5)
        UserListOfStreamers.objects.create(owner=colleague, title="mine")
        LoginSnapshot.objects.create(user=colleague)
        SearchSnapshot.objects.create(sitting=1, filters={}, matches=0, staff=True)
        GameSearchSnapshot.objects.create(sitting=1, filters={}, matches=0, staff=True)
        StreamerLookupSnapshot.objects.create(sitting=1, outcome=StreamerLookupSnapshot.Outcome.FOUND, staff=True)
        McpToolCall.objects.create(sitting=1, tool="search_games", app="Claude", staff=True)
        self.assertEqual(numbers(self.client.get(self.index)), {})

    def test_the_side_menu_shows_them_on_other_pages(self):
        self.opened("contact.contactmessage")
        self.message()
        self.message()
        response = self.client.get(reverse("admin:jobs_jobrun_changelist"))
        self.assertEqual(numbers(response), {"contact-contactmessage": "2"})
        self.assertContains(
            response,
            '<span class="new-entries" title="2 new since you last opened this list">2'
            '<span class="visually-hidden"> new</span></span>',
            html=True,
        )

    def test_opening_the_list_clears_its_number(self):
        self.opened("contact.contactmessage")
        self.message()
        before = timezone.now()
        # Its own side menu has no number for it either.
        self.assertEqual(numbers(self.client.get(reverse("admin:contact_contactmessage_changelist"))), {})
        seen_at = AdminListVisit.objects.get(user=self.admin, list_name="contact.contactmessage").seen_at
        self.assertGreaterEqual(seen_at, before)
        self.assertEqual(numbers(self.client.get(self.index)), {})

    def test_picking_from_a_popup_leaves_the_number(self):
        self.opened("users.user")
        User.objects.create_user(username="reader")
        self.assertEqual(self.client.get(reverse("admin:users_user_changelist"), {"_popup": "1"}).status_code, 200)
        self.assertEqual(numbers(self.client.get(self.index)), {"users-user": "1"})

    def test_each_staff_member_has_numbers_of_their_own(self):
        colleague = User.objects.create_user(username="colleague", is_staff=True, is_superuser=True)
        self.opened("contact.contactmessage")
        self.opened("contact.contactmessage", user=colleague)
        self.message()
        self.client.force_login(colleague)
        self.client.get(reverse("admin:contact_contactmessage_changelist"))
        self.client.force_login(self.admin)
        self.assertEqual(numbers(self.client.get(self.index)), {"contact-contactmessage": "1"})

    def test_other_lists_arent_counted(self):
        self.client.get(self.index)
        JobRun.objects.create(job="fetch_twitch_streams", started_at=timezone.now())
        self.client.get(reverse("admin:jobs_jobrun_changelist"))
        self.assertFalse(AdminListVisit.objects.filter(list_name="jobs.jobrun").exists())
        self.assertEqual(numbers(self.client.get(self.index)), {})

    def test_a_number_that_cant_be_read_leaves_the_page_working(self):
        self.opened("contact.contactmessage")
        self.message()
        with mock.patch(
            "apps.users.new_entries.NewEntriesAdminMixin.new_entries_since", side_effect=DatabaseError("gone"),
        ):
            response = self.client.get(self.index)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(numbers(response), {})

    def test_a_big_number_reads_with_commas(self):
        template = Template(
            '{% load new_entries %}{% new_entries "contact" "ContactMessage" as new %}{{ new.number }} | {{ new.title }}'
        )
        with mock.patch("apps.users.templatetags.new_entries.new_entries_count", return_value=1234) as count:
            text = template.render(Context({"request": RequestFactory().get("/admin/")}))
        self.assertEqual(count.call_args.args[1], ContactMessage)
        self.assertEqual(text, "1,234 | 1,234 new since you last opened this list")
