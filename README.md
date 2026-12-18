# IndieGameBridge

A discovery platform connecting indie game developers with streamers.

Indie developers struggle to find the right small streamers to pitch their games to, and many streamers are overlooked by the big publishers' creator programs. IndieGameBridge turns public Twitch streaming data into a searchable directory, so both sides can find each other.

## Status

Live in production. A single VPS polls Twitch around the clock in thirteen languages and keeps millions of streamers' activity searchable: English, French, German, Spanish, Portuguese, Japanese, Italian, Chinese, Russian, Polish, Ukrainian, Turkish and Korean. The web frontend runs on Cloudflare Workers.

A possible next step is AI-curated streamer lists, built on the personal lists feature: see [docs/ai-curated-lists.md](docs/ai-curated-lists.md).

## What it offers

- **Streamer search** (signed in; logged-out visitors get a public page about it, with a sample of real results): filter by language, by peak and average viewers, and by streams and hours streamed over the last four weeks, plus up to three game genres that narrow each other, and by the part of the day a streamer goes live in. The day splits into three 8-hour parts named after where it's evening then (Americas 23:00–07:00, Europe & Africa 15:00–23:00, Asia & Oceania 07:00–15:00 UTC), and a streamer counts under the part that held most of their time: it says when they stream, not where they live. A game page's links narrow it to the streamers who played that game. Up to 10,000 results, 50 to a page. Each result shows a strip of the last 28 days with the weekends marked, so regular streamers stand out from those who stopped.
- **Streamer profiles** (signed in): the last four weeks' numbers, a day-by-day activity chart and the share of their streaming time in each part of the day; then a table of their past months, counted from the archive files: the streams, days streamed, hours, average and peak viewers and main games of each month; and the last four weeks' streams with the games played in them. The Home page finds one by Twitch login or channel link, and the account menu opens a signed-in streamer's own. A logged-out visitor who follows a link to a profile logs in with Twitch first, then lands on it.
- **Personal lists:** save a search as a list or build one by hand, add streamers one at a time or a search's whole result set, and keep a private note on each streamer. The dashboard shows the lists as cards.
- **Exports:** any list or set of search results as an Excel, CSV or JSON file, with each streamer's days streamed in the last 28 days and their dates.
- **Genre Trends** (public): Twitch's game genres compared by streams, streamers and hours streamed over the last four weeks, as a market reference for developers. An overview adds up every language, and each language has a page of its own, which says in a few sentences built from its numbers which genres it favours compared with the other languages, and where Indie stands.
- **Games** (public): the games streamed most right now, narrowed by streamer size, genre and release year, or found by name. Each game opens a chart of the streams live in every hour of the last four weeks, a line per language, so a streamer can see which hours are quiet, and a game with a page of its own links to it. An overview adds up every language, and each language has a page of its own, which names its most streamed game and the top games that rank far lower in the other languages. A short guide follows the list.
- **Under-streamed games** (public, `/games/under-streamed`): for each page language and evening, the games with the most Steam players for each stream live on Twitch in that language, over the last 14 days. A game needs 1,000 Steam players, at least 4 Twitch viewers for every 1,000 of them, which keeps out idle games left running while nobody watches, and at most 10 streams an hour in the language. A list opens on the evening when most of its language's streams are live, shows its top 50, each with its Twitch viewers in all languages, and can be narrowed to indie games. The Games pages link to it.
- **Game pages** (public): a game gets a page at `/game/<name>` once 10 different streamers played it within four weeks, and keeps it. It shows how many streamers played it in the last four weeks, in how many streams and hours; their sizes and languages against indie games (or every game, for the rest); the hours of the day it's streamed; its streamers week by week; and the games its streamers played far more often than streamers in general. It names the game's developers, publishers, platforms and release from IGDB, and its price, reviews and Metacritic score from its Steam store page, with links to both and to its official site. For a game on Steam, it sets its players there against its streams on Twitch, read three times a day in the middle of the evening in the Americas, in Asia & Oceania and in Europe & Africa, by evening and by week. Under that comes its history, month by month since May 2026: streamers, streams, hours played, hours watched and average viewers, for the page languages together and in a table per language. Sentences built from the numbers say what stands out, in both parts, each only where the game's own numbers show it. A page never moves, goes away or leaves search engines' reach: with fewer than 5 streamers it shows totals only, and with none it says when the game was last streamed. Signed-in users open the game's streamers in the search, a language at a time.
- **MCP server:** an AI app that speaks the Model Context Protocol connects at `/mcp` on the API's address with the user's own IndieGameBridge sign-in, then searches streamers, reads their profiles, searches the Games list, reads game pages and finds under-streamed games, with the same numbers and limits as the site. It also reads the user's own lists of streamers, makes new ones and adds streamers to them, if the user allows it. `MCP_ALLOWED_USERS` says who may connect: named accounts, or `*` for everyone signed in. The AI apps page (`/ai-apps`) shows how to connect Claude, Claude Code or another app.
- **Privacy controls:** a streamer can opt out, which erases what was collected about them and keeps them out of future polls and the archive files. Signed-in users can turn off usage tracking, exclude their own streams, disconnect the AI apps they connected or delete their account. Searches, streamer lookups and the MCP server's tool calls are recorded without the user who ran them, and a lookup, or a profile asked for through the MCP server, without the streamer. An MCP call on the user's lists is recorded without the lists or streamers it named. Sign-in, search, lookup, tool call and export records, and contact messages, are deleted after 12 months, and a connected AI app's record 12 months after it was disconnected or its sign-in expired.

