# Then & Now Research

A script-driven celebrity media research tool. It reads a Then & Now video
script, works out what each cast member's section actually talks about, builds
short, specific image searches for each topic, runs them on several sources
through your own SearXNG instance, removes the wrong person and duplicate
photos, and shows **every** remaining candidate — with source links — for the
editor to choose from. Nothing is downloaded and no AI judges image quality.

```
Script ─► cast & sections ─► facts ─► search intents ─► template queries ─► validator
      ─► sources (in your priority order, cached) ─► identity check ─► size limit
      ─► duplicate merge ─► results by cast member / category / query / source
```

## Setup

1. **SearXNG** (the search backend). A ready config is in `deploy/searxng/`
   (Google Images, Yandex Images, Qwant Images and Flickr enabled, and a longer
   engine timeout, since image engines are slow):

   ```bash
   cd deploy/searxng && docker compose up -d
   ```

   Set a random `secret_key` in `deploy/searxng/core-config/settings.yml` first.

2. **Python packages**

   ```bash
   python -m venv venv
   venv\Scripts\pip install -r requirements.txt
   ```

3. **Face-verification models** (OpenCV YuNet + SFace, ~39 MB, run locally):

   ```bash
   venv\Scripts\python backend\setup_models.py
   ```

   Without them the app still works; identity then relies on captions only.

4. **Configuration**: copy `.env.example` to `.env`. For AI script analysis add
   `ANTHROPIC_API_KEY` (optional; the free built-in rules are used otherwise).

5. **Run**

   ```bash
   venv\Scripts\python backend\main.py
   ```

   Open http://127.0.0.1:5000. The first visit asks you to create the admin
   account. After that, add each editor on the **Team** page; everyone signs in
   with their own name and password.

## Hosting it for the team

See **[DEPLOY.md](DEPLOY.md)**: the app and SearXNG on Railway, always on,
reachable from any browser, one password per editor. Everyone shares projects,
the search cache, image fingerprints and research history.

## Two research types

**New project** always asks which kind of research the project is (it never
remembers the last choice). Each project stores its type and keeps it.

| | Detailed Research | Then & Now Research |
| --- | --- | --- |
| What it searches | Every visual topic the script discusses: Then, Now, Character, Love Life, Family, Career, Controversy, Events… | Exactly two categories per cast member: **Then** (the actor playing the character in the show) and **Now** (recent real-life photos) |
| The script is used for | The cast and every topic in each section | The show, the cast and their characters only |
| Images per source | Per source, **for every query** | Per source, **for Then and for Now, per cast member** (5 with 3 sources = up to 15 Then + 15 Now, before checks). Query variations are only sent when the first ones fall short. A target, never filled with made-up results |
| Relationships | Their own "Love Life" category | One optional `actor + partner` query inside Now, when the script names a partner; at most 20% of a source's Now photos |
| Extra search | Filed under the person it names | Added to the viewed cast member's Then or Now |
| Refresh | Replaces the topic's results | Replaces a source's photos for that category only when the new search worked; a failed or shorter refresh keeps the earlier photos |

Both use the same sources, priority, identity check, duplicate detection,
minimum size, cache and query log. The two never share cache entries, query
templates or learned statistics. In Then & Now Research the query log also
shows how many photos each search lost to the identity, duplicate and size
checks, and a caption that reads like a ready-made "then and now" graphic is
marked *Possible comparison collage* (not removed: the editor decides).

**Research access** (Team page) is set per editor: *Detailed Research Only*
(the default, and what every editor who existed before had), *Then & Now
Research Only*, or *Both Research Modes*. Admins can always use both and keep
their admin rights whatever is set. Access is checked by the server on every
page and API request, so a hidden button is never the only protection, and a
change takes effect on the editor's next click without signing them out.

## Search queue

Every search, by every editor and in both research types, joins **one
queue**. One search runs at a time (set `MAX_ACTIVE_JOBS` to allow more); the
others wait in the order they were started and begin by themselves when the
one ahead finishes, fails or is stopped.

