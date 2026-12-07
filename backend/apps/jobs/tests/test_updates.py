"""Tests for the update check (apps/jobs/updates.py), the check_updates job, the admin's
Updates page and the notice every admin page shows."""

import io
import json
import tempfile
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from unittest import mock

import httpx
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.jobs.management.commands.check_updates import KEEP_CHECKS, save_check
from apps.jobs.models import DismissedAdvisory, JobRun, UpdateCheck
from apps.jobs.updates import (
    IMPORTANT,
    NPM,
    OPTIONAL,
    PLAN,
    PYPI,
    Package,
    Product,
    UpdateSources,
    check,
    frontend_packages,
    is_newer,
    pinned_python_packages,
    version_key,
)
from apps.jobs.updates_page import notice, start_check, started_from, started_param, updates_page

User = get_user_model()

NOW = datetime(2026, 12, 7, 6, 50, tzinfo=dt_timezone.utc)
TODAY = NOW.date()

DJANGO = Package(PYPI, "Django", "6.0.10")
REQUESTS = Package(PYPI, "requests", "2.32.0")
NEXT = Package(NPM, "next", "16.4.6")
WRANGLER = Package(NPM, "wrangler", "4.162.0", build_only=True)


def _advisory(advisory_id, package, fixed=(), ecosystem=PYPI, aliases=(), severity="", **extra):
    return {
        "id": advisory_id,
        "aliases": list(aliases),
        "summary": f"Summary of {advisory_id}",
        "database_specific": {"severity": severity} if severity else {},
        "affected": [{
            "package": {"ecosystem": ecosystem, "name": package},
            "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, *({"fixed": v} for v in fixed)]}],
        }],
        **extra,
    }


class FakeSources:
    """Answers the check's lookups from dicts; a lookup missing from them fails."""

    def __init__(self, ids=None, advisories=None, newest=None, releases=None, osv_fails=False):
        self.ids = ids or {}
        self.advisories = advisories or {}
        self.newest = newest or {}
        self.release_lines = releases or {}
        self.osv_fails = osv_fails

    def advisory_ids(self, packages):
        if self.osv_fails:
            raise httpx.ConnectError("OSV is down")
        return [self.ids.get(package.name, []) for package in packages]

    def advisory(self, advisory_id):
        if advisory_id not in self.advisories:
            raise httpx.ConnectError("timed out")
        return self.advisories[advisory_id]

    def newest_version(self, package):
        if package.name not in self.newest:
            raise httpx.ConnectError("timed out")
        return self.newest[package.name]

    def releases(self, product):
        return self.release_lines[product.slug]


def _run(sources, python=(DJANGO,), pinned=("django",), frontend=(), listed=None, products=()):
    return check(sources, list(python), set(pinned), list(frontend), listed or {}, list(products), TODAY)


class VersionTests(SimpleTestCase):
    def test_versions_sort_as_releases_do(self):
        ordered = ["1.0.dev1", "1.0a1", "1.0b2", "1.0rc1", "1.0", "1.0.post1", "1.0.1", "1.0.10", "1.1", "2.0.0-beta.1", "2.0.0"]
        self.assertEqual(sorted(reversed(ordered), key=version_key), ordered)

    def test_trailing_zeros_and_local_labels_dont_count(self):
        self.assertEqual(version_key("1.0"), version_key("1.0.0"))
        self.assertEqual(version_key("2.1.0+cu118"), version_key("2.1"))
        self.assertTrue(is_newer("6.0.11", "6.0.10"))
        self.assertFalse(is_newer("6.0.9", "6.0.10"))

    def test_a_version_it_cant_read_sorts_first_without_failing(self):
        self.assertTrue(is_newer("0.1", "unknown"))


