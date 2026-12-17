import { Fragment } from "react/jsx-runtime";
import type { Metadata } from "next";
import { ProgressLink as Link } from "../_components/ProgressLink";

import { getCurrentUser } from "../_lib/auth";
import { serverFetch } from "../_lib/server-fetch";
import { SHARED_OPEN_GRAPH, SHARED_TWITTER } from "../_lib/share-metadata";
import { PageHeader, PageFooter, PageFooterContent } from "../_components";
import { CopyText } from "./_components/CopyText";

// Reads auth cookies + live backend data per request, so never prerender at
// build time (the backend isn't reachable then). Render on demand on the Worker.
export const dynamic = "force-dynamic";

const title = "Connect Your AI App to IndieGameBridge's MCP Server";
const description = "Connect Claude, Claude Code or another AI app to IndieGameBridge's MCP server, and ask"
    + " about Twitch streamers and games in plain words.";

export const metadata: Metadata = {
    title,
    description,
    robots: { index: true, follow: true },
    alternates: { canonical: "/ai-apps" },
    openGraph: {
        ...SHARED_OPEN_GRAPH,
        title,
        description,
        url: "/ai-apps",
        type: "article",
    },
    twitter: SHARED_TWITTER,
};

type PageLink = { text: string; href: string };

// A part of the guide: a paragraph, numbered steps, a list, a command to copy and a closing
// paragraph, each where it has one, in that order.
type GuideSection = {
    heading: string;
    before?: string;
    steps?: string[];
    items?: string[];
    code?: string;
    after?: string;
};

type AiAppsPageContent = {
    title: string;
    description: string;
    intro: string;
    address: { label: string; url: string; copy_btn: string; copied: string };
    links: Record<string, PageLink>;
    sections: GuideSection[];
    footer_content: PageFooterContent;
};

const LINK = "text-blue-700 hover:text-blue-500 underline";

// A text with %name% marks, each one of the page's links.
function WithLinks({ text, links }: { text: string; links: Record<string, PageLink> }) {
    return text.split(/%(\w+)%/).map((part, index) => {
        if (index % 2 === 0) return <Fragment key={index}>{part}</Fragment>;
        const link = links[part];
        if (!link) return <Fragment key={index}>{part}</Fragment>;
        return link.href.startsWith("/")
            ? <Link key={index} href={link.href} className={LINK}>{link.text}</Link>
            : <a key={index} href={link.href} className={LINK} rel="noopener">{link.text}</a>;
    });
}

export default async function AiAppsPage() {
    const apiBase = process.env.API_BASE_URL ?? "http://localhost:8000";
    const [response, user] = await Promise.all([
        serverFetch(`${apiBase}/pages/ai_apps/`),
        getCurrentUser(),
    ]);

    if (!response.ok) {
        throw new Error(`Failed to load AI apps page content (status ${response.status})`);
    }

    const content: AiAppsPageContent = await response.json();
    const { links } = content;

    return (
        <Fragment>
            <PageHeader user={user} title={content.title} description={content.description} />

            <main className="flex-1">
                <section className="px-6">
                    <div className="max-w-[1000] mx-auto py-24">
                        <p className="text-gray-600 mb-8">{content.intro}</p>

                        <div className="mb-12 flex flex-col gap-2 min-w-0 p-4 bg-white border border-gray-300 rounded">
                            <span className="text-xs text-brand-blue uppercase">{content.address.label}</span>
                            <CopyText text={content.address.url} copyLabel={content.address.copy_btn} copiedLabel={content.address.copied} />
                        </div>

                        {content.sections.map((section) => (
                            <section key={section.heading} className="mb-10 flex flex-col gap-3 min-w-0">
                                <h2 className="text-lg font-semibold">{section.heading}</h2>
                                {section.before && (
                                    <p className="text-gray-600"><WithLinks text={section.before} links={links} /></p>
                                )}
                                {section.steps && (
                                    <ol className="list-decimal pl-6 flex flex-col gap-2 text-gray-600">
                                        {section.steps.map((step) => <li key={step}><WithLinks text={step} links={links} /></li>)}
                                    </ol>
                                )}
                                {section.items && (
                                    <ul className="list-disc pl-6 flex flex-col gap-2 text-gray-600">
                                        {section.items.map((item) => <li key={item}><WithLinks text={item} links={links} /></li>)}
                                    </ul>
                                )}
                                {section.code && (
                                    <CopyText text={section.code} copyLabel={content.address.copy_btn} copiedLabel={content.address.copied} />
                                )}
                                {section.after && (
                                    <p className="text-gray-600"><WithLinks text={section.after} links={links} /></p>
                                )}
                            </section>
                        ))}
                    </div>
                </section>
            </main>

            <PageFooter content={content.footer_content} />
        </Fragment>
    );
}