## How it works

The system has two halves: scheduled management commands that **collect and shape** Twitch data, and a Django REST API with a Next.js frontend that **serves** it. The heavy work happens in cron jobs, so web requests only read small, precomputed tables.

### Data pipeline

| Command | Runs | What it does |
|---|---|---|
| `fetch_twitch_streams` | every 20 minutes | Polls Helix `streams` with one thread per language and keeps the streams in a game category. Each poll round is written as one batched upsert, which adds a snapshot (game, viewers, time) to every live stream. Then it finalizes the streams that ended: one with at least two snapshots and 3 viewers is kept as `offline`, the rest are dropped. A run takes about 1–3 minutes. |
| `categorize_games` | hourly | Asks Helix `games` about categories new to the database. Those with an IGDB id become games, the rest (Just Chatting, say) non-games. |
| `enrich_igdb_games` | hourly | Fills games in from IGDB, with genres, summary and link, then updates the genres of the streams that played them. It also reads the facts the game pages show (developers, publishers, platforms, Steam app and official site): for new games, and again for up to 1,000 games a run once their facts are 30 days old. `backfill_game_facts` read them once for every game. |
| `approve_streams` | hourly | Approves the ended streams that played a game and deletes those that didn't. A stream still waiting on an uncategorized game is left for the next run. |
| `rebuild_search_stats` | every 6 hours | Rebuilds the search table in one pass: one read of the streams table, then only the rows whose numbers changed are written. The same pass splits each stream at 07:00, 15:00 and 23:00 UTC to find the part of the day holding most of a streamer's time, and lists the games each streamer played, for the game pages' links. |
| `rebuild_game_stats` | every 6 hours | Counts the streams live in each hour of the last 4 weeks, per game, language and streamer size, and sorts each list once, for the Games page. |
| `rebuild_under_streamed_games` | every 6 hours | Run by `rebuild_game_stats` when it's done. For each page language and evening window, ranks the games with a page and a Steam app by their Steam players in the middle of the window against their streams live in that language in the window, over the last 14 days. A game needs 1,000 players on Steam, at least 4 Twitch viewers for every 1,000 of them, so idle games left running while nobody watches drop out, and at most 10 streams an hour in the language. Pages that share a Steam app count once, with their streams added up. A run takes seconds. |
| `rebuild_game_pages` | every 6 hours | Gives a page to each game once 10 different streamers played it within 4 weeks, at an address made from its name, and rewrites every page's numbers. One read of the approved streams, without their snapshots; the streamers' sizes come from the search table, and the hours of the day from `GameStats`, which it runs 2 hours after. |
| `read_steam_players` | 3 times a day | A few minutes past 03:00, 11:00 and 19:00 UTC, the middle of the evening in the Americas, in Asia & Oceania and in Europe & Africa, reads how many people play each game with a page and a Steam app on Steam: one Steam Web API call per app, 4 at a time. It pairs each count with the game's live streams and viewers in that hour's Twitch fetch, waiting for the fetch to finish, and writes a row per game. A run takes a few minutes. |
| `read_steam_store` | daily | Reads the Steam store page of each game whose newest store reading is a week old: its price, reviews, Early Access, release state and Metacritic score. At most a sixth of the apps a run, one call every 2 seconds, so each game is read about once a week. |
| `rebuild_genre_stats` | daily | Recomputes the Genre Trends numbers in one pass, before the page is rebuilt. |
| `refresh_distribution` | every 6 hours | Recomputes the home page's chart of streamers by peak viewers from the search table, right after `rebuild_search_stats` rewrites it. |
| `update_cached_pages` | hourly | Pre-renders the pages' payloads. Home and Streamers hold real streamers and games, so the hourly run keeps their numbers fresh and takes an opted-out streamer off them within the hour. |
| `delete_expired_personal_data` | daily | Deletes the sign-in, search, lookup, MCP tool call and export records and the contact messages older than 12 months, and the connected AI apps that ended more than 12 months ago. |
| `archive_streams` | daily | Keeps the stream archive: on the 1st, writes the month that just ended to a Parquet file and counts its game history and each streamer's month from it; every day, deletes from Postgres the streams older than 5 weeks, by the ids in their month's file; on Mondays, rewrites the files that still hold streamers who opted out. `remove_opted_out_from_archive` runs that cleanup by hand. |