class PinnedPackagesTests(SimpleTestCase):
    def test_reads_the_pins_and_the_files_included(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "base.txt").write_text(
                "Django==6.0.10\ndjango-allauth[socialaccount]==65.16.1\n# a comment\nPyJWT==2.15.1  # pinned\n",
                encoding="utf-8",
            )
            Path(folder, "production.txt").write_text("-r base.txt\ngunicorn==23.0.0\nloose>=1\n", encoding="utf-8")

            pinned = pinned_python_packages(Path(folder, "production.txt"))

        self.assertEqual(pinned, {"django", "django-allauth", "pyjwt", "gunicorn"})


class FrontendPackagesTests(SimpleTestCase):
    def _read(self, packages):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "package-lock.json")
            path.write_text(json.dumps({"lockfileVersion": 3, "packages": packages}), encoding="utf-8")
            return frontend_packages(path)

    def test_each_version_once_and_the_listed_ones_by_name(self):
        found, listed = self._read({
            "": {"name": "frontend", "dependencies": {"next": "^16.4.6"}, "devDependencies": {"wrangler": "^4"}},
            "node_modules/next": {"version": "16.4.6"},
            "node_modules/wrangler": {"version": "4.162.0", "dev": True},
            "node_modules/postcss": {"version": "8.4.31"},
            "node_modules/next/node_modules/postcss": {"version": "8.4.31"},
            "node_modules/wrangler/node_modules/esbuild": {"version": "0.25.4", "dev": True},
            "node_modules/frontend-link": {"link": True, "resolved": "x"},
        })

        self.assertEqual(found, [
            Package(NPM, "esbuild", "0.25.4", True),
            Package(NPM, "next", "16.4.6", False),
            Package(NPM, "postcss", "8.4.31", False),
            Package(NPM, "wrangler", "4.162.0", True),
        ])
        self.assertEqual(listed, {"next": Package(NPM, "next", "16.4.6", False), "wrangler": WRANGLER})

    def test_a_version_the_site_runs_isnt_build_only_where_the_build_also_lists_it(self):
        found, _ = self._read({
            "": {"name": "frontend"},
            "node_modules/a/node_modules/semver": {"version": "7.6.0", "dev": True},
            "node_modules/semver": {"version": "7.6.0"},
        })

        self.assertEqual(found, [Package(NPM, "semver", "7.6.0", False)])


