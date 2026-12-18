import { Fragment } from "react/jsx-runtime";
import type { Metadata } from "next";

import { FaqSection, PageFooter, PageHeader } from "../../_components";
import { getCurrentUser } from "../../_lib/auth";
import { serverFetch } from "../../_lib/server-fetch";
import { SHARED_OPEN_GRAPH, SHARED_TWITTER } from "../../_lib/share-metadata";
import { ListChoices, PATH } from "./_components/ListChoices";
import type { UnderStreamedContent, UnderStreamedList } from "./_components/types";
import { UnderStreamedTable } from "./_components/UnderStreamedTable";

// Reads auth cookies (for the header) + live backend data per request, so never
// prerender at build time. Render on demand on the Worker.
export const dynamic = "force-dynamic";

type SearchParams = { [key: string]: string | string[] | undefined };

function one(value: string | string[] | undefined): string | undefined {
    return Array.isArray(value) ? value[0] : value;
}

async function fetchContent(): Promise<UnderStreamedContent> {
    const apiBase = process.env.API_BASE_URL ?? "http://localhost:8000";
    const response = await serverFetch(`${apiBase}/pages/under_streamed/`);
    if (!response.ok) {
        throw new Error(`Failed to load under-streamed games page content (status ${response.status})`);
    }
    return await response.json();
}

/** The list the address asks for; the API falls back to the defaults for anything it doesn't know. */
async function fetchList(searchParams: SearchParams): Promise<UnderStreamedList> {
    const apiBase = process.env.API_BASE_URL ?? "http://localhost:8000";
    const query = new URLSearchParams();
    for (const name of ["lang", "window", "indie"]) {
        const value = one(searchParams[name]);
        if (value) query.set(name, value);
    }
    const response = await serverFetch(`${apiBase}/games/under-streamed/?${query.toString()}`, { cache: "no-store" });
    if (!response.ok) {
        throw new Error(`Failed to load the under-streamed games (status ${response.status})`);
    }
    return await response.json();
}

export async function generateMetadata(): Promise<Metadata> {
    const content = await fetchContent();
    return {
        title: content.seo_title,
        description: content.seo_description,
        // The choices narrow one page rather than make new ones.
        alternates: { canonical: PATH },
        openGraph: {
            ...SHARED_OPEN_GRAPH,
            title: content.seo_title,
            description: content.seo_description,
            url: PATH,
        },
        twitter: {
            ...SHARED_TWITTER,
            title: content.seo_title,
            description: content.seo_description,
        },
    };
}

export default async function UnderStreamedGamesPage({ searchParams }: { searchParams: Promise<SearchParams> }) {
    const params = await searchParams;
    const [content, list, user] = await Promise.all([fetchContent(), fetchList(params), getCurrentUser()]);
    const languageLabel = content.choices.languages.find((language) => language.code === list.language)?.label
        ?? list.language;

    return (
        <Fragment>
            <PageHeader user={user} title={content.title} description={content.description} />

            <main className="w-full">
                <section className="px-6">
                    <div className="max-w-[1000] mx-auto pt-24 pb-24">
                        <p className="mb-12">{content.intro}</p>
                        <ListChoices choices={content.choices} list={list} />
                        <UnderStreamedTable list={list} languageLabel={languageLabel} labels={content.labels} />
                    </div>
                </section>

                {/* The list comes first; how it's counted, and the questions, for whoever wants them. */}
                <section className="border-t border-gray-400 px-6">
                    <div className="max-w-[1000] mx-auto py-24">
                        <h2 className="text-2xl font-bold mb-8">{content.notes_title}</h2>
                        <ul className="list-disc pl-6 grid grid-cols-1 gap-4">
                            {content.notes.map((note) => <li key={note}>{note}</li>)}
                        </ul>
                        <FaqSection faq={content.faq} />
                    </div>
                </section>
            </main>

            <PageFooter content={content.footer_content} />
        </Fragment>
    );
}
