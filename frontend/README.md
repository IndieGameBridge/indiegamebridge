# IndieGameBridge frontend

The Next.js app of [IndieGameBridge](../README.md). Its pages are rendered on the server, and it runs on Cloudflare Workers through OpenNext.

## Running it locally

```bash
cp .env.example .env.development   # the API's address, this app's address, the Turnstile site key
npm install
npm run dev
```

It needs the Django API running too (see the main README), by default on `http://localhost:8000`.

## Building and deploying

- `npm run build` makes a production build.
- `npm run preview` builds the Worker and runs it locally.
- `npm run deploy` builds the Worker and deploys it to Cloudflare.

## Good to know

- Local settings go in `.env.development`, not `.env`. Next loads `.env` for the production build too, and OpenNext would bundle its local addresses into the Worker. Production takes its values from `wrangler.jsonc`.
- The build uses webpack (`next build --webpack`), since OpenNext can't load Turbopack's chunks.
- Every page is `force-dynamic`: each one fetches the API per request, so none can be prerendered at build time.
- `middleware.ts` keeps Next's `middleware` convention rather than Next 16's `proxy`, because OpenNext runs only edge middleware. It passes `/api/`, `/auth/` and `/accounts/` through to Django as a transparent proxy, so the Twitch sign-in's redirects and cookies reach the browser unchanged; the MCP server's sign-in page, `/auth/mcp/authorize/`, and the Account page's connected AI apps, `/auth/mcp/apps/`, come through it the same way. It also renews an expired access token on the way.
- Next merges metadata shallowly, so a page that sets its own `openGraph` or `twitter` replaces the layout's whole object, preview picture included. Such pages spread in `SHARED_OPEN_GRAPH` and `SHARED_TWITTER` from `app/_lib/share-metadata.ts`, which point at `public/og-image.png`.
- `app/llms.txt/route.ts` writes the plain-text guide for AI assistants from the cached pages' titles and descriptions, the most streamed game pages and the MCP server's address. It and `app/sitemap.ts` ask to be rebuilt at most hourly, but OpenNext has no ISR cache wired (`open-next.config.ts`), so in production each request builds them afresh.
- `app/ai-apps` is the guide to connecting an AI app to the MCP server. Its text, the server's address included, comes from the `ai_apps` cached page; its copy buttons select the text instead where the browser refuses the clipboard.
- `app/games/under-streamed` is the under-streamed games page. Its text comes from the `under_streamed` cached page and its list from the API's `/games/under-streamed/`, one language and evening at a time. Its choices are plain links, so search engines follow them; a language's link leaves the evening out, so each language opens on the evening when most of its streams are live. Its table scrolls sideways inside its frame on a phone.
- `app/game/[slug]` is a game's own page. An address the API never gave out is a 404; every page once made stays indexable and in the sitemap, whatever its numbers. Its streamers' links open `/streamers` with a `game` parameter, which the search form keeps when its other filters change. Its month by month section (`GameHistory.tsx`) draws what the API writes: the text, the bars and the tables (`app/_components/MonthTable.tsx`), whose frames scroll sideways on a phone. A dash marks a number hidden below 5 streamers, and says so on hover and to screen readers. Its About section (`GameAbout.tsx`) lists the facts from IGDB and the Steam store, with links to the Steam store page and the IGDB entry, which are followed, and to the official site, which is `nofollow`. Its Steam section (`GameSteam.tsx`) has a table by evening and one by week; for a signed-in user, each evening opens the search for the game's streamers who stream mostly then. The page carries schema.org `WebPage` data about a `VideoGame`, built from the same facts, with no rating or price.
- `app/streamers/[streamer_login]` is a streamer's profile, for signed-in users and kept out of search engines. Once the streamer has a counted month, their past months come between the last 4 weeks' charts and their streams, in the same `MonthTable` as the game pages' history.
- Server-rendered pages call the API through `app/_lib/server-fetch.ts`. It and the middleware both send the visitor's address along (`app/_lib/visitor-address.ts`), so the API's rate limits count each visitor. The streamer search and the Games list also forward the visitor's cookies, so a signed-in user's search counts as theirs.
