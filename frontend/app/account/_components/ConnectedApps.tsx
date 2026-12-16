"use client";

import { useState } from "react";

import { formatDate } from "../../_lib/format";

export type ConnectedApp = {
    id: number;
    // The app's own name for itself, as it registered.
    name: string;
    // What the user allowed it, in words.
    allowed: string[];
    connected_at: string;
    // Null until the app first calls IndieGameBridge.
    last_used_at: string | null;
};

export type ConnectedAppsLabels = {
    empty: string;
    allowed_label: string;
    connected_label: string;
    last_used_label: string;
    never_used: string;
    disconnect_btn: string;
    // Each has an {app} for the app's name.
    disconnect_confirm: string;
    disconnect_error: string;
};

function readCookie(name: string): string {
    const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
    return match ? decodeURIComponent(match[1]) : "";
}

export function ConnectedApps({ initialApps, labels }: { initialApps: ConnectedApp[]; labels: ConnectedAppsLabels }) {
    const [apps, setApps] = useState(initialApps);
    const [pendingId, setPendingId] = useState<number | null>(null);
    const [error, setError] = useState("");

    async function disconnect(app: ConnectedApp) {
        if (pendingId !== null || !window.confirm(labels.disconnect_confirm.replace("{app}", app.name))) return;
        setPendingId(app.id);
        setError("");
        const response = await fetch(`/auth/mcp/apps/${app.id}/`, {
            method: "DELETE",
            credentials: "include",
            headers: { "X-CSRFToken": readCookie("csrftoken") },
        }).catch(() => null);
        // A 404 means it's gone already.
        if (response && (response.ok || response.status === 404)) {
            setApps((current) => current.filter((one) => one.id !== app.id));
        } else {
            setError(labels.disconnect_error.replace("{app}", app.name));
        }
        setPendingId(null);
    }

    if (apps.length === 0) {
        return <p className="text-sm text-gray-600">{labels.empty}</p>;
    }

    return (
        <div className="flex flex-col gap-4">
            {error && <p className="text-sm text-red-600">{error}</p>}
            <ul className="flex flex-col gap-4">
                {apps.map((app) => (
                    <li key={app.id} className="flex flex-col gap-3 min-w-0 p-4 bg-white border border-gray-300 rounded">
                        <div className="flex flex-row flex-wrap items-center justify-between gap-x-4 gap-y-3">
                            <h3 className="font-bold text-lg wrap-break-word min-w-0">{app.name}</h3>
                            <button
                                type="button"
                                onClick={() => disconnect(app)}
                                disabled={pendingId === app.id}
                                className="text-sm p-1 bg-red-600 text-white font-medium rounded hover:bg-red-700 min-w-36 border border-red-600 hover:border-red-700 cursor-pointer disabled:bg-gray-400 disabled:border-gray-400 disabled:hover:bg-gray-400 disabled:hover:border-gray-400 disabled:cursor-not-allowed"
                            >
                                {labels.disconnect_btn}
                            </button>
                        </div>
                        {app.allowed.length > 0 && (
                            <p className="text-sm text-gray-700">
                                <span className="text-xs text-brand-blue uppercase">{labels.allowed_label}: </span>
                                {app.allowed.join(" · ")}
                            </p>
                        )}
                        <div className="pt-3 border-t border-t-gray-300 flex flex-row flex-wrap justify-between gap-x-4 text-xs">
                            <span>
                                <span className="text-brand-blue uppercase">{labels.connected_label}: </span>
                                {formatDate(app.connected_at)}
                            </span>
                            <span>
                                <span className="text-brand-blue uppercase">{labels.last_used_label}: </span>
                                {app.last_used_at ? formatDate(app.last_used_at) : labels.never_used}
                            </span>
                        </div>
                    </li>
                ))}
            </ul>
        </div>
    );
}
