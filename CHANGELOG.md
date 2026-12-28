# Changelog
 
All notable changes to MuckScraper are documented here.
 
---

## [Unreleased]

### Added
- **TrustedRouter as an LLM provider.** Set `LLM_PROVIDER=trustedrouter` (or
  `LLM_FAST_PROVIDER`) with `TRUSTEDROUTER_API_KEY` and `TRUSTEDROUTER_MODEL`,
  or choose it in Settings › LLM providers. It has its own key, so it can serve
  one tier while OpenRouter serves the other.
- **Paste article text.** When a publisher blocks MuckScraper from reading an
  article, open it in your own browser, copy the text and paste it on the
  article page (scraper role and up). The article's summary and analysis and
  its story's summary and report are rewritten from it, at once when the model
  is up, otherwise on the next run. The text is first checked against the
  headline; if it looks like a different article it is held, and the article
  stays as it was, until an admin approves or discards it. The article page
  shows who pasted the text. It is never shown to signed-out visitors.
  Ad labels, newsletter boxes, share buttons and photo captions that come along
  with the copied text are left out (the article page lists what was), and the
  byline is filled in from a "By ..." line or the closing credits
  ("Reporting by ...") when the feed gave none.

### Fixed
- **Container Restart now knows about backfills.** Restarting the scheduler or
  the database from Admin Tools while a summary or byline backfill is running
  is refused with the usual warning (and "Restart Anyway"), instead of cutting
  the backfill off.
- **NPR's "Up First" newsletter no longer slips in as news** when NPR leaves
  "up-first" out of its web address; its headline form ("X. And, Y") is
  recognised too, on npr.org only.

## [1.4.1] - 2026-12-23

### Security
- **Quadratic-time regular expressions on fetched text.** Stripping HTML tags
  (`<[^>]+>`, seven places) took time growing with the square of the input
  when it held many unclosed `<`, and byline cleaning re-split the whole
  byline once per trailing outlet credit. A feed or page crafted that way
  could stall a fetch run. Tag stripping now uses `<[^<>]+>` (same output on
  real HTML), and `clean_byline()` refuses bylines over 2,000 characters raw
  or 800 as text before any pattern runs and drops trailing credits in one
  pass. Reported privately by Siwen Jin, Jiahao Zeng, Yanwei Sun and Zifeng
  Kang (Beijing University of Posts and Telecommunications).

### Changed
- **Editions: the larger story wins a same-event match.** When two
  candidates are the same event, the one with more original articles new
  since the previous edition takes the slot (a small angle used to push the
  main story out).
- **Editions: the top 10 needs two sides.** A story covered by only one of
  left, center and right ranks below #10, unless there aren't enough
  two-sided stories to fill the top 10.
- Edition dedupe ignores the filler words "leader(s)", "meet" and "unclear".

### Fixed
- `/commentary/` URLs and "Commentary:" titles are opinion (Reuters columns
  were reaching editions as news).
- NPR's "Up First" newsletter items are refused as roundups: each covers two
  or three unrelated stories and linked them together.
- The edition's dedupe-skip count counts each skipped story once (the same
  refusal was counted up to four times).
- `quality_report --since` accepts a time with a UTC offset or `Z`.
- Semafor.com, BuzzFeed, Jacobin.com and Cbn.com map to their AllSides
  outlet names.

## [1.4.0] - 2026-12-13

### Upgrading
- **Images now run Python 3.13** (was 3.10, which stopped getting security
  fixes in October 2026). Rebuild with `./install.sh` or
  `docker compose build --pull && docker compose up -d`. `psycopg2-binary`
  goes to 2.9.11 and SQLAlchemy to 1.4.54 (the last 1.4 release; it has no
  3.13 wheel, so it installs as pure Python). Newer Pillow, soupsieve and
  dnspython releases with security fixes need 3.11 or later and now install.
- **Run `./install.sh` between fetches.** Two migrations, both additive
  (nothing you configured changes): `d5a9c3e1b7f2` indexes `articles.author`
  for the Journalists list, and `e8c4a2f6d1b9` adds three nullable columns and
  an index to `feed_entries` for catch-up. Until they run, Admin Tools says
  updates are waiting for the database.
- **New optional setting:** `FEED_CATCH_UP_ENABLED` (default off), also on
  Settings › Breaking News.
- **New optional setting:** `VERSION_CHECK` (default on). Set it to `false`
  in `.env`, or use the switch on Admin Tools, to stop the daily new-release
  check.

### Added
- Settings › AllSides ratings: update outlet bias ratings from AllSides by
  pasting its ratings list. AllSides doesn't let scripts read its site, so
  the page links to the list; copy it in your browser, paste it, check the
  preview (every rating that would change, outlets not in your database yet,
  opinion and Mixed ratings left out) and apply. The scheduler then updates
  the matching outlets and all their articles in the background (the page
  shows its progress), the built-in list stays underneath, and the page shows
  when the ratings were last updated and says when an update is due (after
  30 days). Every full run now also brings outlets in line with the ratings
  (it was once a month); when nothing changed it takes well under a second.
- The built-in AllSides list is brought up to date with allsides.com as of
  2026-12-11: 109 names, 35 of them new, and several big outlets re-rated
  (among them The New York Times and The Washington Post, Left to Lean Left;
  The Wall Street Journal and BBC News to Center; The Daily Caller and
  Newsmax, Right to Lean Right). Your outlets take the new ratings on the
  first full run after upgrading. A rating you pasted on Settings › AllSides
  ratings still wins.
- The ratings carry an "as of" date: the newer of the built-in list's date and
  your last paste. It shows on the AS badge's tooltip and on the AllSides
  ratings page, so a reader can spot a stale list. Admin Tools has an AllSides
  card with the date and an "Update due" tag once the ratings are 30 days
  old, and the Settings menu marks the page DUE. The old Sync AllSides Ratings
  card is gone: every full run does that now.
- The AllSides ratings now carry their licence: AllSides Media Bias
  Ratings™ by AllSides.com are licensed under CC BY-NC 4.0 (in
  `allsides_lookup.py` and the README).
- Admin Tools shows the version you're running, and once a day the scheduler
  checks GitHub for a newer release and says so there, with a link to its
  release notes. The check is one anonymous request to GitHub's public API;
  nothing about your install is sent. It is on by default: switch it off on
  Admin Tools or with `VERSION_CHECK=false` in `.env`.
- Admin Tools warns when the code has database migrations that haven't been
  applied (a `git pull` without `./install.sh`), and the scheduler logs it at
  start. No network involved.
- Search has Outlets and Journalists tabs: every outlet and every byline
  name, A to Z, with letter links, sortable columns and a filter that narrows
  the list as you type. A journalist is a name, whoever they were writing
  for, listed directory style ("Doe, Jane"), and each name in a shared byline
  counts for that journalist. Each entry opens the Articles tab limited to
  it. An outlet's articles with no byline are listed as "<Outlet> coverage";
  articles from before this install recorded bylines show a dash and aren't
  listed. The Articles table gains a Byline column (names as the byline
  reads), and bylines and outlets link to their lists.
- Search shows 25, 50 or 100 results a page on every tab (25 by default;
  Stories and Articles were 50).
- Catch-up, off by default (Settings › Breaking News › Collect headlines
  between runs, or `FEED_CATCH_UP_ENABLED=true`). Busy feeds list only their
  last hour or two of stories (the New York Post's 25 entries covered about
  40 minutes), so a run every few hours never saw most of them: over 42
  hours, 1,005 of the 2,244 headlines the Breaking News poller collected
  never became articles. With catch-up on, the same poller runs every few
  minutes even with the Breaking News bar off, keeps each headline's feed
  description and byline, and every run, right after its own RSS fetch,
  sends the ones it doesn't have through normal ingestion. It leaves out
  sports, celebrity and lifestyle sections (`/sports/`, `/lifestyle/`,
  Page Six and the like): on the first night they were 306 of 551 articles.
  When "analyse every story" is on, it skips one-outlet stories whose only
  new articles came from catch-up, until a second outlet joins them. More
  articles (about 200 a day on this install), so runs take a little longer.
- Byline backfill for articles stored before bylines were recorded:
  `docker compose exec scheduler python -m news_fetcher.byline_backfill start
  --keep-going` (also `stop`, `status`, `reset`). It fetches each older
  article's page once, reads the author the page declares, and cleans it with
  ingestion's rules; no model is involved. Readable articles only, newest
  first, at most one request a second per site, and a site that refuses five
  times in a row is left alone. It stops for pipeline runs (and 10 minutes
  before one) and, with `--keep-going`, starts again after them. Articles it
  can't find a byline for keep the dash in the Journalists list.
