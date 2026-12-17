import { Fragment } from "react/jsx-runtime";
import type { Metadata } from "next";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { getCurrentUser } from "../_lib/auth";
import { serverFetch } from "../_lib/server-fetch";
import { PageHeader, PageFooter, PageFooterContent } from "../_components";
import { ProgressLink as Link } from "../_components/ProgressLink";
import { TrackingToggle } from "./_components/TrackingToggle";
import { ExclusionToggle } from "./_components/ExclusionToggle";
import { DeleteAccountButton } from "./_components/DeleteAccountButton";
import { ConnectedApps, ConnectedApp, ConnectedAppsLabels } from "./_components/ConnectedApps";

// Reads auth cookies + live backend data per request, so never prerender at
// build time (the backend isn't reachable then). Render on demand on the Worker.
export const dynamic = "force-dynamic";

type AccountPageContent = {
    title: string;
    description: string;
    tracking_label: string;
    exclusion_label: string;
    exclusion_warning: string;
    exclusion_confirm: string;
    ai_apps: ConnectedAppsLabels & {
        title: string;
        description: string;
        // The link to the AI apps page; absent from text cached before it.
        how_to?: string;
    };
    danger_zone: {
        title: string;
        description: string;
        optout_label: string;
        delete_confirm: string;
        delete_btn: string;
    };
    footer_content: PageFooterContent;
};

type ConnectedAppsData = {
    // Whether this account may connect AI apps at all.
    may_connect: boolean;
    apps: ConnectedApp[];
};

export const metadata: Metadata = {
    title: "Account Settings — IndieGameBridge",
    robots: { index: false, follow: false },
};

// The user's connected AI apps; null when they can't be read, which leaves their section out
// rather than failing the page.
async function getConnectedApps(apiBase: string): Promise<ConnectedAppsData | null> {
    const response = await serverFetch(`${apiBase}/auth/mcp/apps/`, {
        headers: { cookie: (await cookies()).toString() },
        cache: "no-store",
    }).catch(() => null);
    return response?.ok ? await response.json() : null;
}

export default async function AccountPage() {
    const user = await getCurrentUser();
    if (!user) {
        redirect(`/login?next=${encodeURIComponent("/account")}`);
    }

    const apiBase = process.env.API_BASE_URL ?? "http://localhost:8000";
    const [response, connectedApps] = await Promise.all([
        serverFetch(`${apiBase}/pages/account/`),
        getConnectedApps(apiBase),
    ]);

    if (!response.ok) {
        throw new Error(`Failed to load account page content (status ${response.status})`);
    }

    const content: AccountPageContent = await response.json();
    // Only for an account that may connect AI apps or has one connected, and only once the page's
    // text has the section.
    const showApps = content.ai_apps && connectedApps && (connectedApps.may_connect || connectedApps.apps.length > 0);

    return (
        <Fragment>
            <PageHeader user={user} title={content.title} description={content.description} />

            <main className="flex-1">
                <section className="px-6">
                    <div className="max-w-[1000] mx-auto py-24">
                        <div className="mb-8 flex items-center justify-between gap-4 border-t border-t-gray-400 pt-8">
                            <span className="text-gray-800">{content.tracking_label}</span>
                            <TrackingToggle initialValue={user.allow_tracking} />
                        </div>

                        <div className="mb-4 flex items-center justify-between gap-4 border-t border-t-gray-400 pt-8">
                            <span className="text-gray-800">{content.exclusion_label}</span>
                            <ExclusionToggle initialExcluded={user.is_twitch_excluded} confirmText={content.exclusion_confirm} />
                        </div>
                        <p className="text-sm text-red-600">{content.exclusion_warning}</p>

                        {showApps && (
                            <div className="mt-24 border-t border-t-gray-400 pt-8">
                                <h2 className="text-lg font-semibold text-gray-800 mb-4">{content.ai_apps.title}</h2>
                                <p className="text-sm text-gray-600 mb-8">
                                    {content.ai_apps.description}
                                    {content.ai_apps.how_to && (
                                        <Fragment>
                                            {" "}
                                            <Link href="/ai-apps" className="text-blue-700 hover:text-blue-500 underline">{content.ai_apps.how_to}</Link>
                                        </Fragment>
                                    )}
                                </p>
                                <ConnectedApps initialApps={connectedApps.apps} labels={content.ai_apps} />
                            </div>
                        )}

                        <div className="mt-24 border-t border-t-red-300 pt-8">
                            <h2 className="text-lg font-semibold text-red-700 mb-4">{content.danger_zone.title}</h2>
                            <p className="text-sm text-gray-600 mb-8">{content.danger_zone.description}</p>
                            <DeleteAccountButton
                                optOutLabel={content.danger_zone.optout_label}
                                confirmText={content.danger_zone.delete_confirm}
                                buttonLabel={content.danger_zone.delete_btn}
                            />
                        </div>
                    </div>
                </section>
            </main>

            <PageFooter content={content.footer_content} />
        </Fragment>
    );
}
