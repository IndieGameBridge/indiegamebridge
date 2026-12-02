// A game page's facts about the game itself, from IGDB and its Steam store page, and links to
// them. The API writes the facts; the same facts, structured, give the page's VideoGame markup.

import { Fragment } from "react";

export type GameAboutContent = {
    title: string;
    // Developer, Publishers, Platforms, Released, On Steam: those the game has.
    facts: { label: string; value: string }[];
    // Its Steam store page and IGDB entry, followed; its official site, nofollow.
    links: { label: string; href: string; nofollow: boolean }[];
    caption: string;
    structured: {
        name: string;
        genres: string[];
        developers: string[];
        publishers: string[];
        platforms: string[];
        // ISO date, e.g. "2016-02-26".
        released: string | null;
        same_as: string[];
    };
};

export function GameAbout({ about }: { about: GameAboutContent }) {
    return (
        <section className="flex flex-col gap-5">
            <div>
                <h2 className="text-xl font-bold mb-2">{about.title}</h2>
                <p className="text-sm text-gray-600">{about.caption}</p>
            </div>
            {about.facts.length > 0 && (
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2.5 max-w-205">
                    {about.facts.map((fact) => (
                        <Fragment key={fact.label}>
                            <dt className="text-sm text-gray-600 pt-0.5">{fact.label}</dt>
                            <dd className="wrap-break-word">{fact.value}</dd>
                        </Fragment>
                    ))}
                </dl>
            )}
            {about.links.length > 0 && (
                <ul className="flex flex-wrap gap-3">
                    {about.links.map((link) => (
                        <li key={link.href} className="max-w-full">
                            <a
                                href={link.href}
                                target="_blank"
                                rel={link.nofollow ? "nofollow noopener" : "noopener"}
                                className="inline-block max-w-full px-4 py-2.5 border border-brand-blue rounded-md text-brand-blue hover:bg-gray-100"
                            >
                                {link.label} <span aria-hidden="true">↗</span>
                            </a>
                        </li>
                    ))}
                </ul>
            )}
        </section>
    );
}
