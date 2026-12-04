from .add_to_list import add_to_list_labels
from .base import BaseCachedPageBuilder


class StreamerProfilePageBuilder(BaseCachedPageBuilder):
    key = "streamer_profile"
    log_label = "Streamer profile page"

    def build_content(self) -> dict:
        return {
            "title": f"Streamer: %streamer_display_name%",
            "add_to_list": add_to_list_labels(),
            "months_title": f"Month by Month",
            "months_caption": f"Each month that is over, the newest first. The last 4 weeks' numbers are above, and their"
                f" streams below.",
            "months_columns": [
                {"label": label, "numeric": numeric}
                for label, numeric in (
                    ("Month", False), ("Streams", True), ("Days streamed", True), ("Hours", True),
                    ("Average viewers", True), ("Peak viewers", True), ("Main games", False),
                )
            ],
            "months_notes": [
                f"Hours add up the streams' lengths. Average viewers is the average of the streams' own averages,"
                    f" and peak viewers the most any stream had at once, as in the search.",
                f"Days streamed are the days a stream started on (UTC). Main games are the three categories, such as"
                    f" a game or Just Chatting, streamed the longest that month.",
                f"0 means no streams that month. A month shown with its days, such as 21–30 Nov 2026, is counted"
                    f" from the day we began collecting the streamer's main language.",
            ],
            "stats_title": f"Last 4-Week Stats",
            "streams_title": f"Streams in the Last 4 Weeks",
            "streams_empty": f"No streams in the last 4 weeks.",
            "show_more": f"Show More",
            "notes": [
                f"Streams with smaller, more variable audiences shift positions in Twitch's results between our polls,"
                    f" which is the main reason for 'no data' gaps."
                    f" Larger streams with stable viewer counts hold their position and get captured more consistently.",
            ],
        }