The two Steam jobs count every call they make and stop once the calls of the last 24 hours, theirs together, reach 80,000, below the 100,000 a day that Valve's Steam Web API terms allow.

### Read models

Search never scans the streams table, which holds tens of millions of rows. A read model, `StreamerSearchStats`, has one row per streamer and language, summing up their last four weeks: peak and average viewers, hours, streams, the genres and games played and the part of the day holding most of their time. The four weeks are counted as a profile counts them: the 28 UTC days up to the day of the count, each stream on the day it started. A search is an indexed filter and sort over that table.

- It's rebuilt in one pass every 6 hours. A streamer's streams are spread all through the streams table, so reading it costs about the same for one streamer as for all of them, and one pass beats many smaller ones. Only the rows whose numbers changed are written, and streamers with no recent streams drop out.
- Genre Trends reads `GenreStats`, rebuilt in one pass once a day. A stream's hours are split across the games it played, by snapshot, and a game's hours count toward each of its genres, so non-game time such as Just Chatting doesn't count.
- The Games pages read `GameStats`, rebuilt in one pass every 6 hours: one row per game, language and streamer size group, holding that line's hours and its place in its list. The newest hour decides the order and an older hour only breaks a tie, so a search reads a stored position instead of comparing 4 weeks of hours.
- The game pages read `GamePage`, one row per page, rebuilt every 6 hours: the page's numbers, and its address, stored when the page is made so it never changes. A game nobody streams any more keeps its row at zero, so its page stays. The sizes and languages the pages compare with, for indie games and for every game, are kept beside them in `JsonCache`.
- Their Steam section reads `SteamReading`, one row per game and reading: its Steam players and, at the same moment, its Twitch streams and viewers in all 13 collected languages. Their About section reads the facts kept on each game and its newest `SteamStoreReading`, one row per game and week.
- The under-streamed games are kept in `UnderStreamedGame`: one row per Steam app, page language and evening window, with its place in that list, rebuilt every 6 hours from the last 14 days of `SteamReading` and `GameStats`. The under-streamed games page reads them a list at a time through `/games/under-streamed/`, AI apps through the MCP server, and the admin lists them too.
- Their month by month history reads `GameMonthStats`: one row per game, month and language, plus one adding up the page languages. Each month is counted once, from its archive file, so a past month never costs a read of the streams table.
- The profiles' past months read `StreamerMonthStats`: one row per streamer and month, counted once from the month's archive file. An opt-out deletes a streamer's rows with their profile, so a file rewritten for opt-outs needn't be counted again.
- Streamer sizes are one set of groups by peak viewers (`apps/streams/size_groups.py`), shared by the home page's chart, the streamer search, the Games pages and the game pages.
- Public page payloads are pre-rendered into `CachedPage` and served as stored. The home page shows a block per feature, each with a small sample of real data, and headline counts read from the search table.
- A streamer's profile is computed on its first view and cached for an hour. Its numbers cover the 28 days its day-by-day chart shows, so the chart's days add up to them.

