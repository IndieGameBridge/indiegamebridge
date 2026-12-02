// A game page's Steam section: its players on Steam against its streams on Twitch at the same
// moments, three readings a day, by evening and by week. The API writes the text and the numbers.

import { ProgressLink as Link } from "../../_components/ProgressLink";
import type { CurrentUser } from "../../_lib/auth";

type SteamTableContent = {
    title: string;
    columns: { label: string; numeric: boolean }[];
    // A row's cells follow the columns after the first. An evening's row has a note, when it's
    // read, and the search for the game's streamers who stream mostly then, null without one.
    rows: { label: string; note?: string; cells: string[]; href?: string | null }[];
};

export type GameSteamContent = {
    title: string;
    caption: string;
    text: string;
    windows: SteamTableContent;
    weeks: SteamTableContent;
    // What the evenings' links open, for a logged-in user; null when they have none.
    links_text: string | null;
};

/** A table of readings, scrolling sideways inside its frame on a narrow screen. Its rows link to
 * the search for a logged-in user, who can open it. */
function SteamTable({ table, user }: { table: SteamTableContent; user: CurrentUser | null }) {
    return (
        <div className="flex flex-col gap-2.5">
            <h3 className="text-lg font-bold">{table.title}</h3>
            <div className="relative overflow-x-auto border border-gray-300 rounded-lg">
                <table className="w-full min-w-160 border-collapse text-sm">
                    <caption className="sr-only">{table.title}</caption>
                    <thead>
                        <tr className="bg-gray-50 border-b border-gray-300">
                            {table.columns.map((column) => (
                                <th
                                    key={column.label}
                                    scope="col"
                                    className={`px-3 py-2.5 font-bold whitespace-nowrap ${column.numeric ? "text-right" : "text-left"}`}
                                >
                                    {column.label}
                                </th>
                            ))}
                        </tr>
                    </thead>
                    <tbody>
                        {table.rows.map((row) => (
                            <tr key={row.label} className="border-b border-gray-200 last:border-b-0">
                                <th scope="row" className="px-3 py-2.5 text-left font-normal whitespace-nowrap">
                                    {row.href && user
                                        ? <Link href={row.href} className="underline text-blue-700 hover:text-blue-500">{row.label}</Link>
                                        : row.label}
                                    {row.note && <span className="block text-xs text-gray-600">{row.note}</span>}
                                </th>
                                {row.cells.map((cell, index) => (
                                    <td
                                        key={table.columns[index + 1]?.label ?? index}
                                        className="px-3 py-2.5 text-right tabular-nums whitespace-nowrap"
                                    >
                                        {cell}
                                    </td>
                                ))}
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    );
}

export function GameSteam({ steam, user }: { steam: GameSteamContent; user: CurrentUser | null }) {
    return (
        <section className="flex flex-col gap-7">
            <div>
                <h2 className="text-xl font-bold mb-2">{steam.title}</h2>
                <p className="text-sm text-gray-600">{steam.caption}</p>
            </div>
            {steam.text && <p className="max-w-205">{steam.text}</p>}
            <SteamTable table={steam.windows} user={user} />
            {user && steam.links_text && <p className="text-sm text-gray-700 -mt-4">{steam.links_text}</p>}
            {steam.weeks.rows.length > 0 && <SteamTable table={steam.weeks} user={user} />}
        </section>
    );
}