class CheckTests(SimpleTestCase):
    def test_an_advisory_with_a_fix_is_important_under_its_github_id(self):
        sources = FakeSources(
            ids={"Django": ["PYSEC-2026-9", "GHSA-aaaa-bbbb-cccc"]},
            advisories={
                "PYSEC-2026-9": _advisory("PYSEC-2026-9", "django", ["5.2.20", "6.0.11"], aliases=["CVE-2026-1"]),
                "GHSA-aaaa-bbbb-cccc": _advisory(
                    "GHSA-aaaa-bbbb-cccc", "Django", ["5.2.20", "6.0.11", "6.1.4"],
                    aliases=["CVE-2026-1", "PYSEC-2026-9"], severity="HIGH",
                ),
            },
            newest={"Django": "6.1.4"},
        )

        findings, problems = _run(sources)

        self.assertEqual(problems, [])
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["priority"], IMPORTANT)
        self.assertEqual(finding["advisory"], "GHSA-aaaa-bbbb-cccc")
        self.assertEqual(finding["cve"], "CVE-2026-1")
        self.assertEqual(finding["severity"], "HIGH")
        self.assertEqual(finding["fixed_in"], "6.0.11")
        self.assertEqual(finding["key"], "advisory:PyPI:django:GHSA-aaaa-bbbb-cccc")
        self.assertEqual(finding["url"], "https://osv.dev/vulnerability/GHSA-aaaa-bbbb-cccc")
        # The newer version isn't listed again as optional: the advisory says what to update to.
        self.assertFalse(any(finding["kind"] == "newer" for finding in findings))

    def test_no_fix_yet_and_build_only_packages_are_to_plan(self):
        sources = FakeSources(
            ids={"requests": ["GHSA-nofx-0000-0000"], "wrangler": ["GHSA-dev0-0000-0000"]},
            advisories={
                "GHSA-nofx-0000-0000": _advisory("GHSA-nofx-0000-0000", "requests", severity="LOW"),
                "GHSA-dev0-0000-0000": _advisory("GHSA-dev0-0000-0000", "wrangler", ["4.170.0"], ecosystem=NPM),
            },
        )

        findings, _ = _run(sources, python=[REQUESTS], pinned=(), frontend=[WRANGLER])

        self.assertEqual(
            [(finding["package"], finding["priority"], finding["fixed_in"]) for finding in findings],
            [("requests", PLAN, ""), ("wrangler", PLAN, "4.170.0")],
        )

    def test_a_fix_only_in_an_older_line_doesnt_count(self):
        sources = FakeSources(
            ids={"Django": ["GHSA-old0-0000-0000"]},
            advisories={"GHSA-old0-0000-0000": _advisory("GHSA-old0-0000-0000", "Django", ["5.2.20"])},
            newest={"Django": "6.0.10"},
        )

        findings, _ = _run(sources)

        self.assertEqual([(finding["priority"], finding["fixed_in"]) for finding in findings], [(PLAN, "")])

    def test_withdrawn_advisories_are_left_out_and_malicious_packages_are_important(self):
        sources = FakeSources(
            ids={"Django": ["GHSA-gone-0000-0000"], "evil": ["MAL-2026-1"]},
            advisories={
                "GHSA-gone-0000-0000": _advisory("GHSA-gone-0000-0000", "Django", ["6.0.11"], withdrawn="2026-12-01"),
                "MAL-2026-1": _advisory("MAL-2026-1", "evil", ecosystem=NPM),
            },
            newest={"Django": "6.0.10"},
        )

        findings, _ = _run(sources, frontend=[Package(NPM, "evil", "1.0.0")])

        self.assertEqual([(finding["package"], finding["priority"]) for finding in findings], [("evil", IMPORTANT)])

    def test_an_advisory_whose_details_fail_is_kept_to_plan_and_the_failure_listed(self):
        sources = FakeSources(ids={"Django": ["GHSA-fail-0000-0000"]}, newest={"Django": "6.0.10"})

        findings, problems = _run(sources)

        self.assertEqual([(finding["advisory"], finding["priority"]) for finding in findings], [("GHSA-fail-0000-0000", PLAN)])
        self.assertEqual(problems, ["OSV, GHSA-fail-0000-0000: ConnectError: timed out"])

    def test_newer_versions_of_pinned_and_listed_packages_are_optional(self):
        sources = FakeSources(newest={"Django": "6.1.4", "next": "16.5.1", "requests": "9.9.9"})

        findings, _ = _run(
            sources, python=[DJANGO, REQUESTS], pinned=("django",), frontend=[NEXT], listed={"next": NEXT},
        )

        self.assertEqual(
            [(finding["package"], finding["priority"], finding["newest"]) for finding in findings],
            [("Django", OPTIONAL, "6.1.4"), ("next", OPTIONAL, "16.5.1")],
        )

    def test_support_dates_by_how_soon_they_come(self):
        def line(name, ends, **extra):
            return {"name": name, "eolFrom": ends, "isEol": False, "latest": {"name": f"{name}.9"}, **extra}

        sources = FakeSources(releases={
            "django": [line("6.0", (TODAY + timedelta(days=144)).isoformat())],
            "python": [line("3.12", (TODAY + timedelta(days=700)).isoformat())],
            "nextjs": [line("16", (TODAY + timedelta(days=59)).isoformat())],
            "ubuntu": [line("22.04", "2026-11-30", isEol=True)],
            "postgresql": [line("15", "2027-11-11")],
        })
        products = [
            Product("django", "Django", "6.0.10", "6.0"),
            Product("python", "Python", "3.12.3", "3.12"),
            Product("nextjs", "Next.js", "16.4.6", "16"),
            Product("ubuntu", "Ubuntu", "22.04", "22.04"),
            Product("postgresql", "PostgreSQL", "16.11", "16"),
        ]

        findings, problems = _run(sources, python=(), pinned=(), products=products)

        self.assertEqual(
            [(finding["product"], finding["priority"], finding["ends"]) for finding in findings],
            [
                ("Next.js", IMPORTANT, "2027-02-04"),
                ("Ubuntu", IMPORTANT, "2026-11-30"),
                ("Django", PLAN, "2027-04-30"),
                ("Python", "", "2028-11-06"),
            ],
        )
        self.assertEqual(problems, ["endoflife.date, PostgreSQL: no release line 16"])

    def test_without_osv_the_check_fails(self):
        with self.assertRaises(httpx.ConnectError):
            _run(FakeSources(osv_fails=True))