### Stream archive

Postgres keeps the streams of the last five weeks: the four the pages and the search read, and one more as a margin. On the 1st, the month that just ended is written to a zstd-compressed Parquet file, the file's stream count, id range and SHA-256 are recorded in the admin, and the month's game history and each streamer's numbers for the month are counted from it, once. Every day, the streams that passed five weeks are deleted from Postgres in short batches, taking only ids listed in their month's file, so no stream leaves the database without being in a file. Streamers who opt out are removed from the files within a week, and a rewritten month's history is counted again.

The files can be queried as they are, with DuckDB for example:

```sql
SELECT language, count(*) FROM 'archive/streams/*.parquet' GROUP BY 1;
```

### Monitoring

Every cron run is recorded: when it ran, how long it took, whether it failed, and what it did, such as the streams written, approved or archived. The fetch's runs also record their Helix requests and their time, per language and per poll round. The Django admin draws all this as graphs, rendered on the server as SVG with no chart library, with the newest data on the left:

- **Fetch runs:** run time against the 15-minute limit, where the time goes, and Helix requests per minute against Twitch's limit of 800, plus what each run collected, for all languages or one of them.
- **Job runs:** a table of every job that flags the overdue ones, plus each job's run times and its counts per day.
- **Busy time:** every job's runs minute by minute over a 3-hour window, for finding free minutes to deploy or to add a cron job in.
- **Steam calls:** the Steam jobs' calls per day against their budget and Valve's limit, the calls of the last 24 hours, and each run's calls, the games it read, and the calls that failed or Steam turned away.
- **Exports:** exports per day, and how many repeat an earlier one.

The pipeline's jobs also ping Healthchecks.io when they succeed.

A daily job, `check_updates`, looks for what needs updating. It checks the Python packages installed on the server and the frontend's npm packages, as `frontend/package-lock.json` lists them, for security advisories in [OSV](https://osv.dev). It also looks up newer versions of the pinned and listed ones on PyPI and npm, and reads from [endoflife.date](https://endoflife.date) when the Python, Django, PostgreSQL, Next.js and Ubuntu releases in use lose security support, and the newest release in each one's line. It sends package names and versions only. The admin's **Updates** page lists what it found by priority:

- **Important:** a security fix for a package the site runs, or support that ends within 60 days. Once a Django line gets security and data-loss fixes only, each newer release in it counts as a security fix, even before OSV lists its advisories.
- **To plan:** an advisory with no fix yet, or in a package only the frontend's build uses, or support that ends within 6 months.
- **Optional:** a newer version with no advisory.

A "Check now" button runs the check again, and an advisory that doesn't apply to the site can be marked so, with the reason. Every admin page shows a line while something is important, the check is two days old, or its newest run failed.

The admin's home page and side menu also show, beside some lists' names, how many entries each list has gained since the staff member last opened it: contact messages, users, logins, streamer and Games searches, streamer lookups, MCP tool calls, opt-outs, exports and personal lists. Opening the list clears its number, and what staff members do doesn't count.

