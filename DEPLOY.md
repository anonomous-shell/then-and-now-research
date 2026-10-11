# Deploying to Railway

When you're done, editors open one web address, sign in with their own name and
password, and use the tool, with nothing to install. Railway keeps it running 24/7.

The Railway project has two services:

```
editors ──https──► app      (this repo: Dockerfile, data on a /data volume)
                     │  private network, not public
                     ▼
                   searxng  (deploy/searxng: SearXNG + this tool's settings)
```

Budget roughly **$15–20/month** on Railway's Hobby plan ($5/month plus usage).
Check the real figure on Railway's usage page after the first week.

---

## 1. Put the code on GitHub

Create an empty **private** repository on github.com (no README), then in the
`actor-image-scraper` folder:

```bash
git init
```

```bash
git add .
```

```bash
git commit -m "Then & Now Research"
```

```bash
git branch -M main
```

```bash
git remote add origin https://github.com/YOUR-NAME/YOUR-REPO.git
```

```bash
git push -u origin main
```

`.gitignore` keeps scripts (`*.pdf`), your `.env` keys, the database and
uploads out of GitHub.

## 2. Create the app service

1. Sign in at railway.com (the free trial is enough to start).
2. **New Project → Deploy from GitHub repo →** pick your repo.
   Railway finds `railway.json` and the `Dockerfile` and starts building.
3. Open the new service → **Settings → Service name:** `app`.

## 3. Create the SearXNG service

1. In the same project: **+ New → GitHub Repo →** the same repo.
2. Open it → **Settings**:
   - **Service name:** `searxng`. The name must be exactly this; the app finds it by name.
   - **Root Directory:** `/deploy/searxng`
   - Don't generate a public domain for it. Only the app needs to reach it.
3. **Variables → New variable:**
   - `SEARXNG_SECRET` = a long random value (generate one with the command in step 4).

## 4. Configure the app service

Generate two random secrets (run this twice):

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Open **app → Variables** and add:

| Variable | Value |
|---|---|
| `SECRET_KEY` | the first random value |
| `SEARXNG_URL` | `http://searxng.railway.internal:8080/search` |
| `ADMIN_USERNAME` | your name, e.g. `Aaryansh` |
| `ADMIN_PASSWORD` | a strong password for you (8+ characters) |
| `ANTHROPIC_API_KEY` | *(optional)* turns on AI script analysis |

The app refuses to start on Railway without a proper `SECRET_KEY`, because that
key protects everyone's sign-in.

## 5. Give the app a disk

1. **app → Settings → Volumes → Add volume** (or right-click the service → *Attach volume*).
2. **Mount path:** `/data`

Projects, the search cache, editor accounts and feedback all live here and
survive every redeploy. Without the volume they would be wiped on each deploy.

## 6. Give the app a web address

**app → Settings → Networking → Generate Domain.** You get something like
`https://app-production-1234.up.railway.app`. To use your own name
(`research.yourchannel.com`), add a *Custom Domain* there and follow Railway's
DNS instructions.

## 7. First sign-in

1. Open the address and sign in with `ADMIN_USERNAME` / `ADMIN_PASSWORD`.
2. **Settings → Change your password.** Then delete the `ADMIN_PASSWORD`
   variable in Railway. Your account already exists, so it isn't needed any more.
3. **Team → Add an editor** for each person. Send them the address, their name
   and their password. They can change it themselves under Settings.

## 8. Check the searches work from Railway

Run one real script, then open **Query log** in that project. Look for
`blocked`, `CAPTCHA` or `access denied` errors per source.

- **A few, or only DuckDuckGo / Qwant:** fine. Untick those sources.
- **Google Images blocked often:** Railway's servers are being refused. The fix
  is to add a paid Google source as one more module (about $1 per 1,000
  searches, repeated searches come from the cache); ask for it to be added.

## 9. Backups

**app → the volume → Backups:** turn on scheduled backups, if your plan offers
them. The volume holds everything the team has researched.

---

## Updating

Push to GitHub and Railway rebuilds and redeploys by itself:

```bash
git add .
```

```bash
git commit -m "Describe the change"
```

```bash
git push
```

Each deploy briefly restarts the app (a few seconds). A research job running
at that moment stops and shows **Retry**. Finished searches are reused from the
cache, so the retry continues where it stopped.

## Database changes on start-up

The app upgrades its database by itself when it starts. Every change only
**adds** a column with a default; nothing is deleted, rewritten or reset, and
it is safe to run on every start.

The two research types added:

| Column | Default | Effect on existing data |
|---|---|---|
| `projects.research_mode` | `detailed` | Every existing project stays a Detailed Research project |
| `editors.research_access` | `detailed` | Every existing editor keeps Detailed Research only; admins can always use both |

After deploying, give editors access to Then & Now Research on the **Team** page.

The search queue added `jobs.scope_json`, `jobs.queued_at`,
`jobs.cancel_requested` and `jobs.cancelled_by` (all empty / 0 for old jobs).
The queue lives in the database and is run by the app process, so keep the
app at **one Gunicorn worker** (as the `Dockerfile` already does); `MAX_ACTIVE_JOBS` (default 1) sets how many searches run at once.

**Before deploying a database change**, take a backup: *app → the volume →
Backups → Back up now* (or make sure a scheduled backup is recent).

**Rolling back:** redeploy the previous commit (*app → Deployments → the
earlier deployment → Redeploy*). The older code ignores the added columns, so
Detailed Research projects and accounts keep working. Then & Now projects
created in the meantime stay in the database; the older code would show them
as ordinary script projects, so don't let editors use them until you deploy
the new version again. Restoring the volume backup undoes everything instead.

## If something is wrong

- **App won't start:** open *app → Deployments → the latest one → Logs*. The
  most common cause is a missing or short `SECRET_KEY`.
- **Every search fails with "SearXNG is not reachable":** check that the
  SearXNG service is named exactly `searxng`, that it is running, and that
  `SEARXNG_URL` is exactly as in step 4.
- **Everyone was signed out after a deploy:** `SECRET_KEY` was changed. Leave
  it fixed once set.
- **Locked yourself out:** set `ADMIN_USERNAME` to a *new* name and
  `ADMIN_PASSWORD`, then redeploy. A new admin account is created, and you
  can reset the old one on the Team page.