class UpdateSourcesTests(SimpleTestCase):
    def test_asks_each_source_for_names_and_versions(self):
        seen = []

        def answer(request):
            seen.append(request)
            if request.url.path == "/v1/querybatch":
                queries = json.loads(request.content)["queries"]
                return httpx.Response(200, json={"results": [
                    {"vulns": [{"id": "GHSA-x", "modified": "2026-12-01T00:00:00Z"}]} if q["package"]["name"] == "next" else {}
                    for q in queries
                ]})
            if request.url.host == "pypi.org":
                return httpx.Response(200, json={"info": {"version": "6.1.4"}})
            if request.url.host == "registry.npmjs.org":
                return httpx.Response(200, json={"version": "1.20.20"})
            return httpx.Response(200, json={"result": {"releases": [{"name": "6.0"}]}})

        with UpdateSources(transport=httpx.MockTransport(answer)) as sources:
            ids = sources.advisory_ids([DJANGO, NEXT])
            self.assertEqual(ids, [[], ["GHSA-x"]])
            self.assertEqual(sources.newest_version(DJANGO), "6.1.4")
            self.assertEqual(sources.newest_version(Package(NPM, "@opennextjs/cloudflare", "1.20.17")), "1.20.20")
            self.assertEqual(sources.releases(Product("django", "Django", "6.0.10", "6.0")), [{"name": "6.0"}])

        self.assertEqual(json.loads(seen[0].content)["queries"][0], {
            "package": {"ecosystem": "PyPI", "name": "Django"}, "version": "6.0.10",
        })
        self.assertEqual(str(seen[2].url), "https://registry.npmjs.org/@opennextjs%2Fcloudflare/latest")
        self.assertEqual(str(seen[3].url), "https://endoflife.date/api/v1/products/django/")

    def test_an_answer_for_fewer_packages_than_asked_fails(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"results": [{}]}))
        with UpdateSources(transport=transport) as sources, self.assertRaises(ValueError):
            sources.advisory_ids([DJANGO, NEXT])


def _finding(key="advisory:PyPI:django:GHSA-a", priority=IMPORTANT, **extra):
    return {
        "key": key, "kind": "advisory", "priority": priority, "ecosystem": PYPI, "package": "Django",
        "installed": "6.0.10", "fixed_in": "6.0.11", "build_only": False, "advisory": key.rsplit(":", 1)[-1],
        "cve": "", "severity": "HIGH", "summary": "A summary", "url": "https://osv.dev/vulnerability/x", **extra,
    }


class SaveCheckTests(TestCase):
    def test_a_finding_keeps_the_time_it_was_first_found(self):
        save_check([_finding()], [], 60, 800, NOW - timedelta(days=1))
        check = save_check([_finding(), _finding(key="advisory:PyPI:django:GHSA-b")], [], 60, 800, NOW)

        self.assertEqual([finding["first_seen"] for finding in check.findings], [
            (NOW - timedelta(days=1)).isoformat(), NOW.isoformat(),
        ])

    def test_keeps_the_newest_checks_only(self):
        for day in range(KEEP_CHECKS + 2):
            save_check([], [], 1, 1, NOW - timedelta(days=KEEP_CHECKS + 2 - day))

        self.assertEqual(UpdateCheck.objects.count(), KEEP_CHECKS)
        self.assertEqual(UpdateCheck.objects.order_by("checked_at").first().checked_at, NOW - timedelta(days=KEEP_CHECKS))


