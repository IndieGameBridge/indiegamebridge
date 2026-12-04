import { Fragment } from "react/jsx-runtime";
import type { Metadata } from "next";
import { notFound, redirect } from "next/navigation";

import { getCurrentUser } from "../../_lib/auth";
import { serverFetch } from "../../_lib/server-fetch";
import { formatStreamTime } from "../../_lib/format";
import {
    AddToList,
    AddToListLabels,
    MonthTable,
    MonthTableContent,
    PageHeader,
    PageFooter,
    PageFooterContent,
    StreamerActivityChart,
    StreamerDailyActivity,
    StreamerGameChart,
    StreamerGameActivity,
    StreamerGenreChart,
    StreamerGenreActivity,
    StreamerProfileStreamsList,
    StreamerWindowActivity,
    StreamerWindowsChart,
    TwitchStream,
} from "../../_components";

// Reads auth cookies + live backend data per request, so never prerender at
// build time (the backend isn't reachable then). Render on demand on the Worker.
export const dynamic = "force-dynamic";

type StreamerProfilePageContent = {
    title: string;
    // null when no streamer has this login.
    profile_id: number | null;
    add_to_list: AddToListLabels;
    // The past months' texts; absent until the cached page text is rebuilt.
    months_title?: string;
    months_caption?: string;
    months_columns?: MonthTableContent["columns"];
    months_notes?: string[];
    // The streamer's past months, newest first; empty before their first counted month.
    months?: MonthTableContent["rows"];
    stats_title: string;
    streams_title: string;
    // Absent until the cached page text is rebuilt; then an empty list shows nothing.
    streams_empty?: string;
    show_more: string;
    notes: string[];
    streams: TwitchStream[];
    footer_content: PageFooterContent;
    stats: {
        recent: {
            streams: number;
            duration: string;
            maxv: {
                val: number;
                at: string;
                game: string;
            } | null;
        };
        per_game: StreamerGameActivity[];
        // Absent from profile-cache entries written before the charts were added;
        // those entries drop out on their own within the cache TTL.
        daily?: StreamerDailyActivity[];
        per_genre?: StreamerGenreActivity[];
        windows?: StreamerWindowActivity[];
    };
};

export const metadata: Metadata = {
    robots: { index: false, follow: false },
};

export default async function StreamerProfilePage({ params }: { params: Promise<{ streamer_login: string }>; }) {
    const { streamer_login } = await params;

    const user = await getCurrentUser();
    if (!user) {
        redirect(`/login?next=${encodeURIComponent(`/streamers/${streamer_login}`)}`);
    }

    const apiBase = process.env.API_BASE_URL ?? "http://localhost:8000";
    const response = await serverFetch(`${apiBase}/pages/streamer_profile/?twitch_login=${encodeURIComponent(streamer_login)}`);

    if (!response.ok) {
        throw new Error(`Failed to load streamer profile page content (status ${response.status})`);
    }

    const content: StreamerProfilePageContent = await response.json();

    // No streamer has this login, e.g. one who opted out after the link was made.
    if (content.profile_id === null) {
        notFound();
    }

    const twitchUrl = "https://www.twitch.tv/";
    const months = content.months ?? [];
    const monthColumns = content.months_columns;
    const showMonths = months.length > 0 && !!content.months_title && !!monthColumns;

    return (
        <Fragment>
            <PageHeader
                user={user}
                title={content.title}
                link_to_twitch={twitchUrl + streamer_login}
                actions={<AddToList profileId={content.profile_id} labels={content.add_to_list} />}
            />

            <main className="flex-1">

                {/* Last 4-Week Stats */}
                <section className="px-6">
                    <div className="max-w-[1000] mx-auto mb-24 pt-24">
                        <div className="text-2xl font-bold mb-8">{content.stats_title}</div>
                        <div className="mb-12">
                            <StreamerActivityChart daily={content.stats.daily ?? []} />
                        </div>
                        {content.stats.windows && (
                            <div className="mb-12">
                                <StreamerWindowsChart windows={content.stats.windows} />
                            </div>
                        )}
                        <div className="mb-12">
                            <StreamerGenreChart genres={content.stats.per_genre ?? []} />
                        </div>
                        <div className="mb-12">
                            <StreamerGameChart games={content.stats.per_game} />
                        </div>
                        <div>
                            <div className="mb-1"><span className="text-brand-blue">Number of streams: </span><span>{content.stats.recent.streams}</span></div>
                            <div className="mb-1"><span className="text-brand-blue">Total time: </span><span>{content.stats.recent.duration}</span></div>
                            {content.stats.recent.maxv && (
                                <Fragment>
                                    <div className="text-brand-blue mb-2">Peak: </div>
                                    <div className="ml-4">
                                        <div className="mb-1">• {content.stats.recent.maxv.val} viewers</div>
                                        <div className="mb-1">• {content.stats.recent.maxv.game}</div>
                                        <div>• {formatStreamTime(content.stats.recent.maxv.at)} UTC</div>
                                    </div>
                                </Fragment>
                            )}
                        </div>
                    </div>
                </section>

                {/* Past months */}
                {showMonths && monthColumns && (
                    <section className="px-6 border-t border-t-gray-400">
                        <div className="max-w-[1000] mx-auto mb-24 pt-24">
                            <div className="text-2xl font-bold mb-2">{content.months_title}</div>
                            <p className="text-sm text-gray-600 mb-8">{content.months_caption}</p>
                            <MonthTable table={{ columns: monthColumns, rows: months }} caption={content.months_title ?? ""} />
                            {content.months_notes && content.months_notes.length > 0 && (
                                <ul className="list-disc pl-5 mt-6 text-sm text-gray-700 flex flex-col gap-1.5">
                                    {content.months_notes.map((note) => <li key={note}>{note}</li>)}
                                </ul>
                            )}
                        </div>
                    </section>
                )}

                {/* Streams */}
                <section className="px-6 border-t border-t-gray-400">
                    <div className="max-w-[1000] mx-auto mb-24 pt-24">
                        <div className="text-2xl font-bold mb-8">{content.streams_title}</div>
                        {content.streams.length === 0 && content.streams_empty
                            ? <p>{content.streams_empty}</p>
                            : <StreamerProfileStreamsList streams={content.streams} showMoreLabel={content.show_more} />}
                    </div>
                    <div className="max-w-[1000] mx-auto pb-24 italic">{content.notes.map((one_note, index) => (
                        <div key={`note-${index}`} className="before:content-(--note-marker) ml-4 before:absolute before:-left-4 relative mb-4 pt-2"
                            style={{ "--note-marker": `"${"*".repeat(index + 1)}"` } as React.CSSProperties}
                        >{one_note}</div>
                    ))}</div>
                </section>
            </main>

            <PageFooter content={content.footer_content}></PageFooter>
        </Fragment>
    );
}
