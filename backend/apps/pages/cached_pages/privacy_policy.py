from .base import BaseCachedPageBuilder


class PrivacyPolicyPageBuilder(BaseCachedPageBuilder):
    key = "privacy"
    log_label = "Privacy Policy page"

    def build_content(self) -> dict:
        return {
            "title": f"Privacy Policy",
            "description": f"How IndieGameBridge collects, uses, and protects your data.",
            "return_home": f"Return to Home Page",
            "contact_link_text": f"Contact page",
            "last_updated": f"Last updated: December 17, 2026",
            "intro": f"This Privacy Policy explains what data IndieGameBridge collects, why we"
                f" collect it, and the choices you have. IndieGameBridge helps indie game"
                f" developers discover Twitch streamers by aggregating publicly available"
                f" Twitch stream data.",
            "sections": [
                {
                    "heading": f"Data We Collect",
                    "body": f"Publicly available Twitch data: when streamers broadcast publicly"
                        f" on Twitch, we collect stream information exposed by the Twitch API,"
                        f" including the Twitch user ID, login and display name, game categories,"
                        f" viewer counts, language, and timestamps. Account data: when you sign in"
                        f" with Twitch, we receive your Twitch user ID, username, and display name"
                        f" from Twitch. We do not request your email address from Twitch. Connected AI"
                        f" apps: when you connect an AI app to IndieGameBridge, such as Claude through"
                        f" our MCP server, we keep a record of the connection: the app's name as the"
                        f" app gives it, what you allowed it to do, when you connected it, and when it"
                        f" last used IndieGameBridge. Its sign-in tokens are stored only as one-way"
                        f" hashes. Usage data:"
                        f" unless you disable it in your account settings, we record which features"
                        f" you use, to help us improve the service: the streamer searches you run,"
                        f" with their filters and how many streamers they found; the searches you run"
                        f" on the Games page, with their filters, any game name you type, how many"
                        f" games they found and, for a name, the first three of them; your lookups of"
                        f" a streamer on the Home page, each with whether we had that streamer, but"
                        f" not what you typed or who it was; the lists and searches you export; and"
                        f" the calls a connected AI app makes for you, each with the tool it used, the"
                        f" app's name, what it asked and how many results it got, but not whom it"
                        f" looked up or anything about your lists."
                        f" Searches, lookups and AI app calls are stored without any link to your"
                        f" account; a short-lived note, gone within 30 minutes of your last one, groups"
                        f" the ones you make close together and skips a search you repeat on the site's"
                        f" pages. Sign-in records:"
                        f" under the same setting, each time you sign in we record the time and your"
                        f" IP address, and may look up an approximate location for that address"
                        f" (country, region, and city). Contact messages: when you write to us"
                        f" through the contact form, we store your name, email address, and message,"
                        f" along with your IP address and browser type to deal with spam and abuse.",
                },
                {
                    "heading": f"How We Use Data",
                    "body": f"We use this data to operate the service — letting developers search"
                        f" and view aggregated streamer statistics — to authenticate your account,"
                        f" and to improve our features. We do not sell your personal data.",
                },
                {
                    "heading": f"Your Lists and Exports",
                    "body": f"Lists you save, and the notes you write in them, are private to your"
                        f" account and are deleted with it. If a streamer in one of your lists opts"
                        f" out, their details are removed from the list, but your note on them stays."
                        f" Files you export from a list or a search are copies made at that moment:"
                        f" a streamer's later opt-out removes their data from IndieGameBridge, but"
                        f" not from files already downloaded. If you allow it when you connect it, an"
                        f" AI app can read your lists, your notes included, make new lists and add"
                        f" streamers to them; it can't delete a list or take a streamer out of one.",
                },
                {
                    "heading": f"Legal Basis (GDPR)",
                    "body": f"For users in the EEA and UK, we process publicly available Twitch"
                        f" data on the basis of our legitimate interest in providing a discovery"
                        f" tool for indie developers. We process your account data, and the records of"
                        f" the AI apps you connect, to provide the service you request (account"
                        f" creation, login, and your AI apps' access). Usage analytics and"
                        f" sign-in records are processed on the basis of our legitimate interest in"
                        f" understanding how, and from where, the service is used, and can be"
                        f" disabled at any time in your account settings. Contact messages are"
                        f" processed on the basis of our legitimate interest in answering them and"
                        f" keeping the form free of spam.",
                },
                {
                    "heading": f"Cookies",
                    "body": f"We use strictly necessary cookies to keep you signed in"
                        f" (authentication tokens) and to protect against cross-site request"
                        f" forgery (CSRF). We do not use advertising or third-party tracking"
                        f" cookies.",
                },
                {
                    "heading": f"Third-Party Services",
                    "body": f"We rely on Twitch for authentication and as our source of stream"
                        f" data, on IGDB for game metadata, and on Steam for games' store details"
                        f" and player counts. Signing in with Twitch is also"
                        f" subject to Twitch's own privacy policy. To find a sign-in's approximate"
                        f" location, we send its IP address to ipinfo.io. The contact form is"
                        f" protected from bots by Cloudflare Turnstile, and the site is hosted by"
                        f" Cloudflare and DigitalOcean. Some of these services are based in the"
                        f" United States, so data they handle may be processed there. An AI app you"
                        f" connect is a service you choose: what IndieGameBridge sends it for you is"
                        f" then handled under that app's own privacy policy.",
                },
                {
                    "heading": f"Your Choices and Rights",
                    "body": f"Streamers can opt out at any time. Removing your Twitch ID from data"
                        f" collection — via the opt-out page or your account settings — deletes the"
                        f" data we have collected about your streams and excludes your Twitch ID"
                        f" from future collection. You do not need an account to opt out, and"
                        f" opting out from the opt-out page does not create one. To re-enable"
                        f" collection later, log in with Twitch (which creates an account) and turn"
                        f" tracking back on in your account settings. You can disable feature-usage"
                        f" analytics in your account settings. Your account settings also list the AI"
                        f" apps you connected, and you can disconnect any of them there; a"
                        f" disconnected app loses access at once. You can also permanently delete your"
                        f" account at any time from your account settings; this removes your account,"
                        f" settings, and Twitch login link, and you can optionally choose to also"
                        f" delete the streams data tied to your Twitch ID at the same time."
                        f" Depending on your location, you may"
                        f" have rights to access, correct, or delete your personal data; contact us"
                        f" to exercise them. You can also lodge a complaint with your local data"
                        f" protection authority.",
                },
                {
                    "heading": f"Data Retention",
                    "body": f"We retain collected stream data while it remains useful for the"
                        f" service. Each month's streams are copied to an archive file once the month"
                        f" is over, and leave our database once they are five weeks old. A summary of"
                        f" each streamer's month (their streams, days and hours streamed, viewers, and"
                        f" main games) stays in the database for their profile page. When you opt out,"
                        f" the streams data tied to your Twitch ID, these summaries included, is removed"
                        f" from the database right away, though copies may persist in caches for up"
                        f" to an hour while they refresh. It is removed from the archive files within"
                        f" a week, and from backups of them when those are next replaced. Account"
                        f" data is kept until you delete your account, after which your account,"
                        f" settings, and Twitch login link are removed. Usage and sign-in records"
                        f" are deleted after 12 months, or sooner if you delete your account, except"
                        f" searches, lookups and AI app calls: they are not linked to your account, so"
                        f" they stay for the 12 months. The record of a connected AI app is deleted 12"
                        f" months after you disconnect it or its sign-in expires unused, or when you"
                        f" delete your account."
                        f" Contact messages are deleted after 12 months; ask through the contact"
                        f" page if you want yours deleted sooner.",
                },
                {
                    "heading": f"Changes to This Policy",
                    "body": f"We may update this Privacy Policy from time to time. Material changes"
                        f" will be reflected by updating the date shown at the top of this page.",
                },
                {
                    "heading": f"Contact",
                    "body": f"For questions about this policy or your data, please reach out"
                        f" through our %contact_link%. Our GitHub repository remains available as a"
                        f" secondary channel.",
                },
            ],
        }