- Live search in the shared search box (#35, thanks @bballdavis): results
  appear as you type, grouped into stories and articles, with keyboard
  navigation; Enter still runs the full search.

## [1.3.0] - 2026-12-08

### Upgrading
- **Run `./install.sh` between fetches.** It rebuilds the images (one new
  package, `nh3`, the faster HTML cleaner) and applies six migrations. All of
  them only add: two tables (`read_items` for Mark as read, `feed_entries` for
  Breaking News), columns (Op/Ed `author`; `articles.model_lean`,
  `model_lean_reason`, `model_lean_at`), an index on `articles.fetched_at`, and
  the updated `outlet_bias.by_article` prompt where you never edited it.
  Nothing you configured changes.
- **New optional settings**, all off or at safe defaults: `BREAKING_NEWS_ENABLED`
  (default off), `BREAKING_POLL_MINUTES`, `BREAKING_MIN_OUTLETS`,
  `BREAKING_SPAN_MINUTES`, and `GEMINI_TIMEOUT_SECONDS` (default 60). Breaking
  News can also be switched on from Settings › Breaking News.

### Added
- Breaking News polling, off by default. Settings › Breaking News (or
  `BREAKING_NEWS_ENABLED=true` in `.env`) has the scheduler read the general RSS
  feeds every 10 minutes (`BREAKING_POLL_MINUTES`) and store each headline in a
  new `feed_entries` table: title, link, outlet, time. Nothing is scraped and no
  model is called; Google News search feeds are skipped, and headlines the
  pipeline would refuse (ingestion blocks, betting, promos, opinion, roundups)
  are neither stored nor counted. An event is flagged as breaking when three
  outlets (`BREAKING_MIN_OUTLETS`) carry it within 90 minutes
  (`BREAKING_SPAN_MINUTES`), or when a feed marks it ("BREAKING:", "LIVE:")
  and at least two outlets carry it, and it doesn't match a story we already
  had. Entries are deleted after three days.
- A Breaking News bar on Headlines, under the edition line, while Breaking News
  is switched on and something is breaking: the newest three events from the
  last 12 hours, each a compact row that links to the outlet's own article, and
  refreshing in place every two minutes. Latest edition only; a past edition
  and the RSS and JSON feeds don't carry it.
- Bylines are shown: on the article page ("By ..."), beside each source on a
  story page, and on Op/Ed pieces, which now keep their columnist's name from
  the feed (or from the page when the feed has none). Bylines read better:
  wire credits and job titles after a name are dropped ("ROB GILLIES
  Associated Press" is "Rob Gillies", "Sam Jones Madrid correspondent" is
  "Sam Jones"), agencies and user names are not taken for a person, and a long
  list of names ends "and others".
- Mark as read, per reader. A signed-in reader can mark a story read from a
  Headlines card (Mark as read, with Undo for twelve seconds) or from the story
  or article page. Read stories drop out of that reader's Headlines, with a
  note saying how many are hidden, and the new Recently read page (sidebar)
  lists them, newest first, with search and a Mark unread button that brings a
  story back. Other readers are unaffected, and RSS and JSON feeds still list
  every story. New table `read_items` (migration `c3a8e5d1b7f4`).
- Backfill: "Continue after runs" (Settings > LLM providers, or
  `BACKFILL_AUTO_RESUME=true`; off by default). When a scheduled run stops the
  backfill, it starts again when the run ends, in the same order, and the
  end-of-run webhook that shuts the Ollama machine down (`N8N_WEBHOOK_URL`) is
  skipped. Once the backfill has nothing left to do it sends that webhook
  itself. A backfill you stop yourself stays stopped. Command line:
  `python -m news_fetcher.backfill auto-resume on|off|reset`.
- RSS 2.0 and JSON Feed 1.1 feeds for Headlines, All Stories and Grouped
  Stories (#46, thanks @parkfour): add `.rss` or `.json` to the page address,
  or `?format=rss`, and the feed keeps the page's topic, time range and search
  filters. Pages link their feed for feed readers to find. Feeds follow the
  same access rule as the pages: open when `PUBLIC_READ_ACCESS` is on;
  otherwise they need an account or a `FEED_ACCESS_TOKEN` (sent as
  `Authorization: Bearer <token>`, or `?token=`). `ENABLE_FEED_EXPORT=false`
  turns them off.

### Changed
- Page navigation is one rounded bar: Previous, the page numbers with the
  current page as a filled circle, and Next. Gaps show an ellipsis that opens
  a box to type a page number; phones get Previous, "6 of 120" and Next.
  It replaces the separate First, Previous, page box, Next and Last buttons
  on All Stories, Grouped Stories, Headlines, Op/Ed and Search.
- Article HTML is cleaned with `nh3` (a Rust library) instead of `bleach`,
  several times faster. It runs on every scrape and again whenever the web
  app shows an article. The allowed tags, attributes and links are the same,
  and a stripped tag still keeps its text. On badly nested HTML the two parse
  slightly differently, and entities such as `&copy;` are written as the
  character. `bleach` stays installed as a fallback and for the feeds.
- The low-value filter also drops prediction-market and gambling filler
  ("Kalshi odds for the Fed", "Polymarket odds for the Fed", sportsbook promos,
  "best sweepstakes casinos" roundups). It matches phrases, not brand names,
  so news about those companies still gets through.
- Headlines can be written from titles with their publication dates
  (`{dated_titles}` in the headline prompt), and a headline that copies the
  prompt's own example wording is rejected. The default prompt is unchanged.
- Story grouping keeps the week's stories as a light pool instead of loading
  every one as a full object for each feed batch. Titles are indexed by word,
  and article embeddings are held in memory as one matrix, so the nearest
  article is a single dot product rather than a pgvector scan over every
  stored vector for each new article. Same title rules and same similarity;
  stories that tie on the title check are now settled the same way in the pool
  and in plain Story lists (most articles, then the most recent article, then
  the newest story) instead of by load order. The grouping review still
  matches against plain Story lists. The title cache is also larger than the week's titles, so
  a pass no longer misses it on every lookup.
- Topics: an article keeps its own topics instead of inheriting its story's
  whole list, and a story's topics are the ones at least a quarter of its
  articles share (small stories keep them all). Before, big stories collected
  every topic any article had and passed them on, so a story about a
  nationwide flight ground stop ended up under Sports.
- Scraping parses each page once. The share-image, metadata, variant-link and
  byline steps used to parse the same HTML separately with the pure-Python
  parser; they now share one lxml parse, an article readability cannot read is
  no longer downloaded and parsed a second time, and the parsed page is released
  when the scrape ends. The scraped text is unchanged.
- An edition carries at most two stories from one running story. Stories
  count as one running story when their headlines share a name (a person,
  company or place, not a party, institution or US state) and their articles
  are alike. One scandal had taken five of an edition's 20 places.
- The check for a login or error page repeated across an outlet reads each
  outlet's last ten article texts once and keeps them, instead of loading ten
  whole article bodies for every new article. The audit still reads the
  database. A page edited elsewhere is seen within ten minutes.
- The copied-articles step skips stories whose articles were all checked
  after they were fetched, and keeps each article's text fingerprints between
  runs instead of reading every story's text again. A run with nothing new now
  finds nothing to do; the marks it sets are unchanged. Its metrics count only
  the stories it checked.
- `articles.fetched_at` is indexed. The quality report, copy detector,
  opinion linker, headline generator and scrape blocklist page all select
  articles fetched since some time and scanned the whole table to do it.
  Run `./install.sh` to apply the migration.

### Fixed
- Read marks follow a merge: when the grouping review or the re-group pass
  folds one story into another, each reader's Mark as read moves to the
  surviving story instead of being deleted with the old one, so a story a
  reader has read doesn't show up on their Headlines again.
- A catch-up run after the scheduler restarts now wakes the Ollama machine
  first (Wake-on-LAN to `OLLAMA_MAC`, up to 5 minutes for the model to answer).
  Scheduled runs are woken by an outside job, but a catch-up run was not, so a
  restart between runs while the machine slept stored a whole run's articles
  with no embeddings or topics.
- An edition no longer picks a story with no summary yet whose only readable
  article is one the summary would leave out as off-topic (a misgrouped
  article). One went out with no summary or report.
- After a sign-in session timed out (OIDC `session_lifetime`), the sidebar's
  LLM status poll followed the login redirect and showed the LLM as offline.
  It now gets a 401 and the page reloads to the sign-in page.
- The startup fetch no longer holds up the scheduler. It ran before the
  scheduler started, so for the hour or more a run takes, nothing else ran: a
  backfill requested from the admin page waited for the next restart's run to
  end. It is now a job of its own, and pipeline runs still never overlap (a
  scheduled hour that comes during a run is skipped).
- Pages settle at first paint. The saved theme was applied by a script at the
  end of each page, so a dark-theme reader saw a light page flip to dark; the
  theme script now loads in `<head>` on Headlines, All Stories, the story,
  article, Op/Ed and editions pages and the login page. It also sets
  `html[data-sidebar]` from the saved menu state, which `feed_header.css`
  already expected, so a collapsed sidebar starts collapsed and the centred
  search no longer slides over once the page's script runs.
- Rate bias no longer answers Center for nearly every article. It gave the
  model the title and the first 600 characters (the lede, the most neutral
  part of a news story) and asked for a bare number. It now reads up to 4,000
  characters, the prompt names what to judge (framing, word choice, sourcing,
  selection) and says Center has to be earned, and the reply is read as
  `LEAN: 3` followed by a one-line reason, or as a bare number. A migration
  replaces the stored `outlet_bias.by_article` prompt only where it was never
  edited; run `./install.sh` to apply it.
- Rate bias no longer overwrites the article's rating. An article's rating is
  its outlet's (AllSides or the outlet's own rating), and that is what the
  Left/Center/Right counts use; the model's reading of one article is now kept
  apart in `model_lean` with its one-line reason, and shown on the article page
  as "Model's read of this article".
- An edition no longer drops a story as a "duplicate" of an unrelated one
  because two of their article titles look alike (a newsletter title covering
  two stories, or two events in one place); near-identical titles now also
  need the stories' articles to be alike, as shared title words already did.
- Published editions stay as they went out. A past edition is re-exported
  only to fill in a story that had no text yet (after an LLM outage), not
  every time one of its stories gains articles and is rewritten; that had
  put a regenerated headline back on a hand-corrected page.
- "Back" links no longer nest: a page passes on the page it came from, but
  not that page's own back link. Two pages linking to each other (a story and
  its op-ed columns) used to build ever-longer new addresses, and a crawler
  walked thousands of them. The app also serves a `robots.txt` that keeps
  well-behaved crawlers off those back-link copies.
  Old nested addresses now redirect once to their one-level form.
