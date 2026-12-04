// A table of months, as the API writes it: a row per month, the newest first. The game pages'
// month by month section and the streamer profile's past months use it. On a narrow screen it
// scrolls sideways inside its frame; a hidden number shows as a dash, which says why on hover
// and to screen readers.

export type MonthTableContent = {
    columns: { label: string; numeric: boolean }[];
    // Newest month first; a row's cells follow the columns after Month.
    rows: { month: string; cells: string[] }[];
};

/** A table of months, scrolling sideways inside its frame on a narrow screen. */
export function MonthTable({ table, caption, hidden, hiddenHint }: {
    table: MonthTableContent;
    caption: string;
    // The dash a hidden number shows, and why it's hidden; a table without hidden numbers leaves them out.
    hidden?: string;
    hiddenHint?: string;
}) {
    return (
        // Relative, so the screen readers' texts, placed absolutely, stay inside the scrolling
        // frame: otherwise they widen the whole page on a phone.
        <div className="relative overflow-x-auto border border-gray-300 rounded-lg">
            <table className="w-full min-w-205 border-collapse text-sm">
                <caption className="sr-only">{caption}</caption>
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
                        <tr key={row.month} className="border-b border-gray-200 last:border-b-0">
                            <th scope="row" className="px-3 py-2.5 text-left font-normal whitespace-nowrap">{row.month}</th>
                            {row.cells.map((cell, index) => {
                                const isHidden = hidden !== undefined && cell === hidden;
                                return (
                                    <td
                                        key={table.columns[index + 1]?.label ?? index}
                                        // Numbers stay on one line; words, such as the main languages, may wrap.
                                        className={`px-3 py-2.5 ${table.columns[index + 1]?.numeric ? "text-right tabular-nums whitespace-nowrap" : "text-left"}`}
                                        title={isHidden ? hiddenHint : undefined}
                                    >
                                        {isHidden
                                            ? <><span aria-hidden="true">{cell}</span><span className="sr-only">{hiddenHint}</span></>
                                            : cell}
                                    </td>
                                );
                            })}
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}
