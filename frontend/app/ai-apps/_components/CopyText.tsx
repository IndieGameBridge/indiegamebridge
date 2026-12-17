"use client";

import { useRef, useState } from "react";

import { BLUE_BUTTON } from "../../_components/buttonStyles";

// A line to copy, the MCP server's address or a command, with a button that copies it. Where the
// browser refuses the clipboard, the button selects the text instead, for a copy by hand.
export function CopyText({ text, copyLabel, copiedLabel }: { text: string; copyLabel: string; copiedLabel: string }) {
    const [copied, setCopied] = useState(false);
    const textRef = useRef<HTMLElement>(null);

    async function copy() {
        try {
            await navigator.clipboard.writeText(text);
            setCopied(true);
            setTimeout(() => setCopied(false), 2000);
        } catch {
            const node = textRef.current;
            const selection = window.getSelection();
            if (node && selection) {
                const range = document.createRange();
                range.selectNodeContents(node);
                selection.removeAllRanges();
                selection.addRange(range);
            }
        }
    }

    return (
        // On a phone the button goes under the text, which then has the whole width to wrap in.
        <div className="flex flex-col sm:flex-row sm:items-center gap-3 min-w-0">
            <code
                ref={textRef}
                className="sm:flex-1 min-w-0 font-mono text-sm text-gray-800 bg-gray-100 border border-gray-300 rounded px-3 py-2 whitespace-pre-wrap break-all"
            >
                {text}
            </code>
            <button type="button" onClick={copy} className={`${BLUE_BUTTON} cursor-pointer min-w-24 self-start sm:self-auto`}>
                {copied ? copiedLabel : copyLabel}
            </button>
        </div>
    );
}
