import { ProgressLink as Link } from "../../../_components/ProgressLink";
import type { UnderStreamedLabels, UnderStreamedList } from "./types";

function count(value: number): string {
    return value.toLocaleString("en-US");
}

/** Streams an hour with one decimal; under a tenth, which that would show as 0.0, in words. */
function streams(value: number, labels: UnderStreamedLabels): string {
    if (value === 0) return "0";
    if (value < 0.1) return labels.under_a_tenth;
    return value.toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
}

function foundText(list: UnderStreamedList, labels: UnderStreamedLabels): string {
    if (list.total === 1) return labels.found_one;
    if (list.total > list.games.length) {
        return labels.found_top.replace("{count}", count(list.total)).replace("{shown}", count(list.games.length));
    }
    return labels.found_count.replace("{count}", count(list.total));
}

const HEAD = "px-3 py-2.5 font-bold align-bottom text-balance";
const NUMBER = "px-3 py-2.5 text-right tabular-nums whitespace-nowrap";

/** One list: what its numbers are, how many games it has, and the top of it, in a table that
 * scrolls sideways inside its frame on a narrow screen. */
export function UnderStreamedTable({ list, languageLabel, labels }: {
    list: UnderStreamedList;
    languageLabel: string;
    labels: UnderStreamedLabels;
}) {
    if (list.about === null) {
        return <p>{labels.no_data}</p>;
    }
    if (list.total === 0) {
        return (
            <div className="flex flex-col gap-3">
                <p className="text-sm text-gray-600">{list.about}</p>
                <p>{labels.no_results}</p>
            </div>
        );
    }
    const streamsColumn = labels.streams_column.replace("{language}", languageLabel);
    return (
        <div className="flex flex-col gap-4">
            <div className="flex flex-col gap-1">
                <p className="text-lg text-brand-blue">{foundText(list, labels)}</p>
                <p className="text-sm text-gray-600">{list.about}</p>
            </div>
            <div className="relative overflow-x-auto border border-gray-300 rounded-lg">
                <table className="w-full min-w-112 border-collapse text-sm">
                    <caption className="sr-only">{foundText(list, labels)}</caption>
                    <thead>
                        <tr className="bg-gray-50 border-b border-gray-300">
                            <th scope="col" className={`${HEAD} text-right`}>{labels.position_column}</th>
                            <th scope="col" className={`${HEAD} text-left`}>{labels.game_column}</th>
                            <th scope="col" className={`${HEAD} text-right`}>{labels.players_column}</th>
                            <th scope="col" className={`${HEAD} text-right`}>{streamsColumn}</th>
                            <th scope="col" className={`${HEAD} text-right`}>{labels.ratio_column}</th>
                            <th scope="col" className={`${HEAD} text-right min-w-28`}>{labels.viewers_column}</th>
                        </tr>
                    </thead>
                    <tbody>
                        {list.games.map((game) => (
                            <tr key={game.slug} className="border-b border-gray-200 last:border-b-0">
                                <td className={`${NUMBER} text-gray-500`}>{game.position}</td>
                                <th scope="row" className="px-3 py-2.5 text-left font-normal min-w-36">
                                    {/* Not prefetched: 50 game pages, each an API call, for the one or two
                                        a reader opens. */}
                                    <Link
                                        href={`/game/${game.slug}`}
                                        prefetch={false}
                                        className="underline text-blue-700 hover:text-blue-500"
                                    >
                                        {game.name}
                                    </Link>
                                    {/* In a list of every game, the indie ones say so; in the indie list all are. */}
                                    {game.indie && !list.indie && (
                                        <span className="ml-2 text-xs text-gray-600 whitespace-nowrap">{labels.indie}</span>
                                    )}
                                </th>
                                <td className={NUMBER}>{count(game.steam_players)}</td>
                                <td className={NUMBER}>{streams(game.streams_per_hour, labels)}</td>
                                <td className={`${NUMBER} font-bold`}>{count(game.players_per_stream)}</td>
                                <td className={NUMBER}>{count(game.twitch_viewers)}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    );
}
