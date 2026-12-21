# Reading and writing the Wayfare pages

Shared steps for `/wayfare:setup`, `/wayfare:sync`, `/wayfare:check`,
`/wayfare:fares`, `/wayfare:trip` and the agent. `$P` means `${CLAUDE_PLUGIN_ROOT}`. Work in a folder named
`wayfare-work` in the current working directory.

## Tool names

- `Artifact`: `list`, `publish`. Pages are artifacts.
- `ArtifactData`: `get`, `list`, `set`, `update`, `batch` on a page's database.
  Some surfaces call these `read_db` / `write_db` on the `Artifact` tool.
  Load deferred tools with tool search first.
- No artifact tools at all (old Claude Code in a terminal): use the static
  fallback at the end.

## A. Find Wayfare Home

`Artifact` `list`, `scope: "mine"`, `limit: 50`. Wayfare Home is the artifact
titled exactly **Wayfare Home**. If there is none, tell the user to run
`/wayfare:setup` and stop. If there are several, use the newest and say so.

## B. Read the current state

All reads are safe. Use `out_dir` so the documents land in files.

Home (`out_dir: wayfare-work/db/home`):
`get` `private`/`profile`, `private`/`bookings`, `private`/`fares`,
`private`/`status`, `private`/`weather`, `private`/`chats`, `private`/`agent`,
and `index`/`trips`.

For each trip in `index/trips` whose `status` is `upcoming` or `ongoing` and
that has a `url` (never `sample`, `past` or `cancelled`: those pages no longer
update), on that trip page (`out_dir: wayfare-work/db/trips/<slug>`):
`get` `trip`/`data`, `get` `private`/`data`, `list` `actions`.

A missing document is normal. Each result shows the document `version`.
Write every version you saw to `wayfare-work/versions.json`:

```json
{
  "home":  {"index/trips": 5, "private/bookings": 5},
  "trips": {"lisbon-2026-11": {"trip/data": 3, "private/data": 3}}
}
```

List only documents that exist. The build pins every write with these.

## C. Build

```bash
python3 "$P/scripts/wayfare.py" build \
  --bookings wayfare-work/bookings.json \
  --profile  wayfare-work/db/home/private/profile.json \
  --fares    wayfare-work/db/home/private/fares.json \
  --status   wayfare-work/db/home/private/status.json \
  --chats    wayfare-work/db/home/private/chats.json \
  --weather  wayfare-work/db/home/private/weather.json \
  --index    wayfare-work/db/home/index/trips.json \
  --agent    wayfare-work/db/home/private/agent.json \
  --trips-db wayfare-work/db/trips \
  --versions wayfare-work/versions.json \
  --out-dir  wayfare-work/out
```

Missing input files are fine. It prints the trips and open alerts and writes
`wayfare-work/out/plan.json`. If it prints validation errors, fix the booking
JSON (re-read the source email if needed) and build again. Never delete a
booking to silence an error.

## D. Publish pages for new trips

For each entry in `plan.json` → `newTrips`, call `Artifact` publish with:
- `file_path`: the entry's `page`
- `icon`: `map`
- `description`: `<pageTitle>: bookings, gaps and alerts from Wayfare.`
- `capabilities`: the JSON in `wayfare-work/out/capabilities-trip.json`, exactly

Save each new page's url in `wayfare-work/urls.json` as
`{"<slug>": "<url>"}`. Never publish a page for a trip that already has one.

## E. Write each trip page

For each entry in `plan.json` → `trips`: `ArtifactData` `batch` with `url` =
the entry's `url` (or the new url from `urls.json`) and `writes` = the JSON
array in the entry's `batch` file, exactly as written.

## F. Write Wayfare Home

```bash
python3 "$P/scripts/wayfare.py" home-batch --out-dir wayfare-work/out --urls wayfare-work/urls.json
```

Then `ArtifactData` `batch` on the Wayfare Home url with
`wayfare-work/out/home/batch.json`.

If any batch fails because a version changed, read that page again
(section B), rebuild, and write once more. Do not retry more than once; tell
the user instead.

## G. Report

In a few short lines: new trip pages, changed and cancelled bookings, then
open urgent alerts. Do not paste timelines; the pages show them. Do not
repeat booking codes in chat unless the user asks.

## H. Unattended runs (scheduled tasks and page requests)

A scheduled task starts a fresh cloud session. Tested in October 2026:
installed plugins are NOT loaded there, but Gmail, Google Calendar, the
artifact tools, web search and web fetch are, and writes to the Wayfare
pages work without approval. The session's network reaches GitHub, but not
outside APIs unless the environment allows them (dashboard-io.md J).

Before anything else:

1. If the `/wayfare:...` skills are available, use them.
2. Otherwise, if the task has the Wayfare repository attached, it is already
   cloned in the working folder: look for `plugins/wayfare-claude/skills/` in
   the working folder. Then `$P` is that `plugins/wayfare-claude` folder, and
   you follow the skill files in `$P/skills/` directly. Do not clone or
   download the repository again: in auto mode, the safety check blocks
   scripts from code that the run downloaded itself ("Code from External").