- The running-story cap no longer links stories just because their headlines
  name the same holiday ("Thanksgiving" had tied an insurer's tech outage to
  the Macy's parade).

## [1.2.0] - 2026-11-12

### Upgrading
- **Run `./install.sh` between fetches.** It applies one migration, which only
  adds the `config_settings` table, and generates `CONFIG_ENCRYPTION_KEY` in
  `.env` if it's missing.
- **Back up `CONFIG_ENCRYPTION_KEY` separately from the database.** It
  encrypts API keys saved in Settings; without the same key they can't be read
  and have to be entered again. Installs that keep their keys in `.env` are
  unaffected.
- Nothing you configured is changed or discarded. Saving keys in Settings is
  optional.

### Added
- **API keys can be saved in Settings** (#38, thanks @bballdavis). Provider and
  source keys (NewsAPI, GNews, the LLM providers) entered by an admin are
  encrypted with `CONFIG_ENCRYPTION_KEY` before they're stored, and pages only
  ever show the last four characters. Keys in `.env` keep working, and nothing
  is imported from it automatically. Recovery notes in
  `docs/SAVED_SECRETS.md`.
- **Compact story cards and one place for feed filters** (#34, thanks
  @bballdavis). Filters sit beside the search box as removable chips, and
  "Save as my default" keeps them per account (signed-out visitors get the
  built-in defaults). Cards without a photo show the outlet name, and the less
  common card actions are in a ⋯ menu.
- **Backfill summaries and analysis** for stories already in the database
  (Settings > LLM providers, or `docker compose exec scheduler python -m
  news_fetcher.backfill start [--oldest]`). Newest or oldest stories first;
  writes missing article summaries and analyses, story summaries and deep
  reports. Runs in the scheduler between pipeline runs: it stops by itself
  10 minutes before the next run and can be stopped at any point without
  losing work. A hosted provider (Gemini, Groq, a non-local OpenAI-compatible
  endpoint) needs a confirmation first, since it makes several calls per
  story.

### Changed
- **Editions pick from stories that are still being covered.** A story used to
  qualify only if it was created in the last 3 days, so a long-running story
  dropped out on day 4 however much new coverage it got. Now a story qualifies
  when it gained an article in the last 3 days and started within 7. A story
  from the previous edition still needs new articles to run again. Without the
  headline-ranking plugin, candidates are ordered by their newest article.
- **Western system fonts first, with kerning on** (#44, thanks @parkfour), which
  fixes the odd spacing around curly quotes on some systems.
- **The test suite is in the repository** and runs with `DATABASE_URL=sqlite://`
  in a throwaway container; no test touches your database.

### Fixed
- **A failed rewrite no longer blanks a story.** When the LLM was down partway
  through a run, a story due for a new summary lost its old summary and deep
  report. They now stay until the replacements are written, and the story is
  retried next run.
- **OpenAI-compatible endpoints are actually checked.** One with an API key
  set counted as up even when the server was down. It's now probed
  (`GET /models`, 5 s timeout), so a dead server skips the LLM steps cleanly.
- **Brief 502/503/504 errors from OpenAI-compatible endpoints are retried**
  (#45, thanks @parkfour) instead of failing the call.
- **A stalled RSS feed no longer hangs the run.** Feeds are downloaded with a
  timeout (10 s to connect, 20 s of silence); a stall fails like any other
  error and the feed's fallback is used.

## [1.1.0] - 2026-11-05

### Upgrading
- **Run `./install.sh` between fetches.** It applies four migrations. The
  Postgres search one rewrites and locks the `articles` and `stories` tables
  while it runs: about 90 seconds for 132,000 articles in testing, roughly a
  minute or two per 100,000 articles. The other three only add a table or a
  column.
- **Meilisearch is gone.** Search now runs in PostgreSQL (see Changed). Remove
  the Meilisearch service and any `MEILI_*` variables from custom Compose
  overrides and `.env`. Once you've checked search works, you can delete the
  old Meilisearch container and its `meili_data` directory.
- Nothing you configured is changed or discarded. Every new feature below is
  off until you turn it on.

### Added
- **Optional OpenID Connect sign-in** (#28, thanks @rinseaid). Sign in through
  your own identity provider (Keycloak, Authentik, Pocket ID and others) with
  the existing accounts and Reader / Scraper / Admin roles. Off by default
  (`OIDC_ENABLED`); password login stays unless you turn it off. Existing
  accounts are linked explicitly with `flask link-oidc-identity`, never by a
  matching email. Needs HTTPS for both the provider and the app. Setup in
  `docs/OIDC.md`.
- **Optional sign-out from the identity provider** (#40, thanks @rinseaid).
  Set `OIDC_POST_LOGOUT_REDIRECT_URI` and register it with your provider, and
  signing out of MuckScraper also ends the provider session for MuckScraper.
  Whether your provider's own login also ends depends on its logout flow
  (Authentik: the provider's invalidation flow). Without it, sign-out stays
  local as before.
- **Analyse every story** (`ANALYZE_ALL_STORIES`, off by default, or the
  switch on Settings > LLM providers). Normally only the stories picked for an
  edition get article summaries, article analyses and a deep report. With
  this on, every run (fetch-only runs too) ends by doing every story that
  gained articles in the last 24 hours, and rewrites a story's summary and
  deep report whenever it gains an article. Expect each run to take about
  30-40 minutes longer on a 12B local model, and about 2,000 more LLM calls a
  day, which matters on paid or rate-limited providers.
  `ANALYZE_ALL_MAX_MINUTES` (default 90) stops it before it can run into the
  next scheduled run; whatever it didn't reach is done next time.
- **Analysis cards on story pages** (#36, thanks @bballdavis). The multi-source
  report is laid out as cards: left, center and right coverage each get their
  own section, with the rest of the report below.
- **One Settings section** (#37, thanks @bballdavis). Users, sources, prompts,
  the run schedule and a read-only LLM provider overview, with a searchable
  section list. Every page keeps its route and permission level. Built on a
  shared page frame and header (#33, thanks @bballdavis).
- **Topic labels for RSS feeds, per feed** (#41, thanks @parkfour). A feed can
  now file its articles under its own label as the story's topic. Off for
  every feed until you tick "File under topic" on /admin/rss-feeds.

### Changed
- **Search now uses PostgreSQL** instead of Meilisearch (#32, thanks
  @bballdavis). Results are always current (no index to rebuild), accents
  fold ("Mbappe" finds "Mbappé"), close misspellings still match, and stories
  whose headline or article titles contain the words come first. See
  Upgrading for the migration.
- **Big stories: every article counts in the analysis.** Above 15 articles,
  the deep report and story summary read the newest 10 in full and every
  other article as a one-line brief from its stored summary, so older
  coverage is no longer left out.
- **Article summaries and analyses read up to 24,000 characters of the
  article** (was the first 3,000 and 3,500). Long pieces are summarised from
  the whole text instead of their opening. Needs a model context of at least
  ~8k tokens: raise `OLLAMA_CONTEXT_LENGTH` on the Ollama server, or set
  `ARTICLE_CONTENT_LIMIT=3000` in `.env` to keep the old length.
- **Story summaries and deep analyses read more of each article.** The story
  summary takes up to 20,000 characters across its articles (was 9,000); the
  deep analysis up to 24,000 (was 13,500), plus each long article's own
  analysis. Article summaries and analyses are now written before the
  story's. The biggest prompts are under 10k tokens; with Ollama's old 4k
  default context, raise `OLLAMA_CONTEXT_LENGTH` (16k is enough).

### Fixed
- **Gemini rate limits** (#42, thanks @parkfour). A per-minute 429 now waits
  the delay Gemini asks for and retries up to twice; an exhausted daily quota
  fails fast instead of retrying every call. Optional pacing between requests
  with `GEMINI_MIN_INTERVAL_SECONDS` (default 0, off).
- **The OpenAI-compatible provider can be configured again.** Compose now
  passes `LLM_FAST_PROVIDER` and the `OPENROUTER_*` settings to the app and
  scheduler; before, setting them in `.env` had no effect.
- **Article text from more sites** (#43, thanks @parkfour). The fallback that
  reads a page's JSON-LD now finds the article inside `@graph` lists and
  `mainEntity`, and keeps its paragraphs.
- **Opinion kept out of the news**: the Washington Examiner's `/op-eds/`
  section and Breitbart's "Nolte:" columns are now treated as opinion.
- **Linked OIDC accounts show their local username** on the profile page
  (#39, thanks @rinseaid).
- **Summary buttons recover when a request fails** instead of staying stuck on
  "Working..." (#26, thanks @rinseaid).
- **The menu button no longer covers the header**, and the mobile drawer works
  from the keyboard (Tab stays inside, Escape closes) (#27, thanks @rinseaid).
- **Settings forms on Topics, RSS Feeds and Pipeline Schedule** use valid
  markup, so browsers no longer rearrange them (#25, thanks @rinseaid).

## [1.0.2] - 2026-10-26

### Added
- **Article bylines** (`articles.author`). Taken from the feed or NewsAPI
  entry, or from the publisher's page when the scraper reads it, and cleaned
  ("By Jane Doe, CNN" becomes "Jane Doe"; "Staff" and outlet names are left
  blank). Not shown on pages yet. Upgrading adds one empty column
  (`./install.sh` applies the migration); articles stored before it have no
  byline.

### Fixed
- **The scraper's page-reading fallbacks run again.** Since 0.5 the first
  page it downloaded was thrown away, so three fallbacks never ran: finding
  the AMP version of a page from its link, reading the article from the
  page's structured metadata, and (new here) the byline from the page.
  Sites without a usable feed author or a clean readable page get more of
  each now.

## [1.0.1] - 2026-10-22

### Added
- **`APP_BIND` and `APP_PORT`** in `.env` choose where the admin app is
  published (default `127.0.0.1:5000`, unchanged). Set `APP_BIND=0.0.0.0` to
  reach it from other machines on your network, the same way `MCP_BIND`
  works for the MCP server; no override file needed. Suggested on Reddit by
  u/geo38.

### Changed
- **Meilisearch telemetry is off** (`MEILI_NO_ANALYTICS`). It sent anonymous
  usage data to Meilisearch by default. Spotted by u/geo38. Takes effect when
  the container is recreated (`./install.sh`, or
  `docker compose up -d meilisearch`).
- **CNN Underscored pages are refused at ingestion** (`/cnn-underscored/`):
  they are shopping reviews with affiliate links, not news. They also answer
  403, and one of those was enough to put all of cnn.com on a six-hour
  scrape hold.

### Removed
- **The scraper no longer poses as Googlebot or opens paywalled sites in a
  headless browser.** Seven sites were fetched with Google's crawler user
  agent, and seven paywalled ones (NYT, WSJ, Washington Post, FT, Bloomberg,
  The Athletic, Wired) got a headless Chromium attempt. MuckScraper now reads
  only what an ordinary browser can, and a paywalled article stays
  headline-only. In practice little is lost: over 30 days the crawler user
  agent fetched 81 articles and the headless browser none.

## [1.0.0] - 2026-10-20

Status: stable. MuckScraper is out of beta. From here on, upgrades within
1.x never break your stored config or customizations (topics, RSS feeds,
prompts, scheduled fetches, ingestion blocks); anything that would is saved
for 2.0 and called out there. Since 0.8 this release adds **opinion
coverage** (an Op/Ed section with columns linked to the stories they argue
about, each with its stance, and a roundup of what each side says),
**copied-article detection** so one wire report under three mastheads counts
once, **deep analysis** for every edition article, **past editions**, and
**Google News search feeds** for the big outlets whose own feeds died. It
also makes a fresh install simpler (both secret keys generated on the first
run) and safer (a placeholder `SECRET_KEY` is refused), and moves to current
urllib3 and requests.

### Added
- **`OLLAMA_THINK`** (optional, blank by default). Set it to `false` to turn
  off a thinking model's hidden reasoning (gemma4, qwen3, deepseek-r1), which
  is most of the time those models spend per call. Blank keeps Ollama's
  default, so existing installs are unchanged.
- **Read-only MCP server** (`mcp_server/`, docs in `docs/MCP.md`), off by
  default behind the `mcp` Compose profile. Gives an AI assistant health and
  troubleshooting checks: run status and history, last run, filtered scheduler
  logs, Ollama state (without waking the box), outage signs, edition lineups,
  quality report, story/article lookup and search, scrape and bias coverage,
  containers, search index, whether running code is current, and a runbook
  lookup over the docs. The database connection refuses writes, the checkout
  is mounted read-only, and HTTP access needs a bearer token (`MCP_TOKEN`).
- `docker-restart-proxy` lists each container's start time and restart count,
  and has a bounded, read-only log route (`GET /containers/<name>/logs`).
- **Op/Ed.** Opinion pieces are still kept out of the news, but they are now
  saved to their own table instead of being dropped, and listed on a new Op/Ed
  page (sidebar, below the topics) with a time window, a Left / Center / Right
  filter and search. A new `op_ed` RSS bucket stores every entry of an
  opinion feed straight to Op/Ed; ten default feeds, balanced across the
  spectrum. On full runs, each new column is linked to the news story it
  argues about (embedding match plus a yes/no check by the fast model), and a
  story with two or more linked columns gets a short opinion roundup saying
  what each side argues. Letters to the editor are never linked.
- **Copied articles are marked.** An article that shares at least half its
  text with another outlet's article in the same story (a syndicated wire
  story, or one outlet running another's piece) is labelled "Same report as
  ..." on the story page, and is not counted as a separate source in story
  selection, headlines, summaries or reports.
- **Deep analysis for every edition article** with at least 500 characters of
  text, shown in a Deep Analysis box on the article page. Sports reports first
  decide whether the story is about a game, and stop assuming one.
- **Quality check for invented titles:** the quality report flags summaries
  and reports that call someone "former President ..." (or another former
  office) when no source does.
- **Past editions.** A Past editions page lists every edition, grouped by
  month, and opens each one as it was published, read live from the
  database, so opinion columns added to its stories since are there too.
- **A page for each Op/Ed piece:** what it argues, the story it's linked
  to, its text (signed-in readers only) and a link to the publisher. The
  Op/Ed list and the story page's columns link there.
- **Opinion page per edition:** the stories that got new opinion columns in
  that edition, each column with a one-line stance. Every linked column now
  gets a stance, not only the ones a roundup described.
- **Outlets without a working RSS feed** (CNN, AP, Reuters, WSJ) come in
  through Google News search feeds. Each link is resolved to the publisher's
  own URL before anything is stored; an entry that can't be resolved is
  dropped and retried next run.
- **Feed fallback URL:** any RSS feed can have a second URL, fetched instead
  when the feed answers an HTTP error or can't be parsed (set it on the RSS
  Feeds page).
- **Signed-out article pages** say in plain words how much of the article
  could be read ("Fully read", "Publisher blocked full-text access", ...), and
  why there is no summary when the text couldn't be read.

### Changed
- **Ingestion refuses more junk:** fantasy-sports advice, "odds, predictions"
  betting picks, Seeking Alpha contributor pieces, editorial cartoons (as
  news and as Op/Ed), show and interview transcripts, and "News of the day"
  digests. News about cartoons or transcripts is kept. HTML tags embedded in
  feed titles are stripped.
- **Editions prefer stories covered by two or more outlets**, not two
  articles: one outlet's pair (a transcript plus its write-up) no longer
  jumps ahead of single-source stories.
- **"former President" is fixed in code.** Summaries, reports, headlines and
  opinion roundups no longer call the current President or Vice President
  "former" unless a source does. Prompt rules alone never stopped the model
  doing it.
- **Back to Feed returns to where you were.** Going back from a story or
  article lands on the same card in the list, or the same row in Search,
  instead of the top of the page.
- On article pages, scrape details sit above the summary for signed-in readers.
- The dark top bar spans the full page width on All Stories, Grouped Stories
  and Search.
- **Layout and navigation pass:** every page has its back link in the same
  place ("Back to Feed" returns to the list you came from, config pages go
  "Back to Admin Tools"); the accent colour is the sidebar's indigo (blue is
  left for Left); every page has the Light/Dark button and follows the saved
  theme; the Headlines and Fetch top bars are sticky; and no page is wider
  than a phone screen, upright or sideways.
- The browser tab icon is the raccoon mascot.
- The quality checker accepts either label set when a prompt offers two
  formats.
- `seed_defaults()` seeds prompts as the migrations leave them, so a fresh
  install starts with the current prompt text.
- Article summaries are shown as one paragraph, without the section labels.
- Phones: the top bar keeps the title, theme button and account control on
  one line.
- **Default feeds:** Google News searches replace the dead CNN, AP, Reuters,
  WSJ and The Economist feeds; more right-leaning news feeds; and ten Op/Ed
  feeds balanced left and right (the `op_ed` bucket had none by default).
  Existing installs get the new rows added and nothing else changed: the dead
  feeds stay as they are, so disable them on the RSS Feeds page.
- **Install:** `.env.sample` leaves the optional news API keys blank (no more
  "still unedited" prompt for them) and suggests a starting model;
  `install.sh` creates `.env` readable by its owner only; the optional
  Langfuse, n8n and Wake-on-LAN settings no longer print Compose warnings
  when unset; a first start no longer prints a database traceback while
  Postgres is starting. The first run of `install.sh` now generates
  `SECRET_KEY` and `MEILI_MASTER_KEY` when it creates `.env`, so you only
  fill in the Ollama settings and the admin password. On an upgrade it
  rebuilds the scheduler image too (before, the scheduler kept running the
  old code until it was rebuilt by hand).
- **The restart proxy finds its own Compose project**, so the Admin Tools
  restart buttons work in a clone with any folder name (it assumed
  `muckscraper`). `COMPOSE_PROJECT_NAME` in its environment overrides it.
- **Outlet names:** Politico, Reason, Newsmax and The Daily Wire now match
  their AllSides entries.

### Fixed
- **A wedged Ollama no longer looks asleep.** When the port accepts a
  connection but nothing answers, the health probe now treats the box as
  broken and the run fails fast, instead of waiting out hundreds of timeouts.
- **Edition dedupe:** two stories sharing only country and leader names
  ("Russia", "Trump", "Ukraine") are no longer treated as the same event; one
  shared word has to be something else. A six-outlet Ukraine story had been
  dropped from two editions.
- **Headlines ending in a quotation** keep their closing quote mark.

### Removed
- `restart.sh` (use `./install.sh`, the Admin Tools restart buttons, or
  `docker compose up -d <service>`), `create_admin.py` (`install.sh` creates
  the admin; add more on the Users page) and `catcode.sh` (an old code-dump
  helper).

### Security
- **The app refuses to start with the `.env.sample` placeholder as its
  `SECRET_KEY`.** It used to accept it, and since that value is public, anyone
  could forge a login session on an install that kept it (only possible by
  editing `.env` by hand; `install.sh` always replaced it). `.env.sample` now
  shows the command to generate a key.
- **urllib3 1.26.20 -> 2.8.0** (decompression-bomb and redirect advisories,
  relevant because the pipeline fetches pages from sites it doesn't control)
  and **requests 2.31.0 -> 2.34.2**. The old `urllib3<2.0.0` pin is gone.

### Database
- Seven migrations: `f2a6c9e4b7d1` (deep-analysis prompts), `a7d3e9f1c2b4`
  (Op/Ed table), `b3f7c1d9e5a2` (Op/Ed links and roundups), `c5d1e8a3f7b9`
  (copied-article columns), `d8e2a4f6b1c3` (opinion stance prompt),
  `e4b7c2a9d6f1` (feed fallback URL), `f7a1d3c5e8b2` (new default feeds,
  added only where missing). All are additive.

### Upgrade Notes

- Wait for a run to finish, then pull and run the installer:

  ```bash
  git pull
  ./install.sh
  ```

  It rebuilds the images (the scheduler and the restart proxy included),
  applies the seven migrations and recreates the containers. By hand:
  `docker compose up -d --build`, then
  `docker compose exec app flask db upgrade`.
- **If `.env` still has the sample `SECRET_KEY`**, the app now refuses to
  start. Generate a key with
  `python3 -c "import secrets; print(secrets.token_hex(32))"`, put it in
  `.env`, and run `docker compose up -d app scheduler`. Everyone has to sign
  in again afterwards.
- **New default feeds are added; your own feeds are left alone.** So the
  old defaults the new ones replace stay enabled: on the RSS Feeds page,
  disable the CNN, AP, Reuters and WSJ feeds (dead), The Economist's "world
  this week" feed (weekly round-ups only) and National Review in `general`
  and `right_enrichment` (its columns were landing in the news; it now comes
  in through Op/Ed). Their replacements are already in.
- **New optional settings:** `OLLAMA_THINK` (blank keeps Ollama's default;
  `false` turns off a thinking model's hidden reasoning) and `MCP_TOKEN` for
  the optional MCP server
  (`docker compose --profile mcp up -d --build mcp docker-restart-proxy`).

## [0.8.0] - 2026-10-05

Status: beta. This release covers three areas. The first is **a reading and
search interface you can actually work in**: a new Search page, time windows
on every list, local-time timestamps, and a full accessibility and layout pass
over the admin app. The second is **accounts**: Reader, Scraper and Admin
roles, user management, a profile page, and an optional public read-only
mode. The third is **making the pipeline harder to fool**: it
checks that the LLM can really run inference before a run uses it, refuses
broken generated text instead of publishing it, and stops a single bad scrape
from blocking a domain for months. It also fixes a fresh install, which used
to start and then do nothing.

### Added

- **Three account roles.**
  - **Reader:** reads everything, including full article text and Search, and
    changes nothing.
  - **Scraper:** also fetches articles and runs summaries, analysis, bias
    ratings and scrapes.
  - **Admin:** also uses Admin Tools, changes all configuration, and manages
    users.

  Pages hide the buttons a role can't use, and routes refuse the actions
  (403).
- **User management** (`/admin/users`, admins only). Add accounts, change
  their email, role and active status, set a new password, or delete them. You
  can't change your own role, disable yourself or delete yourself, and the app
  refuses anything that would leave no active admin. A disabled account can't
  sign in and loses any session it already had.
- **A profile page** (`/auth/profile`). It shows your username, role, sign-up
  date and last sign-in, and lets you change your email or password (both ask
  for your current password).
- **An account menu, top right.** Signed out, it's a Sign in button. Signed
  in, a round person button opens Profile, Users and Admin Tools (admins only)
  and Sign out. It replaces the Admin Tools header button, and Sign out is now
  a POST.
- **`PUBLIC_READ_ACCESS`** (`.env`, default `false`). When on, signed-out
  visitors can read Headlines, Grouped Stories, All Stories, the topic filters,
  story pages and article summaries. They never get scraped article text,
  scrape details, Search, the Fetch page or any action button. An article page
  shows them the summary and a link to the publisher.
- **A Search page** (`/admin/search`, in the sidebar). Stories and Articles
  tabs share the query, time window and sort. Results are dense, sortable
  tables, 50 rows a page: Left / Center / Right counts and sources per story,
  and an L / LL / C / LR / R bias chip per article with the exact score on
  hover. Custom date ranges are supported. With no query, results are newest
  first; with a query, best match first.
- **Time windows on the story lists.** All Stories and Grouped Stories default
  to the last 7 days, with 24 hours, 30 days and All time options. A story is
  shown if any of its articles falls in the window, and it is shown with all
  of its articles.
- **`DISPLAY_TIMEZONE`** (`.env`, IANA name, default `UTC`). The time zone all
  aggregator dates are shown in. Timestamps now read "3 hours ago", with the
  exact local time on hover.
- **Better pagination.** First and Last buttons, and a page-number box for
  jumping straight to a page.
- **Default config on a fresh install.** Topics, RSS feeds, prompts,
  scheduled fetches, the pipeline schedule, ingestion blocks and the scrape
  blocklist are now seeded by `bootstrap_admin.py` (`aggregator/seed_defaults.py`).
  Before this, a fresh install started, logged in, and then did nothing: no
  scheduled runs, nothing fetched, and no prompts to generate with. Seeding
  only inserts what is missing, so it never overwrites anything you've edited.
- **Search stays current by itself.** Each run, fetch-only or full, ends by
  updating Meilisearch with what that run changed (about a minute, and search
  stays up throughout). Before this, the index only changed when rebuilt by
  hand. A full rebuild now updates in chunks instead of wiping the index first.
- **Fetch quality tooling.** `news_fetcher/quality_checks.py` (pure detectors
  for truncated text, leaked prompt labels, acronym casing and figures that
  appear in no source) and `news_fetcher/quality_report.py` (a read-only
  report covering headlines, summaries, grouping, bias and editions). Each
  run's history entry now records headline, grouping-review and edition
  counters, and Langfuse traces carry the story, article or outlet they were
  generated for.
- **Opinion and shopping filters at ingestion.** Opinion and editorial pieces
  (`/opinion/`, `/editorials/`, `/commentisfree/`, "Opinion:" titles) and
  shopping or affiliate roundups (`/shopping/`, `/deals/`) are no longer
  stored. Betting promos and promo-code titles are caught as well.

### Changed

- **Signed-out access is now a choice, and off by default.** Before this
  release, Headlines and the story, article and status pages were open to
  anyone, and `/article/<id>` served the full scraped text of any article
  (article IDs are sequential). Now every page needs an account unless you
  turn on `PUBLIC_READ_ACCESS`, and even then scraped text stays private.
  Signed-in users and public visitors land on Headlines.
- **All Stories now includes single-article stories by default.** A "Hide
  single-article stories" switch filters them out. The sidebar order is now
  Headlines, Grouped Stories, All Stories.
- **The scrape blocklist needs repeated failures.** A domain used to be
  blocked indefinitely after one bad scrape. Now it takes 3 failed articles
  within 48 hours, and the block expires 48 hours after the last failure.
  Domains marked permanent (hard paywalls) are unaffected. The blocklist page
  shows hits, expiry, and a Pending state for domains below the threshold.
- **The pipeline checks for real inference, not just a responding server.** At
  each checkpoint the scheduler makes one real embedding call. If Ollama's
  HTTP server answers but the GPU can't run the model, the run treats Ollama
  as down and degrades the way it does in an ordinary outage, instead of
  spending hours timing out.
- **A run on the fallback Ollama host re-checks the primary on schedule.**
  Before this, a long job that never went idle never noticed the primary
  coming back.
- **Story summary prompts have a size limit.** Article text in a summary
  prompt shares a 9,000-character budget (1,500 per article at most). Very
  large stories had been overflowing Ollama's default context, and their
  summaries came back empty or cut off.
- **The edition duplicate check is stricter.** Two stories that share title
  words now also need closely matching article embeddings before one is
  dropped as a duplicate of the other. Some common words are ignored as well.
  Replayed over 30 editions, wrongly flagged pairs fell from 45 to 6.
- **The entity veto in grouping** no longer splits one event into two stories
  just because two headlines name different countries; it stands down when
  the headlines share a real subject word.
- **Outlet names.** Bare domains (`nypost.com`, `cnn.com`) map to the outlet's
  real name, and AllSides name variants (PBS News, The Washington Times,
  Breitbart News Network) now match their ratings.
- **Admin UI refresh.**
  - Text meets WCAG AA contrast in both themes.
  - Colours live in one shared stylesheet (`aggregator/static/css/theme.css`).
  - Emoji are replaced with inline SVG icons.
  - Long button labels use sentence case.
  - "Hide single-article stories" is a real switch.
  - Search table headers stay visible while scrolling.
  - Story cards have one information line, a compact Left / Center / Right box
    and side-by-side buttons.
  - No text is smaller than 12px.
  - Each page type has one centred content width.
- **Code layout.** `aggregator/blueprints/admin.py` and
  `news_fetcher/fetch_and_store_articles.py` are now packages. This is pure
  code motion; no URLs or behaviour changed.

### Removed

- **"Rebuild Story Grouping"** and `force_regroup_all()`. It regenerated
  every embedding, deleted every story, and then crashed on any install that
  had ever published an edition, before it finished. For targeted repairs,
  use Ollama catch-up and Reclassify Articles in Admin Tools instead.

### Fixed

- **`bootstrap_admin.py` on an existing install.** It used to mark pending
  migrations as already applied, so `flask db upgrade` could never run them.
  It now stamps only an empty database, upgrades a migrated one, and stops
  with instructions for anything in between.
- **Merging duplicate outlets orphaned the moved articles.** Their outlet was
  set to NULL. Fixed, and the surviving outlet's bias is now copied onto them.
- **Headlines that were really error messages.** Output such as "(Error: Input
  transcripts are missing...)" is now rejected and retried next run, instead
  of being stored as the story's headline.
- **Acronyms in headlines** ("Gop", "Nato", "Team Usa") are corrected to their
  usual capitalisation before a headline is stored.
- **Cut-off summaries.** A story summary under 200 characters, or one that
  doesn't end a sentence, is rejected and retried next run instead of being
  published.
- **One article counted as several blocklist hits**, because each URL variant
  of the same article was counted separately. A single Fox News article was
  enough to block the domain.
- **Grouping merges orphaned articles.** `regroup_ungrouped_stories()` left
  every article it merged with no story at all, and the grouping review left
  the stories it emptied behind. Both now also move a vacated story's edition
  slot to the story it merged into, instead of dropping it.
- **Long outlet names** in bias tags now truncate instead of overflowing.
- **The article page's theme button** was unstyled. **The search table** no
  longer runs off the edge of 1100–1279px screens.

### Security

- **Scraped and generated HTML is cleaned at display time**, not only when
  it's stored. Two template filters, `clean_html` and `plain_text_br`
  (`aggregator/html_safety.py`), replace `| safe`. Links and images are limited
  to `http`, `https` and `mailto` at both stages.
- See also the accounts and public-access changes under Added and Changed.

### Upgrade Notes

- Pull the update, rebuild, run migrations, and restart the scheduler:

  ```bash
  docker compose up -d --build
  docker compose exec app flask db upgrade
  docker compose restart scheduler
  ```

  `scheduler` loads pipeline code once at startup, so it needs the restart
  for the inference check, blocklist, summary and dedupe changes to take
  effect.
- **Two migrations.**
  - **`c8e2f4a6b1d3` (user roles):** adds role, active flag and sign-in
    timestamps to `users`. **Every existing account becomes Admin**, because
    before this release any account could do everything, so nobody loses
    access. Lower roles afterwards at `/admin/users` if you want to. New
    accounts default to Reader.
  - **`a4b7f0d92c31` (scrape blocklist hit counts and expiry):** it only adds
    columns, and then adjusts existing rows:
    - **Automatic blocks:** domains you blocked automatically stay blocked for
      one more 48-hour window, then follow the new 3-hit rule, so you won't get
      a flood of paywall content from every domain at once.
    - **Permanent paywall domains:** 13 hard-paywall domains from the original
      seed list are set back to permanent if their rows exist (nytimes.com,
      wsj.com, ft.com, washingtonpost.com, theathletic.com, bloomberg.com,
      thetimes.co.uk, economist.com, newyorker.com, foreignpolicy.com, hbr.org,
      seekingalpha.com, barrons.com). On the maintainer's database an
      unblock/re-add cycle had silently changed them to non-permanent. If you
      made one of them non-permanent on purpose, check it after upgrading. Rows
      you've deleted are not re-added.
- **New optional settings:**
  - `DISPLAY_TIMEZONE` (defaults to `UTC`): the time zone dates are shown in.
  - `PUBLIC_READ_ACCESS` (defaults to `false`): set it to `true` to keep
    Headlines and story pages readable without an account, as they were
    before this release (now without scraped text).

  After changing either one in `.env`, run `docker compose up -d app`; a
  restart doesn't re-read `.env`.
- **If visitors used to read Headlines or story pages without logging in**,
  they will get the login page until you set `PUBLIC_READ_ACCESS=true`.
- **Search after upgrading:** documents now carry time fields that the window
  filter uses. Until the index is rebuilt, older documents drop out of
  windowed searches. Rebuild it once, in its own process; on a large database
  this takes a while (about 80 minutes for 115k articles):

  ```bash
  docker exec -w /app -e PYTHONPATH=/app muckscraper-app-1 python3 -m aggregator.search
  ```

---

## [0.7.0] - 2026-09-08

Status: beta. The theme of this release is **splitting cost from quality in
the LLM pipeline, and closing the loop on both GitHub issues that shaped
0.6.0**: LLM calls can now be routed per-tier to different providers, so the
~1,140 mechanical calls in a run can run locally while the ~65 summaries and
deep reports go somewhere better. Alongside that, several rounds of
grouping-accuracy fixes and content-quality filters landed, closing out
issues #1 and #8 for good.

### Added

- **Per-tier LLM provider routing (GitHub issue #8)** — `LLM_PROVIDER` is now
  the quality-tier provider and the optional `LLM_FAST_PROVIDER` overrides
  the fast tier, defaulting to `LLM_PROVIDER` when unset so single-provider
  installs are unchanged. `llm_client.provider_for_tier(tier)` is the one
  place that should ever be asked which backend serves a call.
- **A generic OpenAI-compatible provider** — `openrouter` speaks
  `chat/completions` against any base URL (`OPENROUTER_HOST`), so DeepSeek,
  OpenAI, Together, or a local vLLM endpoint all work with no new code.
  Built on the same client Groq already used.
- **Tier-aware LLM health checks and status** — `check_llm_status(tier=)` and
  `is_configured(tier=)` gate a pipeline stage on the backend that stage
  actually uses, instead of one boolean for the whole pipeline. With split
  routing, one tier being down is now the normal steady state rather than a
  fault, so the pipeline degrades per-stage instead of stopping outright.
- **What gets fetched is now fully DB-backed (GitHub issue #1, final slice)**
  — `ScheduledFetch` (`/admin/scheduled-fetches`) replaces the hardcoded
  NewsAPI/GNews query list, read fresh at the top of every run with no
  restart needed; `IngestionBlock` (`/admin/ingestion-blocks`) replaces
  `BLOCKED_SOURCES`/`BLOCKED_TITLE_KEYWORDS` with CRUD and a `kind` column
  (`source` / `title_keyword`).
- **An entity-veto guardrail on LLM grouping decisions** — `story_grouper.py`
  now rejects an LLM-approved match when the article and the destination
  story name different, non-overlapping countries, catching cases where the
  model approved a match on a shared boilerplate phrase ("death toll rises
  to X") with no real topical connection.
- **A confirmation dialog on "Rebuild Story Grouping"** in Admin Tools — this
  bulk action regenerates every article's embedding and reassigns it from
  scratch, and had no guard at all despite sitting next to two other
  destructive actions that do.
- **Content-quality filters at ingestion**: sports-betting tipster sites and
  betting-section/TV-listings stubs, syndicated advice columns (anchored to
  the column name so news coverage *about* a columnist isn't caught), and
  league/club PR sites, press-release wires, and `news.google.com`.
- **An independence floor on corroboration claims** — outlets whose stored
  content is a blocked paywall (0 chars) or a thin RSS stub no longer count
  toward a story's "N outlets reported this," which had been inflating
  every such claim (18 of 20 stories in one audited edition advertised
  multiple outlets when only 10 actually had more than one source above
  the floor).

### Changed

- **Headline generation now runs in one batch pass on the quality tier**,
  after grouping settles, instead of inline per-article interleaved with
  fast-tier grouping/classification calls. On a box where the model doesn't
  fit in VRAM, alternating tiers per call was costing ~40 minutes/run in
  pure model-swap time; batching next to the summary phase (which loads the
  same model anyway) costs about 8 minutes instead.
- The stale `GROQ_MODEL` default (a model Groq has since retired) was
  removed rather than replaced — an unset model now fails once at the
  config gate instead of 404ing on every request.
- `normalize_title_tokens()` is now memoized (`@lru_cache`), and
  `store_articles()` no longer eager-loads every recent story's articles
  up front — only the rare Python-fallback grouping path needs them, and
  pgvector does the real match in SQL without touching that relationship.

### Fixed

- **The grouping review could match an article against itself**, so the
  safety net built to catch and correct misgrouped articles could never
  actually move one — it always "confirmed" the article's existing
  placement at a fabricated similarity of exactly 1.0.
- **Three compounding bugs in `title_overlap_review`'s incumbent handling**:
  an article's current story could fail to make the LLM's candidate slate
  at all; even when present, the incumbent lost to superficial title
  overlap and list-position bias; and a story's stale headline (from before
  it lost an article) could hijack matching outright before the LLM step
  ever ran. All three fixed — candidate-slate pinning, an explicit
  `[CURRENT STORY]` label with a burden-of-proof prompt rule, and clearing
  a story's headline on any article departure rather than only when it
  drops to a single article.
- `headline_generated_at` is now backfilled for existing headlines, so they
  read as current instead of perpetually stale under the new staleness
  check.
- Two small dead-code spots from an earlier code audit: an unreachable
  Playwright JS fallback gated behind a literal `if False`, and a redundant
  duplicate-detection branch that could never change the outcome.

### Upgrade Notes

- Pull the update and run migrations:

  ```bash
  docker compose up -d --build
  docker compose exec app flask db upgrade
  ```

- **Restart the `scheduler` container after upgrading.** It imports pipeline
  code once at process startup and never reloads it — a `git pull` alone
  does not put any of this release's fixes into effect.
- `LLM_FAST_PROVIDER` is optional and defaults to `LLM_PROVIDER` when blank,
  so an install that only ever set `LLM_PROVIDER` sees no behavior change.
- `ScheduledFetch` and `IngestionBlock` are seeded from the values that used
  to be hardcoded, so an existing install keeps fetching and blocking
  exactly what it did before, on both migrations.

---

## [0.6.0] - 2026-08-08

Status: beta. The theme of this release is **configuration moving out of the
source and into the database**: topics, RSS feeds, LLM prompts, and the pipeline
run schedule are all editable from the admin UI now, so running your own instance
no longer means editing Python to change what gets fetched or how it gets
summarized. This release also adds two more LLM providers, makes the app safe to
run with multiple workers, and closes several security issues.

### Added

- **Admin-configurable pipeline (GitHub issue #1)** — the largest change in this release:
  - **Topics** are now a `Topic` model with icon/sort-order/active columns, managed at `/admin/topics`, replacing the hardcoded `constants.py:TOPICS` list
  - **RSS feeds** are now an `RssFeed` model keyed by `(url, bucket)`, managed at `/admin/rss-feeds`, replacing the three hardcoded feed lists in `rss_fetcher.py`
  - **LLM prompts** are now a `PromptTemplate` model with an immutable `default_text` and an editable `current_text`, managed at `/admin/prompts` with per-prompt reset-to-default and save-time placeholder validation
  - **Pipeline run schedule** is now a `PipelineSchedule` model (hour + fetch-only/full-pipeline + active), managed at `/admin/pipeline-schedule`, with a banner warning when the scheduler needs a restart to pick up changes
- **`install.sh`** — one-command setup: bootstraps `.env`, generates `SECRET_KEY`, warns on placeholder values, brings up postgres/meilisearch/app, runs `bootstrap_admin.py`, starts the scheduler
- **Additional LLM providers** — `LLM_PROVIDER` now accepts `groq` and `gemini` alongside `ollama`, with provider-specific model/embedding settings and Groq rate-limit retry
- **Fast model tier** — `OLLAMA_FAST_MODEL` (and the Gemini/Groq equivalents) routes the ~1,100 high-volume mechanical calls per run (grouping confirmation, topic classification, headline generation, outlet bias) to a smaller model, while summaries and deep reports stay on the main model. Defaults to the main model, so leaving it unset preserves the previous single-model behavior
- **Fallback Ollama host** with automatic recovery back to the primary (`OLLAMA_FALLBACK_HOST`, `OLLAMA_PRIMARY_RECHECK_SECONDS`)
- **Headlines section** (`/headlines`) — a plain-list view of the current published edition
- **Persistent sidebar navigation** across all non-settings pages, via shared partials
- **Container restart from Admin Tools**, backed by a separate small `docker_restart_proxy` service that holds the Docker socket so the public-facing app never has to. Refuses restarts that would interrupt a running operation, with an explicit override
- **Background execution with status polling for bulk admin actions** (GitHub issue #3), so long-running maintenance no longer hits the worker timeout
- **Optional automatic article-level deep analysis** during story fill, off by default (community PR #19)
- **Expanded topic taxonomy** — seven categories, splitting out US News and International News

### Changed

- Gunicorn now runs multiple workers (`GUNICORN_WORKERS`, default 2). Task claiming was made process-safe with an atomic Postgres upsert, replacing in-process locks that only coordinated threads within a single worker
- Story grouping uses a pgvector query instead of a Python cosine scan
- Editions collapsed to morning/evening only, with the morning window widened
- Headline ranking consolidated from up to five passes per pipeline run down to one
- Consolidated duplicated bias-bucket, aggregator-filter, and RSS-enrichment logic into shared helpers
- Orphaned `running` task statuses are now reconciled by staleness rather than by "found at boot", which is correct under multiple workers (community PR #20)
- Editions are published even without the private headline-ranking plugin, falling back to recency-ordered stories (community PR #16)

### Fixed

- **Every stored article generated a headline**, including single-article stories — an ORM relationship was double-counting a story's articles, so the `>= 2` guards were always true. Roughly 295 LLM calls per run, most of them wasted
- Outlet names taken from RSS channel titles could produce a fake outlet — Washington Post's world feed is titled "World" — so outlet names now resolve from the article URL domain where the feed title is unreliable
- Summary and deep-report generation failed silently when the LLM was unreachable; all four call sites now log a warning
- Labor disputes and political action at sports venues were classified as Sports rather than US Politics
- `story.articles` could silently drop the newest articles when truncated for prompts, because the relationship has no defined order
- Datetime comparison crash parsing NewsAPI/GNews articles (naive vs. aware)
- Missing `topics` columns after upgrading a database already stamped past the migration (community PR #10)
- Single-article view was lost after submitting a bias rating (community PR #12)
- Invisible button text on the article detail page (GitHub issue #5)
- Broken "Back to Feed" links across four admin templates

### Security

- **CSRF protection** (`CSRFProtect`) enabled app-wide, with tokens on all admin/auth POST forms and AJAX calls
- **A real `SECRET_KEY` is now required at startup** instead of silently falling back to a development default — enforced on both the admin app and the read-only public app
- **Open redirect** fixed in `redirect_to_articles()`, which was missing the `netloc` check the login flow already had
- **Postgres and the admin app are no longer bound to all interfaces**, so a default install does not expose them to the public internet
- **`.gitignore` now covers `.env` backups and variants** (`.env.*`, with `.env.sample` negated). Previously only plain `.env` was ignored, so a stray `.env.bak` holding live credentials could be committed by `git add -A`
- Case-sensitive matching in `BLOCKED_TITLE_KEYWORDS` meant capitalized entries could never match a lowercased title, silently disabling much of the filter
- Detailed Ollama host/role status moved off the public route

### Upgrade Notes

- For an existing install, pull the update and run migrations:

  ```bash
  docker compose up -d --build
  docker compose exec app flask db upgrade
  ```

- **Restart the `scheduler` container after upgrading.** Pipeline schedule rows become APScheduler jobs at process startup and are not re-read live.
- All new settings are optional and default to previous behavior. `OLLAMA_FAST_MODEL`, `GEMINI_FAST_MODEL`, and `GROQ_FAST_MODEL` fall back to the main model when unset; `GUNICORN_WORKERS` defaults to 2.
- Topics and prompts upgrade cleanly. The topics migration matches your existing rows by name and only fills in the new icon/sort-order columns, so custom topics are preserved. Prompts are seeded with their shipped defaults.
- **If you customized the RSS feed lists in `news_fetcher/rss_fetcher.py`, back them up before upgrading.** The migration seeds the `rss_feeds` table from this project's default lists, and `rss_fetcher.py` now reads feeds only from the database — so your edits to that file will stop taking effect and will not be carried over. Re-add them at `/admin/rss-feeds` after upgrading (they can be re-added at any time; nothing is destroyed in the file itself).
- More generally, editing `constants.py` or `rss_fetcher.py` to change topics or feeds no longer has any effect. Use `/admin/topics` and `/admin/rss-feeds` instead.

---

## [0.5.0] - 2026-06-03

Status: beta candidate. MuckScraper is moving from early alpha into beta: the
core fetch, grouping, admin, and edition workflows are now usable end-to-end on a
fresh install, while source balance, scrape quality, and headline-selection
tuning remain active areas of work.

### Added

- **Fresh-install bootstrap**:
  - `bootstrap_admin.py` initializes the database, stamps Alembic current for a fresh schema, and creates or updates the admin user from `.env`
  - `.env.sample` now includes `ADMIN_USERNAME`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD`
  - README install flow now starts core services, runs bootstrap, then starts the scheduler
- **Admin and operations tooling**:
  - new Admin Tools page centralizes maintenance actions
  - Meilisearch-backed admin search support with rebuild/status endpoints
  - expanded troubleshooting guide for scheduler, database, scrape, and run-metric checks
- **Scrape telemetry expansion**:
  - persisted scrape status, method, failure reason, and HTTP status now flow through ingestion, retries, and admin tooling
  - scrape outcome history is stored over time for operational review
  - low-value article detection flags roundups, live updates, video pages, and weak/duplicative scrape output
- **Edition and headline hardening**:
  - same-event headline candidates are filtered before publish
  - edition backfill continues down the ranked list to preserve edition size after duplicate removals
  - editions are capped at 20 stories even after mixed-coverage reservation and balance fills
  - previous-edition repeats are suppressed unless the story has new articles
  - stories with leftish and rightish coverage are favored during edition selection
- **Source-balance and RSS enrichment**:
  - added targeted right/center-right and international sources including Reason, National Post, The Telegraph, Toronto Sun, Washington Examiner, Newsmax, and Daily Wire
  - added bias lookup/normalization support for new outlets
  - added left and right targeted enrichment passes around headline ranking
- **Summary quality guardrails**:
  - story summaries and deep reports now skip generation when no article has enough readable scraped content
  - prompt filtering reduces misgrouped/outlier articles before story summaries and deep reports
- **Archived edition images**:
  - edition-story image metadata is stored on `EditionStory`
  - archived local copies can be generated from story article images for stable published output
  - low-resolution headline images are filtered out instead of shown as blurry thumbnails
- **Grouping review fields** on articles to support higher-scrutiny grouping workflows
- **Updated README screenshots** for story reader, bias tags, and article reader

### Changed

- Docker Compose no longer includes personal Langfuse or n8n environment hooks by default
- README now treats n8n, Matrix notifications, and similar workflow hooks as optional personal integrations
- Flask app now runs through `boot.sh` and Gunicorn in the container
- Scheduler startup catch-up logic waits for the next scheduled run unless a scheduled slot was actually missed
- Static headline export now defaults to the latest edition instead of rebuilding every historical edition on every run
- `process_current_edition()` skips unchanged stable stories earlier instead of repeatedly reconsidering them for summary work
- Story grouping now eager-loads recent story articles for the hot matching path and logs the configured lookback window
- Scraper retry behavior keeps degraded domains cooled down even when a URL-level fallback succeeds
- High-cost scrape variant fan-out is skipped after strong terminal failures like `401`, `403`, `404`, and `410`
- Edition dedupe matching was tightened to reduce false positives driven by generic political/process words
- README and project map were cleaned up so public repo docs no longer depend on deployment-specific/private headline-site files

### Fixed

- Fresh installs failing when `create_admin.py` ran before the `users` table existed
- Compose warnings for removed personal Langfuse/n8n variables in default installs
- Real same-event duplicate clusters making it into the same published edition
- Editions occasionally exceeding the 20-story target during balance fill
- Repeated stories carrying forward unchanged from the immediately previous edition
- Summaries and deep reports hallucinating from title-only article sets with no readable content
- Excessive retry churn on chronically blocked scrape domains
- Misleading public docs and repo-map references to deployment-specific paths
- Confusing Alembic migration filename mismatch for the archived-edition-image revision

### Upgrade Notes

- For a fresh install:

  ```bash
  cp .env.sample .env
  # Edit .env with API keys, model host, database settings, and admin login
  docker compose up -d --build postgres meilisearch app
  docker compose exec app python bootstrap_admin.py
  docker compose up -d scheduler
  ```

- For an existing install, pull the update and run migrations:

  ```bash
  docker compose up -d --build
  docker compose exec app flask db upgrade
  ```

- `create_admin.py` still exists, but `bootstrap_admin.py` is now the recommended first-run setup path.
- Langfuse and n8n are no longer part of the default Compose environment. Add them with your own override/env wiring if you use those personal workflows.

---
 
## [0.4.0] - 2026-05-04
 
### Added
 
- **Edition deduplication hardening**:
  - `seen_story_ids` set added to `publish_edition()` candidate loop — prevents a story appearing twice if it exists multiple times in the candidate pool
  - Final `top_20` slice now runs through a dedup pass before slicing
  - `UniqueConstraint('edition_id', 'story_id')` added to `EditionStory` model as a database-level safety net
- **Repeat story window expanded** — edition eligibility check now looks back across all editions published in the last 24 hours, not just the immediately previous edition. Prevents stories from recycling by skipping a single cycle
- **Story age filter** — `publish_edition()` candidate query now filters to stories created within the last 3 days. Previously, high-scoring old stories could remain in the candidate pool indefinitely
- **Carried-over story age cap** — fallback carried stories capped at 48 hours old. Previously, arbitrarily old stories could pad an edition if fewer than 20 fresh stories were available
- **Unscraped single-article story exclusion** — stories with exactly one article and no scraped content are excluded from edition eligibility
- **Video prefix stripping in story grouper** — `strip_video_prefix()` strips "WATCH:", "VIDEO:", "LIVE:", "LISTEN:", "BREAKING:", "PHOTOS:", "GALLERY:" and `[WATCH]` variants before embedding and before LLM title comparison. Prevents media-type prefixes from distorting semantic similarity scores
- **Outlet name normalization** — `normalize_source_name()` expanded with partial-match patterns for all major outlets, eliminating feed-title variants like "NPR Topics: News", "Al Jazeera – Breaking News, World News and Video from Al Jazeera", "NYT > World News", "World news | The Guardian"
- **`merge_duplicate_outlets()` admin function** — normalizes all outlet names and merges duplicates. Accessible from admin hamburger menu as "Merge Duplicate Outlets". Returns renamed/deleted/reassigned counts
### Changed
 
- `LOWER_THRESHOLD` in `story_grouper.py` lowered from `0.80` to `0.68` — gives Ollama more opportunity to confirm semantically equivalent but differently worded headlines
- Embeddings now generated from `title + content[:200]` snippet rather than title alone — anchors similarity to event substance, not surface wording
- `merge_duplicate_outlets()` now uses raw SQL `UPDATE articles SET outlet_id = :canonical WHERE outlet_id = :dup` with a post-update verification count before executing `DELETE` — eliminates article orphaning on merge
### Fixed
 
- Duplicate story IDs appearing in the same edition (same story_id at multiple ranks)
- `merge_duplicate_outlets()` orphaning articles — articles were being left with `outlet_id = NULL` when duplicate outlet records were deleted before article reassignment completed
---
 
## [0.3.0] - 2026-04-14
 
### Added
 
- **Image capture and display** — `image_url` added to Article model, populated from NewsAPI (`urlToImage`) and GNews (`image`). Images shown in articles feed
- **`backfill_images.py`** — utility to backfill image URLs from stored raw API payloads
- **Langfuse observability** — all LLM calls instrumented with tracing across summarizer, story grouper, headline generator, outlet bias, topic classifier
- **Authentication** — Flask-Login based auth with login page, admin user creation script (`create_admin.py`), and protected admin routes
- **Blueprint architecture** — routes split into blueprints:
  - `admin.py` — all write and trigger routes requiring authentication
  - `auth.py` — login/logout
- **`filters.py`** — Jinja2 template filters extracted from app factory and registered via `register_filters(app)`
- **`constants.py`** — shared `TOPICS` and `AGGREGATORS` constants extracted from app factory
- **Scrape blocklist** — automatic detection and blocking of bad scrapes:
  - Strong indicators: login walls, captchas, bot detection, subscriber gates
  - Weak indicators: short content with sign-in/subscribe text
  - Duplicate detection: content near-identical to 2+ other articles from same outlet flagged as login/error page
  - Pre-populated permanent blocklist of hard-paywalled domains (NYT, WSJ, FT, Bloomberg, etc.)
  - `audit_existing_scrapes()` — retroactive scan of all stored content
  - `/scrape-blocklist` admin page — view blocked domains, unblock auto-blocked entries, trigger audit
- **New Alembic migrations**: `image_url` on articles and `scrape_blocklist` table
- **Gunicorn** — replaces Flask development server in production
### Changed
 
- Scheduler fetch times changed to 4 daily runs at 12am, 7am, 12pm, 6pm Eastern
- Scheduler categories restructured: Top News, World News, US Politics, Business & Economy, Science & Health, Technology, National Security & Foreign Policy
- `regroup_ungrouped_stories()` replaced O(n²) Python cosine loop with pgvector `<=>` nearest-neighbour SQL query
- Force Re-group button now requires confirmation before executing
- `create_app()` reduced to wiring only
### Fixed
 
- Duplicate `summarize_article` definition in `summarizer.py`
- `cleanup_duplicates.py` double app instantiation
- Alembic migration branch conflict
- Duplicate CSS block in `article.html`
---
 
## [0.2.2] - 2026-03-21
 
### Added
- **Collapsible sidebar** — toggle to icon-only mode, state saved in localStorage
- **Grouped Stories view** — dedicated `/multi-stories` page showing only stories with 2+ articles, paginated at 50
- **All Stories view** — explicit link in sidebar to view unfiltered stories
- **Sticky header** with hamburger menu (☰) — maintenance buttons moved from sidebar into a cleaner dropdown
- **Aggregator deduplication** — Yahoo News, Google News, MSN, AOL articles hidden per story when original source content exists
- **Local timezone conversion** — article dates displayed in user's local timezone via JavaScript
- **Published and fetched timestamps** — both the original publish date and MuckScraper fetch date shown per article
- **`fetched_at` column** added to Article model
- **Single linkage story matching** — new articles now compared against every article in a story for best similarity match, not just the first
- **Story ordering** by most recent article date instead of story creation date
- **`cleanup_duplicates.py`** — maintenance script for deduplicating articles (work in progress)
### Changed
- Maintenance buttons moved from sidebar footer to hamburger menu in header
- Sidebar now shows "All Stories" and "Grouped Stories" navigation links
### Fixed
- Story ordering now reflects latest news rather than when the story was first created
---
 
## [0.2.1] - 2026-03-20
 
### Added
- AI-generated wire service style headlines for multi-article stories
- Single-article story filter toggle — hide/show stories with only one article
- `headline_generator.py` — new module for story headline generation
- Headlines generated automatically when second article added to a story
- Headlines generated during Ollama catchup for existing multi-article stories
### Changed
- Replaced all `print()` statements with proper Python `logging` module across all news_fetcher files
- Story display now shows AI headline when available, falls back to auto-generated title
---
 
## [0.2.0] - 2026-03-19
 
### Added
- **pgvector story clustering** — replaced Ollama prompt-based grouping with vector embeddings using `nomic-embed-text`
- **LLM topic classifier** — articles classified into topics by Ollama based on content
- **Pagination** — 25 stories per page with prev/next navigation
- **Force Re-group button** — rebuilds all story groupings from scratch using vector similarity
- **Reclassify Topics button** — reclassifies all existing articles into the new topic system
- **Wake Ollama button** — sends Wake on LAN magic packet to Ollama machine
- **Per-article [scrape] button** — appears on articles missing full text
- **Global ↻ Scrape Missing button** — bulk re-scrapes up to 20 articles missing full text
- `python-readability` for smarter article content extraction
- Googlebot user agent fallback for soft-paywalled sites
- archive.ph fallback when all other scraping strategies fail
- DB indexes on articles and stories tables for faster queries
- Raw API payload storage with 30-day auto-cleanup
- `restart.sh` script for soft rebuilds that preserve the database
- Screenshots added to README
### Changed
- Topics redesigned — now 7 categories classified by LLM content analysis
- Scheduler fetch configurations updated
- TOPICS list simplified
### Fixed
- Ollama catchup button breaking article links and summarization
- Re-grouping creating new stories instead of only matching existing ones
- Auto-summarization capped to 10 stories per batch to prevent timeouts
- HTML tags being sent to Ollama in summaries
- Content snippet size increased from 500 to 1500 chars per article
- Force regroup foreign key violation on story_topics table
- numpy array boolean evaluation error in story grouper
---
 
## [0.1.3] - 2026-03-17
 
### Added
- `python-readability` for smarter article content extraction
- Googlebot user agent fallback for soft-paywalled sites
- archive.ph fallback when all other scraping strategies fail
- Per-article `[scrape]` button for articles missing full text
- Global ↻ Scrape Missing sidebar button
- DB indexes on key columns
- Raw API payload storage with 30-day auto-cleanup
- `restart.sh` script for soft rebuilds that preserve the database
### Fixed
- Ollama catchup button breaking article links and summarization
- Re-grouping creating new stories instead of only matching existing ones
- Auto-summarization capped to 10 stories per batch
- HTML tags being sent to Ollama in summaries
---
 
## [0.1.2] - 2026-03-13
 
### Added
- Full article scraping with BeautifulSoup and Playwright fallback
- Sanitized HTML storage for scraped articles
- Article reader page at `/article/<id>`
- LLM story grouping using keyword pre-filter and Ollama match decision
- Smart Brevity summary format
- Dark/light mode toggle with localStorage persistence
- Sticky sidebar with purple accent and drop shadow
- Ollama Catchup button
- Automatic Ollama catchup when scheduler detects Ollama came back online
- Smart restart timer
- `AppSetting` model for persisting state across container restarts
- Many-to-many topic tagging for articles and stories
- GNews as a second news source alongside NewsAPI
- `destroy.sh` and `restart.sh` maintenance scripts
- `.env` support for all credentials and configuration
### Fixed
- Race condition causing duplicate topic creation
- Scheduler running stale cached code after restarts
- `POSTGRES_USER` typo in `docker-compose.yml`
- Removed standalone `news_fetcher` container
---
 
## [0.1.0] - 2026-03-10
 
### Added
- Initial release
- Flask + PostgreSQL + Docker Compose setup
- NewsAPI integration with scheduled fetching every 3 hours
- Outlet-level political bias scoring via Ollama (1=Left to 5=Right)
- On-demand AI story summarization via Ollama
- Source blocklist for filtering unwanted domains and title patterns
- Ollama online/offline status indicator
- Per-article and per-outlet bias rating buttons
- MIT License
- README documentation