- The job page shows **"You are #2 in the queue"**, how many are running and
  waiting ahead, and the live progress once it starts. The **Queue** page (and
  the count next to it in the menu) lists everything running and waiting.
  Project names from a research type an editor can't open are not shown to them.
- **Leave the queue / Stop search**: editors can stop their own searches,
  admins anyone's. A waiting search leaves at once; a running one stops within
  a few seconds and keeps the photos it already found (they may not be
  identity-checked yet: **Retry** searches the same thing again, reusing the
  cache).
- The same search started twice while it is still waiting or running is
  queued only once.
- A search that fails, is stopped, or whose worker dies never blocks the
  queue; the next one starts. After a server restart a search that was running
  shows **Retry**, and waiting searches keep their place and continue.

## Using it

- **Script research**: New project → upload the PDF (or paste the script) →
  review the research plan (topics, generated queries, and the queries the
  validator rejected, with reasons) → untick what you don't need or add your own
  queries → Start research.
- **Manual search** (Detailed Research): Projects → Manual search → e.g. `John Stamos Full House`.
  Inside a script project, each cast member also has an "Extra search" box.
- **Images per source** is asked for every project: 20 with 5 sources means up
  to 100 results per query. Every valid, unique result is shown, not just the
  first 20.
- **Sources**: tick them and set the priority (drag or ↑↓). Priority decides
  the order sources are searched and shown, never which ones are hidden. Your
  order is remembered for your next project.
- **Result cards**: *View source* (the page) and *View image* (the file),
  every site the same photo was found on, the identity status, dimensions, and
  *Use / Useful / Not useful* buttons. Those buttons feed **Query insights**,
  and after enough ratings the generator starts preferring the query formats
  that work.
- **Show removed**: anything hidden as "wrong person" or "too small" can still
  be inspected.
- **Refresh**: re-searches a cast member or a topic, ignoring the cache (for
  fresh "now" photos). Otherwise identical searches are reused: for 7 days by
  default, 2 days for "now" and interview searches.
- **Query log**: every query sent to every source, how it was adapted for that
  source, how many results came back, cache hits and errors.

## How the query engine works

`backend/research/`:

| Module | Role |
| --- | --- |
| `fact_extractor.py` | Rule-based script understanding: partners, family, other projects and roles, transformation and health, the actual controversy, events and awards, interviews, scenes, locations, personal details. Storytelling sentences produce nothing. |
| `llm_analyzer.py` | Optional Claude analysis that returns the same facts (never queries), cached per section. |
| `visual_intent.py` | Facts → search intents (the permanent research goal). Everyone gets Character/Then, During the show and Current/Now (or Later life); everything else only when the script mentions it. |
| `then_now.py` | The Then & Now Research planner: exactly one Then and one Now intent per cast member (Now becomes "later life" for an actor who has died), plus the optional partner query. |
| `query_templates.py` | The template library per category, e.g. `{actor} {partner}`, `{actor} {relation_word} {partner}`, `{actor} {partner} couple`. |
| `query_generator.py` | Fills templates, validates them, falls back to the next template, and produces several variations per intent. |
| `query_validator.py` | Checks the person is present, the subject is present, the category is right, and that the query isn't too long, too broad, a "then and now" request, storytelling, or a generic placeholder like "controversy". |

Sources (`backend/search/sources.py`) are independent modules; a blocked or
offline source is logged and skipped while the rest continue. Instagram,
Facebook, X, Reddit, IMDb and news sites are reached through their public pages
indexed by Google Images (`site:` searches). Yahoo has no image engine in
SearXNG.

Identity (`backend/verification/identity.py`) learns each actor's face from
their own most reliable results, separately for the "then" and "now" eras, and
only removes an image when a clearly visible face confidently belongs to
someone else. Duplicates of one photograph share the best evidence.

## Tests

```bash
venv\Scripts\python -m unittest discover -s tests
```

Inspect a script's research plan without searching anything:

```bash
cd backend
..\venv\Scripts\python -m research.research_tasks ..\uploads\script.pdf [--ai]
```
