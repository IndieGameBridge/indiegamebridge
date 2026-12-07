from datetime import timedelta

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from apps.jobs.busy_time import busy_time
from apps.jobs.cron import JOBS_BY_NAME
from apps.jobs.graphs import job_graphs
from apps.jobs.models import DismissedAdvisory, JobRun, UpdateCheck
from apps.jobs.steam_calls import steam_calls
from apps.jobs.updates_page import check_running, start_check, started_from, started_param, updates_page
from core.utils.admin_charts import GraphsAdminMixin, window_days, window_links
from core.utils.admin_export import CsvExportAdminMixin, last_line, seconds, utc_minute


@admin.register(JobRun)
class JobRunAdmin(CsvExportAdminMixin, GraphsAdminMixin, admin.ModelAdmin):
    """View only: the scheduled commands write these as they run. Graphs of them, and the
    minutes they took, are a link away from the list, and the newest can be exported."""

    change_list_template = "admin/jobs/jobrun/change_list.html"
    export_name = "job-runs"
    graphs_title = "Job run graphs"
    list_display = ("started_at", "job", "arguments", "status", "duration", "what_it_did")
    list_filter = ("job", "status")
    date_hierarchy = "started_at"
    fields = (
        "job", "arguments", "status", "started_at", "finished_at", "duration", "what_it_did", "printed", "error",
    )
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Duration", ordering="duration_seconds")
    def duration(self, obj):
        # 312.4 -> "0:05:12", as the archive commands print their run time; empty until set
        return "" if obj.duration_seconds is None else str(timedelta(seconds=round(obj.duration_seconds)))

    @admin.display(description="What it did")
    def what_it_did(self, obj):
        """The run's counts, labelled as the job's graphs label them, in the same order."""
        job = JOBS_BY_NAME.get(obj.job)
        labels = dict(job.counts) if job else {}
        return "; ".join(f"{labels.get(key, key)}: {value:,}" for key, value in _counts_in_order(obj))

    @admin.display(description="Output")
    def printed(self, obj):
        return format_html('<pre style="margin: 0; white-space: pre-wrap">{}</pre>', obj.output)

    def graphs_context(self, request, days):
        return job_graphs(days, job=request.GET.get("job", ""))

    def export_rows(self, size):
        """The newest runs of every job, with their counts and, for a failure, what failed.
        What a run printed stays out: it can run to pages."""
        header = ["job", "arguments", "status", "started_at_utc", "duration_seconds", "counts", "error"]
        return header, [
            [
                run.job,
                run.arguments,
                run.status,
                utc_minute(run.started_at),
                seconds(run.duration_seconds),
                "; ".join(f"{key}={value}" for key, value in _counts_in_order(run)),
                last_line(run.error),
            ]
            for run in JobRun.objects.defer("output").order_by("-started_at")[:size]
        ]

    def get_urls(self):
        # Ahead of the ModelAdmin's own, whose <object_id>/ would take it for an id.
        return [
            path("busy-time/", self.admin_site.admin_view(self.busy_time_view), name="jobs_jobrun_busy_time"),
            path("steam-calls/", self.admin_site.admin_view(self.steam_calls_view), name="jobs_jobrun_steam_calls"),
            *super().get_urls(),
        ]

    def busy_time_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        return self.chart_page(request, "Busy time", busy_time(request.GET.get("offset")))

    def steam_calls_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        days = window_days(request.GET.get("days"))
        return self.chart_page(request, "Steam calls", {
            "days": days,
            "windows": window_links(request, days),
            **steam_calls(days),
        })


@admin.register(UpdateCheck)
class UpdateCheckAdmin(admin.ModelAdmin):
    """The Updates page: what the newest update check found, by priority, with a button that
    checks again and a "Doesn't apply" mark for each advisory. The older checks are kept only
    to date each finding, so the page shows the newest instead of a list of them."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        # Ahead of the ModelAdmin's own, whose <object_id>/ would take them for ids.
        return [
            path("check/", self.admin_site.admin_view(self.check_view), name="jobs_updatecheck_check"),
            path("dismiss/", self.admin_site.admin_view(self.dismiss_view), name="jobs_updatecheck_dismiss"),
            path("undismiss/", self.admin_site.admin_view(self.undismiss_view), name="jobs_updatecheck_undismiss"),
            *super().get_urls(),
        ]

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_permission(request):
            raise PermissionDenied
        return TemplateResponse(request, "admin/jobs/updatecheck/updates.html", {
            **self.admin_site.each_context(request),
            "opts": self.opts,
            "title": "Updates",
            "can_dismiss": request.user.has_perm("jobs.add_dismissedadvisory"),
            "can_undismiss": request.user.has_perm("jobs.delete_dismissedadvisory"),
            **updates_page(started=started_from(request.GET.get("started"))),
        })

    def check_view(self, request):
        """Starts the check, as cron does, and returns to the page, which reloads until it's done."""
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.has_view_permission(request):
            raise PermissionDenied
        if check_running():
            messages.info(request, "A check is running already.")
            return redirect("admin:jobs_updatecheck_changelist")
        started = timezone.now()
        start_check()
        return redirect(f"{reverse('admin:jobs_updatecheck_changelist')}?started={started_param(started)}")

    def dismiss_view(self, request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not request.user.has_perm("jobs.add_dismissedadvisory"):
            raise PermissionDenied
        key = request.POST.get("key", "")
        check = UpdateCheck.objects.order_by("-checked_at").first()
        finding = next((
            finding for finding in (check.findings if check else [])
            if finding["key"] == key and finding["kind"] == "advisory"
        ), None)
        if finding is None:
            messages.error(request, "The newest check doesn't list that advisory, so nothing was marked.")
        else:
            DismissedAdvisory.objects.update_or_create(key=key, defaults={
                "package": finding["package"],
                "advisory": finding["advisory"],
                "note": request.POST.get("note", "").strip()[:1000],
            })
            messages.success(request, f"{finding['advisory']} is marked as not applying to {finding['package']}.")
        return redirect("admin:jobs_updatecheck_changelist")

    def undismiss_view(self, request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not request.user.has_perm("jobs.delete_dismissedadvisory"):
            raise PermissionDenied
        mark = DismissedAdvisory.objects.filter(key=request.POST.get("key", "")).first()
        if mark is None:
            messages.error(request, "That advisory wasn't marked.")
        else:
            mark.delete()
            messages.success(request, f"{mark.advisory} counts again for {mark.package}.")
        return redirect("admin:jobs_updatecheck_changelist")


def _counts_in_order(run) -> list[tuple[str, int]]:
    """A run's counts in the order its job declares them, and any it doesn't after them.
    Stored as jsonb, they'd come back in Postgres's own key order."""
    job = JOBS_BY_NAME.get(run.job)
    declared = [key for key, _ in job.counts] if job else []
    keys = [key for key in declared if key in run.counts] + [key for key in run.counts if key not in declared]
    return [(key, run.counts[key]) for key in keys]