### MCP server

`/mcp` on the API's address is an MCP server: the Streamable HTTP transport, each request answered with one JSON object and no session kept, so any Gunicorn worker takes any message. Its nine tools answer through the site's own code:

- `search_streamers` is the streamer search, with the form's own filter values, and counts against the same 30 searches a minute as the site's search;
- `get_streamer` reads a streamer's profile, found by login or channel link;
- `search_games` is the Games list's search;
- `get_game` reads a game page, with totals only where the page shows totals only;
- `get_under_streamed_games` reads the under-streamed games of a language and evening, all of them or the indie ones, 50 at a time, where the page shows the top 50;
- `get_lists` reads the user's own lists, and `get_list` one list's streamers, a page at a time, with their numbers and the user's notes;
- `create_list` makes a list and `add_to_list` adds streamers to one, by Twitch login, up to 50 at a time. They keep the site's limits (20 lists of up to 10,000 streamers), and a new list counts against the same hourly number as the site's. Neither takes anything away.

The streamer tools also say when their numbers were counted and which 28 days they cover, since the search's numbers and a profile's are counted at different times, and they give the time streamed in hours and minutes where the site shows whole hours.

Each call is recorded in the admin's MCP tool calls, as the searches are: without its user, in sittings, for a profile without the streamer asked for, and for the lists tools without what they were given.

AI apps sign in to it with OAuth 2.1, as the MCP specification asks:

- The server's metadata (`/.well-known/oauth-protected-resource/mcp`) points an app to the sign-in, and the sign-in's (`/.well-known/oauth-authorization-server`) says what it offers.
- An app registers itself at `/oauth/register`, then sends the user to `/auth/mcp/authorize/` on the site's own address. The frontend passes that page on to Django with the sign-in cookies, so the user signs in with Twitch as anywhere on the site, then allows the app or doesn't.
- There are two scopes: `read`, for what the site shows the user, and `lists`, for their own lists. The page lists what the app asked for, and an app that asks for neither gets both. The lists tools need `lists`: a connection without it is told to connect the app again.
- `/oauth/token` trades the page's one-time code and the app's PKCE verifier for an access token that lasts an hour and a refresh token. Each refresh replaces both, and a replaced refresh token used again after a 30-second grace ends the connection. `/oauth/revoke` ends a connection.
- Tokens, codes and app secrets are kept as SHA-256 hashes. The server never fetches an address an app gives it, so no app learns the droplet's address.
- `API_URL` is the API's public address, which the addresses above are built from, and `MCP_ALLOWED_USERS` names the accounts that may connect, or holds `*` for everyone signed in. The admin lists the registered apps and each user's connected apps, and disconnects them.
- The Account page lists the user's own connected apps, with what each was allowed and when it was connected and last used, and disconnects them (`/auth/mcp/apps/`). It shows them, with a link to the AI apps page, to an account that may connect apps or has one connected.

### Frontend

Next.js (App Router) with server-side rendering and Tailwind CSS, deployed to Cloudflare Workers via OpenNext. Its middleware passes `/api/`, `/auth/` and `/accounts/` through to Django, so the auth cookies stay first-party, and renews an expired access token on the way. Its calls to the API, and those of the server-rendered pages, carry the visitor's address as Cloudflare saw it, so the rate limits count each visitor.

The pages are home, Genre Trends, Games, the under-streamed games (`/games/under-streamed`), the game pages (`/game/<name>`), streamer search (`/streamers`) and profiles, the dashboard and its lists, account, sign-in, opt-out, contact, the AI apps guide (`/ai-apps`) and the privacy policy. They come with page metadata, Open Graph tags with a shared preview picture, `robots`, a `sitemap` that lists every game page, and an `llms.txt` that tells AI assistants what each public page shows, names the most streamed game pages and gives the MCP server's address. The Genre Trends pages also carry schema.org `Dataset` structured data, and the game pages `WebPage` data about a `VideoGame`; the Genre Trends and Games overviews, the under-streamed games page and the public streamer search page carry their FAQs.

