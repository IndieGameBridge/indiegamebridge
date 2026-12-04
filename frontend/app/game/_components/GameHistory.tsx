// A game page's month by month section: its past months, counted from the archive files, for
// all the page languages and then a table for each language. The API writes the text and the
// numbers; a hidden number shows as a dash, which says why on hover and to screen readers.

import { MonthTable, MonthTableContent } from "../../_components";
import { ShareBars, ShareBarsContent } from "./GameCharts";

export type GameHistoryContent = {
    title: string;
    caption: string;
    text: string;
    bars: ShareBarsContent;
    table: MonthTableContent;
    by_language: {
        title: string;
        caption: string;
        tables: { heading: string; text: string; table: MonthTableContent }[];
        others: string | null;
    } | null;
    // The dash a hidden number shows, and why it's hidden.
    hidden: string;
    hidden_hint: string;
    notes: string[];
};

export function GameHistory({ history }: { history: GameHistoryContent }) {
    const tableProps = { hidden: history.hidden, hiddenHint: history.hidden_hint };
    return (
        <section className="flex flex-col gap-7">
            <div>
                <h2 className="text-xl font-bold mb-2">{history.title}</h2>
                <p className="text-sm text-gray-600">{history.caption}</p>
            </div>
            {history.text && <p className="max-w-205">{history.text}</p>}
            <ShareBars content={history.bars} labelWidth="w-22" heading="h3" className="max-w-160" />
            <MonthTable table={history.table} caption={history.title} {...tableProps} />
            {history.by_language && (
                <div className="flex flex-col gap-7 pt-3">
                    <div>
                        <h3 className="text-lg font-bold mb-2">{history.by_language.title}</h3>
                        <p className="text-sm text-gray-600">{history.by_language.caption}</p>
                    </div>
                    {history.by_language.tables.map((one) => (
                        <div key={one.heading} className="flex flex-col gap-2.5">
                            <h4 className="text-base font-bold">{one.heading}</h4>
                            <p className="text-sm">{one.text}</p>
                            <MonthTable table={one.table} caption={one.heading} {...tableProps} />
                        </div>
                    ))}
                    {history.by_language.others && <p className="text-sm">{history.by_language.others}</p>}
                </div>
            )}
            <ul className="list-disc pl-5 text-sm text-gray-700 flex flex-col gap-1.5">
                {history.notes.map((note) => <li key={note}>{note}</li>)}
            </ul>
        </section>
    );
}
