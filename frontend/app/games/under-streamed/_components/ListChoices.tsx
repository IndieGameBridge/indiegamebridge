import { ProgressLink as Link } from "../../../_components/ProgressLink";
import type { ChoicesCopy, UnderStreamedList } from "./types";

export const PATH = "/games/under-streamed";
const DEFAULT_LANGUAGE = "en";

/** A list's address, with only what isn't a default in it. No window opens the language on its
 * main evening. */
export function listHref({ language, window, indie }: { language: string; window?: string; indie: boolean }): string {
    const params = new URLSearchParams();
    if (language !== DEFAULT_LANGUAGE) params.set("lang", language);
    if (window) params.set("window", window);
    if (indie) params.set("indie", "1");
    const query = params.toString();
    return query ? `${PATH}?${query}` : PATH;
}

type Item = { key: string; label: string; href: string; active: boolean };

/** One row of choices: plain links, so search engines follow them too, the current one marked. */
function ChoiceRow({ label, items }: { label: string; items: Item[] }) {
    return (
        <nav aria-label={label} className="flex flex-row flex-wrap items-center gap-2 text-sm">
            <span className="mr-2 text-brand-blue">{label}</span>
            {items.map((item) => item.active ? (
                <span
                    key={item.key}
                    aria-current="page"
                    className="py-1 px-3 rounded border border-brand-blue bg-brand-blue text-white"
                >
                    {item.label}
                </span>
            ) : (
                // scroll={false}: picking another list keeps the reader where the list is.
                // prefetch={false}: the page has many of these in view, and prefetching each would
                // render it, API calls and all, for a list the reader may never pick.
                <Link
                    key={item.key}
                    href={item.href}
                    scroll={false}
                    prefetch={false}
                    className="py-1 px-3 rounded border border-gray-300 hover:border-brand-blue"
                >
                    {item.label}
                </Link>
            ))}
        </nav>
    );
}

/** The links that pick a list: its language, its evening, and all games or the indie ones. A
 * language's link leaves the evening out, so each language opens on its own main evening. */
export function ListChoices({ choices, list }: { choices: ChoicesCopy; list: UnderStreamedList }) {
    const { language, window, indie } = list;
    return (
        <div className="flex flex-col gap-4 mb-12">
            <ChoiceRow
                label={choices.language_label}
                items={choices.languages.map((one) => ({
                    key: one.code,
                    label: one.label,
                    href: listHref({ language: one.code, indie }),
                    active: one.code === language,
                }))}
            />
            <ChoiceRow
                label={choices.window_label}
                items={choices.windows.map((one) => ({
                    key: one.code,
                    label: one.label,
                    href: listHref({ language, window: one.code, indie }),
                    active: one.code === window,
                }))}
            />
            <ChoiceRow
                label={choices.games_label}
                items={[
                    { key: "all", label: choices.all_games, href: listHref({ language, window, indie: false }), active: !indie },
                    { key: "indie", label: choices.indie_only, href: listHref({ language, window, indie: true }), active: indie },
                ]}
            />
        </div>
    );
}