### Auth and security

- Sign-in is with Twitch, through django-allauth. Sessions are JWTs (SimpleJWT) in HttpOnly cookies, and signing out blacklists the refresh token.
- Search, profiles, lists and exports need a signed-in user. The home page, Genre Trends, Games and the game pages are public, and so is `/streamers` itself: a logged-out visitor gets a page about the search, with a sample of real results.
- Cookie-authenticated writes are CSRF-protected.
- DRF throttles limit request rates, counted in Redis so every Gunicorn worker shares them:
  - 60 requests a minute per logged-out visitor, and 120 per signed-in user;
  - 300 game pages a minute instead, since search engines read them one after another;
  - 30 streamer searches a minute, the site's and AI apps' together;
  - 60 new lists, or whole searches added to a list, an hour, the site's and AI apps' together, and 30 exports an hour;
  - 5 contact messages an hour;
  - 60 MCP messages a minute per user, and 300 MCP sign-in requests an hour per address.
- Cloudflare Turnstile guards the contact form.

## Tech stack

- **Backend:** Python, Django 6, Django REST Framework, PostgreSQL, Redis and Gunicorn. PyArrow writes the Parquet archive and counts the game history and the profiles' past months from it, XlsxWriter the Excel exports, and HTTPX makes the Twitch, IGDB and Steam calls and the update check's.
- **Auth:** django-allauth (Twitch) and djangorestframework-simplejwt.
- **Frontend:** Next.js 16, React 19, TypeScript, Tailwind CSS 4, and OpenNext on Cloudflare Workers.
- **Data sources:** the [Twitch Helix API](https://dev.twitch.tv/docs/api/reference/), the [IGDB API](https://api-docs.igdb.com/), and Steam: the [Steam Web API](https://steamcommunity.com/dev) for player counts, and the store's app details for prices and reviews.

## Project layout

```
backend/
  core/              settings, URLs, the admin's chart engine, the Twitch, IGDB and Steam clients
  apps/fetch/        the Twitch polling pipeline and its run records, the IGDB facts and the Steam readings
  apps/streams/      streams, streamers and games, the search, Games, game page, under-streamed games and Genre Trends read models, the archive
  apps/userlists/    personal lists
  apps/exports/      Excel, CSV and JSON exports
  apps/users/        accounts, sign-in, opt-out, account settings, the usage records and the admin's counts of new entries
  apps/pages/        pre-rendered page payloads
  apps/api/          the streamer and game searches, the streamer lookup, the Games chart, the game pages, the distribution and page endpoints
  apps/jobs/         run records and graphs for the scheduled jobs, the Steam calls page and the update check
  apps/contact/      the contact form
  apps/mcp/          the MCP server, its tools, its OAuth sign-in and the records of its tool calls
frontend/            the Next.js app
docs/                design notes for planned features
```

## Running it locally

You need Python 3.12 or newer, PostgreSQL and Node.js. Redis is optional locally: without `REDIS_URL`, rate limits are counted in memory.

The backend, from the repository root:

```bash
python -m venv .venv
source .venv/bin/activate        # on Windows: .venv\Scripts\activate
pip install -r backend/requirements/development.txt
cp .env.example .env             # then fill in the database and the Twitch API keys
cd backend
python manage.py migrate
python manage.py runserver
```

The frontend:

```bash
cd frontend
cp .env.example .env.development
npm install
npm run dev
```

To collect data, run the pipeline's commands in the table's order, starting with `python manage.py fetch_twitch_streams`. Run the tests with `python manage.py test`, from `backend/`.

## Deployment

The backend runs on one DigitalOcean droplet: Gunicorn serves the API, and cron runs the jobs above. The frontend is deployed separately to Cloudflare Workers, with `npm run deploy` from `frontend/`, and calls the API on its own subdomain.

## License

[MIT](LICENSE)
