# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Public, customer-facing **cake order-intake** web app (FastAPI + SQLAlchemy +
Jinja + Pico.css, Python >= 3.14 with the shipped version set in the `Dockerfile`,
packaged with `uv`). Sibling of the internal
**cake-pricing** app; deployed to a k3s HomeLab via the **ArgoCD** repo and
exposed through a Cloudflare Tunnel. For the full picture read
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md); user-facing overview is
[`README.md`](README.md). The original spec lives in a **private** `PLANNING.md`
(the `§` refs in comments) — not in this repo.

## Commands

```bash
uv sync                                   # install from uv.lock
uv run uvicorn app.main:app --reload      # dev server on :8000
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest                             # full suite
uv run pytest tests/test_seo.py -q        # a single test file
uv lock                                   # after editing pyproject deps (commit the lock)
```

**DB-backed tests skip without `DATABASE_URL`.** To run them (use the same Postgres
major version as `.github/workflows/ci.yml`):

```bash
podman run -d --name cakeorderpg -e POSTGRES_PASSWORD=devpass -e POSTGRES_USER=cake \
  -e POSTGRES_DB=cake-order -p 55433:5432 postgres:19
export DATABASE_URL="postgresql+psycopg://cake:devpass@localhost:55433/cake-order"
uv run alembic upgrade head
```

If `uv run` is flaky under pyenv, call venv binaries directly
(`.venv/bin/python -m pytest`, `.venv/bin/mypy`). Under heavy machine load, test
imports can be slow — be patient rather than assuming a hang.

## Architecture in one screen

- All public routes live in [`app/routers/orders.py`](app/routers/orders.py):
  content pages, gallery, `POST /ajanlatkeres` (submit), `GET /verify/{token}`,
  `robots.txt`/`sitemap.xml`, and the LLM summary (`/llms.txt`,
  template of the same name: update it when the business facts or public pages change).
- Business logic is in `app/services/` (`orders`, `security`, `ratelimit`,
  `turnstile`, `mailer`, `backend`), config in [`app/config.py`](app/config.py), strings in
  [`app/i18n.py`](app/i18n.py), Jinja wiring + globals in
  [`app/templating.py`](app/templating.py), SEO/JSON-LD in
  [`app/seo.py`](app/seo.py).
- **Two DB tables** ([`app/models.py`](app/models.py)): `orders` (a short-lived
  buffer, `pending→confirmed→forwarded`) and `rate_events` (salted-hash abuse
  ledger). The retention job [`app/jobs/purge.py`](app/jobs/purge.py) deletes
  old rows.
- Flow: form → honeypot + form token → validate → Turnstile → e-mail domain check →
  rate-limit → pending row + verification e-mail →
  customer clicks link → forward to cake-pricing (best-effort) + chef e-mail
  (primary) + customer confirmation.

## Conventions & invariants (don't break these)

- **Strict CSP, no inline JS.** Put scripts in `app/static/js/*.js` and wire with
  `addEventListener`; never inline `<script>`/`on*`: the browser blocks it silently.
  `tests/test_security.py` only looks for `<script>` and `onclick=` on the home page,
  so check other templates yourself. New inline JSON-LD or scripts must be
  hash/nonce-allow-listed in `_build_csp()` (see `app/seo.py` for the pattern).
- **Every user-facing string goes through `t()`** with all three locales
  (`hu`/`en`/`de`) added. Hungarian voice is informal (*tegeződés*); customers
  send an *ajánlatkérés*, never a *rendelés*. Only the `seo.*` titles and
  descriptions may use *rendelés*, because people search for it.
- **Never claim a cake is "gluten-free" / *gluténmentes***: cross-contamination
  can't be ruled out and the term is regulated (EU 828/2014). Say *búzaliszt nélkül*
  and keep the coeliac/severe-allergy warning (`fit.diet.body`, `form.diet_hint`,
  `llms.txt`). `tests/test_seo.py` checks the Hungarian warning, and the word
  *gluténmentes* on `/` and `/ajanlatkeres` only; check the English and German text
  yourself.
- **This app owns the form's choice lists** (`CAKE_TYPES`, `FLAVORS`, `SPONGES` in
  `i18n.py`): a tuple of **slugs** + `form.<field>.<slug>` labels in all three
  catalogs. Slugs are what `ORDERS` stores, and `validate()` **drops anything
  outside the list** rather than persisting it (tamper guard). The intake forward
  (`services/backend.py`) sends the **Hungarian display name**, because cake-pricing
  keeps these as free text so the chef can edit/group them. Adding one = i18n
  (constant + labels ×3 + `email.field.*`), model column + migration, `OrderInput`
  + `validate()`, router Form param + context, the form `<select>`, and all three
  e-mail templates. Mirror `sponge` for the full list.
- **Commit before any externally observable success** (the "submitted" and "verified"
  pages, the customer confirmation e-mail).
  Rate events are committed before mailing; the chef e-mail is the primary
  delivery and gates the `confirmed` status.
- **Secrets/PII**: only the SHA-256 of the verification token is stored, and
  `rate_events` holds only salted hashes, never raw IPs/e-mails. `orders` does keep the
  customer's contact details, but only until the purge job deletes the row. Don't
  store or log raw IPs/e-mails anywhere else.
- **`MIN_LEAD_DAYS` and all limits are env-driven** — read `settings.*`, don't
  hardcode. Templates already interpolate `{days}` from `settings.min_lead_days`.
- **CI parity** with cake-pricing (Postgres service + `alembic upgrade head`);
  keep `.github/workflows/ci.yml` equivalent, and `auto-release.yml` too.
- **Releases are automatic** (`.github/workflows/auto-release.yml`). When a merged
  PR changes anything that goes into the image (`app/`, `migrations/`,
  `alembic.ini`, `Dockerfile`, `.dockerignore`, `pyproject.toml`, `uv.lock`), the
  workflow waits for CI on the merge, bumps the **patch** version in
  `pyproject.toml` + `app/__init__.py` + `uv.lock` (commit
  `chore(release): X.Y.Z (#PR)`), tags `vX.Y.Z`, publishes a GitHub release whose
  notes are the commit subjects since the previous tag, and dispatches
  `build-and-push.yml` for the tag. Renovate then bumps `image.tag` in
  homelab-charts and ArgoCD. Tests/docs/CI-only merges and direct pushes to `main`
  don't release. **Minor/major**: set the version by hand in the PR (all three
  files, then `uv lock`); the workflow releases that version instead of bumping.
  Don't push release tags by hand: a manual tag skips the version bump.
- **Docker: builder and runtime use the same Python image.** The venv's interpreter
  is a link into the builder's Python, so both stages are `FROM python:X.Y-slim-*`
  and uv is copied in (`COPY --from=ghcr.io/astral-sh/uv:…`); Renovate then bumps
  both `FROM` lines in one PR. A `uv:…-python3.N` builder against a different
  runtime Python produces an image that can't start.
- **Python 3.14**: `except A, B:` without parens is valid (PEP 758) — ruff
  formatting that removes the parens is correct.

## Gallery photos

`.gitignore`d and never committed. Locally drop JP/PNG/WebP into
`app/static/img/gallery/{cakes,desserts,hero}/`; in prod they're an NFS mount and
an init container generates the `thumbs/` variants. `_gallery()` returns `Photo`
objects (thumb + full + placeholder); placeholders are non-clickable.
