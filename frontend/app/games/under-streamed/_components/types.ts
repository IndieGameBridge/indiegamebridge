import type { FaqContent, PageFooterContent } from "../../../_components";

export type Choice = { code: string; label: string };

export type ChoicesCopy = {
    language_label: string;
    window_label: string;
    games_label: string;
    all_games: string;
    indie_only: string;
    languages: Choice[];
    windows: Choice[];
};

export type UnderStreamedLabels = {
    position_column: string;
    game_column: string;
    players_column: string;
    // {language} is the list's language: "English streams an hour".
    streams_column: string;
    ratio_column: string;
    // The viewers are those of every language, unlike the streams.
    viewers_column: string;
    indie: string;
    // A streams number under a tenth, which one decimal would show as 0.0.
    under_a_tenth: string;
    found_one: string;
    found_count: string;
    found_top: string;
    no_results: string;
    no_data: string;
};

/** The page's text, the cached page under_streamed. */
export type UnderStreamedContent = {
    title: string;
    description: string;
    seo_title: string;
    seo_description: string;
    intro: string;
    choices: ChoicesCopy;
    labels: UnderStreamedLabels;
    notes_title: string;
    notes: string[];
    faq: FaqContent;
    footer_content: PageFooterContent;
};

export type UnderStreamedGame = {
    // Its place in the whole list, which an indie game keeps among the indie ones.
    position: number;
    name: string;
    slug: string;
    steam_players: number;
    streams_per_hour: number;
    players_per_stream: number;
    twitch_viewers: number;
    indie: boolean;
};

/** One list, as the API gives it: the language and evening it's for, which are the defaults it fell
 * back to when the address named none or an unknown one. */
export type UnderStreamedList = {
    language: string;
    window: string;
    indie: boolean;
    total: number;
    // What the numbers are; null before the lists were first built.
    about: string | null;
    games: UnderStreamedGame[];
};