class NoticeTests(TestCase):
    def test_nothing_to_say_while_all_is_well(self):
        save_check([_finding(priority=PLAN), _finding(key="newer:npm:next", priority=OPTIONAL)], [], 1, 1, NOW)

        self.assertIsNone(notice(now=NOW + timedelta(hours=3)))

    def test_names_the_important_updates(self):
        findings = [
            _finding(),
            _finding(key="advisory:PyPI:django:GHSA-b"),
            *(_finding(key=f"advisory:npm:{name}:GHSA-{name}", ecosystem=NPM, package=name) for name in ("next", "vite", "zod", "ws")),
        ]
        save_check(findings, [], 1, 1, NOW)

        self.assertEqual(notice(now=NOW)["text"], "Important updates: Django, next, vite and 2 more.")

    def test_a_dismissed_advisory_isnt_important(self):
        save_check([_finding()], [], 1, 1, NOW)
        DismissedAdvisory.objects.create(key="advisory:PyPI:django:GHSA-a", package="Django", advisory="GHSA-a")

        self.assertIsNone(notice(now=NOW))

    def test_says_when_the_check_hasnt_run_is_days_old_or_failed(self):
        self.assertEqual(notice(now=NOW)["text"], "The update check hasn't run yet.")

        save_check([], [], 1, 1, NOW - timedelta(days=3))
        self.assertEqual(notice(now=NOW)["text"], "The update check last ran 3 days ago.")

        JobRun.objects.create(
            job="check_updates", started_at=NOW - timedelta(hours=2), status=JobRun.Status.FAILED, error="ConnectError",
        )
        self.assertEqual(
            notice(now=NOW)["text"], "The update check last ran 3 days ago. Its newest run failed, 2 h ago.",
        )
        self.assertEqual(notice(now=NOW)["url"], reverse("admin:jobs_updatecheck_changelist"))

    def test_a_failed_run_after_a_fresh_check_names_the_check(self):
        save_check([], [], 1, 1, NOW - timedelta(hours=5))
        JobRun.objects.create(
            job="check_updates", started_at=NOW - timedelta(hours=2), status=JobRun.Status.FAILED, error="ConnectError",
        )

        self.assertEqual(notice(now=NOW)["text"], "The update check's newest run failed, 2 h ago.")


class UpdatesPageTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username="admin", password="unused"))
        self.url = reverse("admin:jobs_updatecheck_changelist")

    def _save(self, findings):
        return save_check(findings, ["PyPI, requests: ConnectError: timed out"], 60, 800, NOW)

    def test_shows_the_newest_check_by_priority(self):
        self._save([
            _finding(),
            _finding(key="advisory:PyPI:django:GHSA-low", severity="LOW", fixed_in="6.0.12"),
            _finding(key="advisory:npm:wrangler:GHSA-w", priority=PLAN, ecosystem=NPM, package="wrangler", build_only=True),
            {
                "key": "support:django:6.0", "kind": "support", "priority": PLAN, "product": "Django",
                "installed": "6.0.10", "cycle": "6.0", "ends": "2027-04-30", "newest": "6.0.11",
            },
            {
                "key": "newer:npm:next", "kind": "newer", "priority": OPTIONAL, "ecosystem": NPM, "package": "next",
                "installed": "16.4.6", "newest": "16.5.1", "build_only": False,
            },
        ])

        context = updates_page(now=NOW)
        important, plan, optional = context["sections"]

        self.assertEqual(important["count"], 1)
        self.assertEqual(important["packages"][0]["update_to"], "6.0.12")
        self.assertEqual([a["advisory"] for a in important["packages"][0]["advisories"]], ["GHSA-a", "GHSA-low"])
        self.assertEqual(plan["packages"][0]["where"], "Frontend build")
        self.assertEqual(plan["support"][0]["ends_text"], "30 Apr 2027, in 144 days")
        self.assertEqual(optional["newer"][0]["newest"], "16.5.1")
        self.assertEqual(important["packages"][0]["since"], "7 Dec 2026")

        response = self.client.get(self.url)
        self.assertContains(response, "<h2>Important (1)</h2>", html=True)
        self.assertContains(response, "1 advisory, the gravest high")  # wrangler's, folded in To plan
        self.assertContains(response, "Show the 1 newer version")
        self.assertContains(response, "1 lookup failed")
        self.assertContains(response, "Important updates: Django.")  # the notice, on this page too

    def test_marks_an_advisory_as_not_applying_and_back(self):
        self._save([_finding()])

        self.client.post(reverse("admin:jobs_updatecheck_dismiss"), {
            "key": "advisory:PyPI:django:GHSA-a", "note": "Only the provider side",
        })

        mark = DismissedAdvisory.objects.get()
        self.assertEqual((mark.package, mark.advisory, mark.note), ("Django", "GHSA-a", "Only the provider side"))
        context = updates_page(now=NOW)
        self.assertEqual(context["sections"][0]["count"], 0)
        self.assertEqual([row["advisory"] for row in context["dismissed"]], ["GHSA-a"])
        self.assertNotContains(self.client.get(reverse("admin:index")), "Important updates")

        self.client.post(reverse("admin:jobs_updatecheck_undismiss"), {"key": "advisory:PyPI:django:GHSA-a"})

        self.assertFalse(DismissedAdvisory.objects.exists())

    def test_an_advisory_the_newest_check_doesnt_list_cant_be_marked(self):
        self._save([_finding()])

        self.client.post(reverse("admin:jobs_updatecheck_dismiss"), {"key": "advisory:PyPI:django:GHSA-zzz", "note": "x"})

        self.assertFalse(DismissedAdvisory.objects.exists())

    def test_check_now_starts_the_job_and_the_page_waits_for_it(self):
        with mock.patch("apps.jobs.admin.start_check") as start:
            response = self.client.post(reverse("admin:jobs_updatecheck_check"))

        start.assert_called_once_with()
        waiting_url = response["Location"]
        self.assertTrue(waiting_url.startswith(f"{self.url}?started="))
        page = self.client.get(waiting_url)
        self.assertContains(page, '<meta http-equiv="refresh" content="5">')
        self.assertContains(page, "Checking now.")
        self.assertNotContains(page, 'value="Check now"')

        found = ([_finding()], [], 60, 800)
        with mock.patch("apps.jobs.management.commands.check_updates.gather_and_check", return_value=found):
            call_command("check_updates", stdout=io.StringIO())

        page = self.client.get(waiting_url)
        self.assertNotContains(page, "http-equiv")
        self.assertContains(page, "<h2>Important (1)</h2>", html=True)

    def test_a_check_already_running_isnt_started_again(self):
        JobRun.objects.create(job="check_updates", started_at=timezone.now() - timedelta(seconds=20))

        with mock.patch("apps.jobs.admin.start_check") as start:
            response = self.client.post(reverse("admin:jobs_updatecheck_check"), follow=True)

        start.assert_not_called()
        self.assertContains(response, "A check is running already.")

    def test_the_page_stops_waiting_after_two_minutes_or_at_a_failed_run(self):
        started = NOW - timedelta(minutes=3)
        context = updates_page(now=NOW, started=started)
        self.assertEqual((context["waiting"], context["waited_too_long"]), (False, True))

        JobRun.objects.create(job="check_updates", started_at=started + timedelta(seconds=1), status=JobRun.Status.FAILED)
        context = updates_page(now=NOW, started=started)
        self.assertEqual((context["waiting"], context["waited_too_long"]), (False, False))
        self.assertIsNotNone(context["failed_run"])

    def test_the_job_records_its_run_and_what_it_found(self):
        found = ([_finding()], ["npm, next: ConnectError: timed out"], 60, 800)
        with mock.patch("apps.jobs.management.commands.check_updates.gather_and_check", return_value=found):
            call_command("check_updates", stdout=io.StringIO())

        run = JobRun.objects.get(job="check_updates")
        self.assertEqual(run.status, JobRun.Status.SUCCEEDED)
        self.assertEqual(run.counts["important"], 1)
        self.assertEqual(run.counts["problems"], 1)
        self.assertIn("Important: Django 6.0.10: GHSA-a, high, fixed in 6.0.11.", run.output)
        self.assertEqual(UpdateCheck.objects.get().findings[0]["advisory"], "GHSA-a")

    def test_a_failed_run_is_shown_on_the_page(self):
        with mock.patch("apps.jobs.management.commands.check_updates.gather_and_check", side_effect=httpx.ConnectError("down")):
            with self.assertRaises(httpx.ConnectError):
                call_command("check_updates", stdout=io.StringIO())

        self.assertEqual(JobRun.objects.get(job="check_updates").status, JobRun.Status.FAILED)
        self.assertContains(self.client.get(self.url), "The newest check failed")

    def test_start_check_runs_the_job_in_a_process_of_its_own(self):
        with mock.patch("apps.jobs.updates_page.subprocess.Popen") as popen:
            start_check()

        args, kwargs = popen.call_args
        self.assertEqual(args[0][1:], [str(settings.BASE_DIR / "manage.py"), "check_updates"])
        self.assertTrue(kwargs["start_new_session"])

    def test_the_start_in_the_address_is_never_later_than_the_start(self):
        moment = datetime(2026, 11, 30, 0, 53, 20, 999900, tzinfo=dt_timezone.utc)

        self.assertEqual(started_param(moment), "1796000000999")
        self.assertEqual(started_from(started_param(moment)), datetime(2026, 11, 30, 0, 53, 20, 999000, tzinfo=dt_timezone.utc))
        self.assertIsNone(started_from("soon"))
        self.assertIsNone(started_from("1796000000.5"))

    def test_the_actions_take_posts_only(self):
        for name in ("check", "dismiss", "undismiss"):
            with self.subTest(name):
                self.assertEqual(self.client.get(reverse(f"admin:jobs_updatecheck_{name}")).status_code, 405)

    def test_staff_without_the_permissions_are_turned_away(self):
        self.client.force_login(User.objects.create_user(username="staff", is_staff=True))

        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:jobs_updatecheck_dismiss"), {"key": "x"}).status_code, 403)

    def test_the_notice_is_on_every_admin_page_for_staff_only(self):
        self._save([_finding()])

        self.assertContains(self.client.get(reverse("admin:jobs_jobrun_changelist")), "Important updates: Django.")

        self.client.logout()
        self.assertNotContains(self.client.get(reverse("admin:login")), "Important updates")


class CheckUpdatesCommandTests(TestCase):
    def test_saves_a_check_of_what_is_installed_here(self):
        sources = FakeSources(newest={}, releases={})
        with mock.patch("apps.jobs.management.commands.check_updates.UpdateSources") as made:
            made.return_value.__enter__.return_value = sources
            with mock.patch("apps.jobs.updates.products_in_use", return_value=[]):
                call_command("check_updates", stdout=io.StringIO())

        check = UpdateCheck.objects.get()
        self.assertGreater(check.python_packages, 10)
        self.assertGreater(check.frontend_packages, 100)
        self.assertEqual(JobRun.objects.get(job="check_updates").status, JobRun.Status.SUCCEEDED)
