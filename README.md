# Video Translator [![CI](https://github.com/pyprism/Video-Translator/actions/workflows/ci.yml/badge.svg)](https://github.com/pyprism/Video-Translator/actions/workflows/ci.yml) [![codecov](https://codecov.io/gh/pyprism/Video-Translator/graph/badge.svg?token=Ms6E5RXS6n)](https://codecov.io/gh/pyprism/Video-Translator)

A self-hosted media library that translates what is inside your videos and pictures:

- **Videos**: speech is transcribed, translated and dubbed back onto the video.
- **Pictures**: text is read with OCR, translated with the LLM and redrawn in place.

A password-protected admin panel manages uploads; chosen files can be shared with anyone through a public link. No GPU, no third-party APIs: the LLM is your own [Ollama](https://ollama.com) server.

## How it works

```
video   ─► ffmpeg: extract audio ─► split on silence (≤ 20 s chunks)
        ─► Gemma (Ollama): transcript ─► translation
        ─► MMS-TTS: speech (CPU) ─► ffmpeg: fit to timeline, replace audio track

picture ─► EasyOCR: find text ─► Gemma (Ollama): translation
        ─► OpenCV: erase original text ─► Pillow: draw translation
```

## Run locally

Needs Python 3.11–3.15 and `ffmpeg`. On Python 3.15, `pyclipper` and `scikit-image` have no stable wheel yet and are compiled during install, which needs a C++ compiler (`xcode-select --install` on macOS, `apt install g++ python3-dev` on Linux) and takes longer.

`run.sh` keeps an existing `.venv`. To move it to a newer Python: `rm -rf .venv && ./run.sh`.

```bash
cp .env_example .env      # set ADMIN_PASSWORD
./run.sh
```

Open http://127.0.0.1:8000 and log in. Data is stored in `data/`.

The Ollama server needs an audio-capable Gemma model: `ollama pull gemma4:e4b`.

## Deploy with Docker (optional)

```bash
cp .env_example .env      # set ADMIN_PASSWORD, SECRET_KEY, OLLAMA_URL
docker compose up -d --build
```

Open http://127.0.0.1:8000 and log in. Database, uploads and downloaded models are kept in the `app-data` volume.

### Tailscale (Docker)

If Ollama is on your tailnet, add to `.env` and run `docker compose up -d --build`:

```bash
TS_AUTHKEY=tskey-auth-...
COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml
```

## Deploy to a VPS

Ansible playbook in [`deployment/`](deployment/README.md). The server clones the code from GitHub, so push your changes first:

```bash
cd deployment
ansible-playbook -i inventories/production deploy.yaml -K
```

## Admin panel

- Dashboard with available, used and library storage.
- Upload several pictures or videos at once, optionally translating them immediately.
- Browse, search, filter, view, download and delete; 24 per page.
- Cancel a queued or running translation.
- Edit titles from the library or item page. The title is also used on share pages and for downloads.
- Translate one file into any number of languages.
- Create or revoke a public link for an original or a translation. Anyone with the link can view and download that one file without an account.

## Languages

Translation target is **Bengali** or **English**. Speech in videos is auto-detected by the model; text in pictures is read as English or Bengali (`OCR_LANGS`).

## Fixing wrong terms

Small models confuse some words (the spice *clove* became *garlic*). Add `english = bengali` lines to [`app/glossary.txt`](app/glossary.txt), or point `GLOSSARY_FILE` at your own list. Matching terms are given to the model with each request. Re-run the translation afterwards. With Docker, rebuild after editing the bundled file.

## Configuration

Everything is set in `.env`; see [`.env_example`](.env_example) for all variables. Real environment variables override `.env`. Restart after changes (`docker compose up -d` recreates the container).

## Database and migrations

SQLite through SQLAlchemy, with schema changes managed by Alembic. The app upgrades the database itself at every start, including databases created before Alembic was added; nothing to run by hand. Back up before upgrading to a newer version: there is no automatic downgrade.

After changing a model in `app/db.py`:

```bash
.venv/bin/alembic upgrade head                          # the database must be current first
.venv/bin/alembic revision --autogenerate -m "add ..."  # writes app/migrations/versions/
.venv/bin/alembic upgrade head
```

These commands use `DATA_DIR` from `.env`. Read the generated file before committing it: autogenerate sees a renamed column as a drop and an add.

## Backup and restore

Everything worth keeping is the database and the `media/` folder. Models and fonts download again. Stop the app first, so the database is not copied halfway through a write.

Local run (stop `./run.sh` first):

```bash
tar -czf video-translator-backup.tar.gz -C data --exclude=./models --exclude=./upload-tmp .
# restore into an empty data/ folder
mkdir -p data && tar -xzf video-translator-backup.tar.gz -C data
```

Docker (on a deployed server add `-p video-translator`):

```bash
docker compose stop app
docker compose run --rm --no-deps -T app tar -czf - -C /app/data --exclude=./models --exclude=./upload-tmp . > video-translator-backup.tar.gz
docker compose start app

# restore (overwrites the database)
docker compose stop app
docker compose run --rm --no-deps -T app sh -c 'rm -f /app/data/app.db*; tar -xzf - -C /app/data' < video-translator-backup.tar.gz
docker compose start app
```

## Security

- The app refuses to start without `ADMIN_PASSWORD`. Use a long one.
- It listens on localhost by default. To expose it, put it behind an HTTPS reverse proxy and set `COOKIE_SECURE=true` and `PUBLIC_BASE_URL`.
- Five wrong passwords block that client address for five minutes. Behind a proxy, set `FORWARDED_ALLOW_IPS` to the proxy's address, otherwise all visitors share one address.
- Share links are unguessable but not password-protected. Originals are shared byte for byte, including metadata such as photo GPS location.
- Logging out clears the browser cookie. To end all sessions, change the password or `SECRET_KEY`.

## Limits

- **Slow on CPU.** A 1-minute video takes roughly 10–15 minutes. Jobs run one at a time.
- **One voice**, no lip-sync. Background music and effects are removed along with the original speech.
- **Accuracy follows the model.** Check translations before sharing.
- **Restarts fail running jobs.** Library files and finished translations survive; partial files are removed.
- **Long speech** is sped up to 1.6× at most; after that the last video frame is held until it ends.
- **Originals are not converted.** `.mkv`, `.avi` or HEVC files may not play in the browser; download them instead.
- **Files are kept until you delete them.** Watch the storage card.
- The first use of each language downloads its voice, OCR model and font.
- **Licence.** MMS-TTS weights are CC-BY-NC 4.0: non-commercial use only.


## Pre-commit hooks

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pre-commit install             # once per clone, and again after recreating .venv (commits fail with "pre-commit not found" until then)
.venv/bin/pre-commit run --all-files     # check everything now
```

Each commit is checked for whitespace, YAML/TOML syntax, large files, private keys, Python errors (ruff) and for `.env`, `secret.yaml` or `data/`. Tests are not run by the hook. `pre-commit autoupdate` updates hook versions.