3. Only if the working folder has no copy: read `repo` from Wayfare Home
   `private`/`agent` (for example `owner/wayfare`) and run
   `git clone --depth 1 https://github.com/<repo>.git wayfare-plugin`. Then
   `$P` is `wayfare-plugin/plugins/wayfare-claude`. If the safety check then
   blocks a script, do not try to work around it: report that the task needs
   the Wayfare repository attached.
4. If none of these works, stop and report "The Wayfare plugin is not
   available in scheduled runs" in the request status or the task output.

Never ask questions. Never book, pay, change or cancel anything.

## I. Record changes for the user

When a check finds something new that needs the user's attention (a new
trip, a new or changed booking, a new high or medium alert, a delay or a
cancellation), append it to Home `private`/`changes`:
`{"items": [{"at": "<now ISO>", "slug": "<slug>", "summary": "<one or two plain sentences>"}, ...]}`
(keep the newest 50; `set` with `if_version`). Do not record "nothing
changed".

The task's push notification tells the user right away. A trip chat reads
these changes when the user next writes in it.

Scheduled runs do not ring a trip chat's doorbell: in tests they would not
start another task. Only the page buttons ring it (the user's own click).

## J. Keys for live data (optional)

Wayfare never reads API keys from the user's machine or environment
(`scripts/keys.py`). Keys reach a service only as an API credential that the
cloud environment's proxy adds to requests for that service's host.

| What | Service | How the key gets to the run |
|------|---------|-----------------------------|
| Live fares, stay prices and plan prices | SearchApi, Google Flights and Google Hotels engines (`www.searchapi.io`) | An **API credential** on the cloud environment for `www.searchapi.io` (Bearer). The agent proxy adds it to each request; the key never reaches Claude or the scripts. |
| Plan prices when SearchApi cannot answer (optional) | HasData, Google Flights and Google Hotels (`api.hasdata.com`) | An API credential for `api.hasdata.com`: header `x-api-key`, no prefix. Free plan: 1,000 credits a month; one plan check is about 60-80. Fare and stay checks of booked trips do not use it. |
| Fares with Duffel (optional) | Duffel (`api.duffel.com`) | An API credential for `api.duffel.com` (Bearer). |
| Flight status | Public flight page (Flightradar24) | No key. The check skill reads the page with the web fetch tool. (Aviationstack takes its key in the URL, so the Claude version does not use it.) |
| Weather | Open-Meteo (free, no key) | Allow `api.open-meteo.com`, `geocoding-api.open-meteo.com` and `archive-api.open-meteo.com` (Network access: Custom). |


## L. The run record (scheduled and watch runs)

So that a quiet day and a failed run never look the same, each run lists what
it must do and accounts for every step. `<mode>` is `daily`, `watch` or
`scanner`.

1. **Start**, right after reading the state:

   ```bash
   python3 "$P/scripts/wayfare.py" check-plan --mode <mode> \
     --profile wayfare-work/db/home/private/profile.json \
     --index wayfare-work/db/home/index/trips.json --out wayfare-work/run.json
   ```

   It prints the steps to do and the trip pages to read (`tripsToRead`).
2. **After each step:**

   ```bash
   python3 "$P/scripts/wayfare.py" step --run wayfare-work/run.json \
     --step <name> --status done|skipped|failed [--detail "<why or counts>"]
   ```

   `skipped` and `failed` need a detail. Details are counts and error text
   only, never email content, names or booking codes.
3. **Finish**, as the last thing before the final message. `<n>` is how many
   changes you recorded in section I:

   ```bash
   python3 "$P/scripts/wayfare.py" finish-run --run wayfare-work/run.json \
     --changes <n> --out wayfare-work/health.json
   ```

   `set` the file on Home as the `healthDoc` it names (`private`/`health-daily`
   or `private`/`health-scanner`; pass `if_version` if it exists). In watch mode
   it names none, so skip this write. Home shows the result as its "last check"
   line. A step still pending counts as a problem.

## K. Plans (trips not booked yet)

Plans live on Wayfare Home: `private`/`plans` (`{plans: [...]}`, the plan
objects), `private`/`planprices` (`{results: {<planId>: record}}`, the
last search and price history) and `index`/`plans` (the cards on Home).
Each plan has its own plan page; its url is in `index/plans`.

1. **Read.** With section B, on Home (`out_dir: wayfare-work/db/home`):
   `get` `private`/`plans`, `private`/`planprices`, `index`/`plans`. Write the
   `plans` array as `{"plans": [...]}` to `wayfare-work/plans.json` (an empty
   list if there is none). For each plan in `index/plans` with a `url`, `get`
   `plan`/`data` and `private`/`data` on that page and add the versions to
   `wayfare-work/versions.json` under `"plans": {"<id>": {"plan/data": 2}}`.
   Add Home's `index/plans`, `private/plans` and `private/planprices`
   versions under `"home"`.
2. **Booked parts** (when `wayfare-work/bookings.json` is up to date):

   ```bash
   python3 "$P/scripts/planner.py" reconcile --plans wayfare-work/plans.json --bookings wayfare-work/bookings.json
   ```

   It marks a leg or the stay as booked when a matching booking exists, so
   the search stops for that part; a plan with every part booked becomes
   `booked`.
3. **Search** (needs a SearchApi or HasData key, section J):

   ```bash
   python3 "$P/scripts/planner.py" search --plans wayfare-work/plans.json \
     --previous wayfare-work/db/home/private/planprices.json \
     --out wayfare-work/planprices.json --max-searches 12
   ```

   Add `--plan <id> --every-hours 0` to check one plan now. Without these,
   a plan is checked when due (every 3 days while the trip is more than 60
   days away, otherwise every day). It asks SearchApi first and changes to
   HasData when SearchApi cannot answer; prices from HasData are checked
   every 3 days, to stay inside its free plan. `source` in the report says
   who answered, and `fallback` why the first one did not: put both in the
   step's detail (the step is still `done`). When `error` is set, nobody
   answered: the step is `failed`. The `--out` file then still holds the old
   prices, plus the reason for the plan page, so use it as it is. Only if
   the file was not written, copy
   `wayfare-work/db/home/private/planprices.json` to
   `wayfare-work/planprices.json`.
4. **Build:**

   ```bash
   python3 "$P/scripts/planner.py" build --plans wayfare-work/plans.json \
     --prices wayfare-work/planprices.json \
     --index wayfare-work/db/home/index/plans.json \
     --agent wayfare-work/db/home/private/agent.json \
     --urls wayfare-work/plan-urls.json --versions wayfare-work/versions.json \
     --out-dir wayfare-work/plans-out
   ```

5. **New plan pages** (`newPlans` in the output; only when the user is in
   the chat, never in a scheduled run): `Artifact` publish `file_path` = the
   entry's `page`, `icon: "map"`, `description: "<title>: flights and stays
   Wayfare is watching."`, `capabilities` = the JSON in
   `wayfare-work/plans-out/capabilities-plan.json`, exactly. Save the urls in
   `wayfare-work/plan-urls.json` as `{"<id>": "<url>"}` and run step 4 again.
6. **Write.** For each entry in `plans` that has a `url`: `ArtifactData`
   `batch` on that url with the entry's `batch` file. Then `batch` on Wayfare
   Home with `wayfare-work/plans-out/home-plans/batch.json`. On a version
   conflict, read again (step 1), rebuild and write once more.

### The price scanner routine

Chat scheduled tasks reach only the domains in Settings › Capabilities and
cannot hold API keys. So plan searches run in a separate **cloud routine**
("Wayfare price scanner", Claude Code, with the `Diari/wayfare` repository
and a cloud environment that has the SearchApi or HasData network secret). Its id is in
Home `private`/`agent` as `scannerRoutineId`. In that routine, `$P` is `plugins/wayfare-claude` in
the cloned repository. It does K steps 1, 3, 4 and 6 and section I for
price-drop alerts, and keeps a run record (section L, `--mode scanner`, step
names: `state`, `planSearch`, `planPages`, `changes`). A plan that is not due
yet makes `planSearch` `skipped`; a search error makes it `failed`. `planPages`
is K steps 4 and 6, writing to the existing pages: `done` when they are written. Its last
message follows the same rule as the check skill's final step. When its run text holds `WAYFARE_REQUEST` with `kind`
`plan`, it checks and validates the request as the agent skill (steps 1 and
2) says, searches that plan with `--plan <slug> --every-hours 0`, and
reports on the request document.

### The "Check prices now" button

A page (and Claude) can start only tasks made with `create_trigger`. A
routine made on the routines page or with the API refuses `fire_trigger`,
so the button can never start the price scanner routine. It has its own
on-demand task, "Wayfare price check (button)", made with `create_trigger`
from a session in the cloud environment that holds the price key: no
schedule, `create_new_session_on_fire: true`. Its id is in Home
`private`/`agent` as `scannerTriggerId`; `planner.py build` copies it to
each plan page. The daily check only looks at whether `scannerTriggerId` is
set, to know that the searches run elsewhere.

`fire_trigger` text arrives as a second message, after the task's prompt.
The prompt must tell the run to wait for it: answer the first message with
one short line, with no notification, and start when WAYFARE_REQUEST comes.

## Static fallback (no artifact tools)

```bash
python3 "$P/scripts/wayfare.py" render-static --owner \
  --bookings wayfare-work/bookings.json --profile wayfare-work/profile.json \
  --out-dir wayfare-work/pages
```

Keep `wayfare-work/bookings.json` and `wayfare-work/profile.json` as the
stored state. The files hold full codes and prices: do not share them.
Buttons that need Claude's runtime are hidden in these files.
