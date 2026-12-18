# Attendee (local, development mode)

Attendee runs from its own clone next to this repo (`..\attendee`).

- Pinned commit: `2b59e3e36a197356613a9e0b9ad78d6e3452960d` (2026-12-17)
- Cloned with `-c core.autocrlf=input` so shell scripts keep Unix line endings.
- Host: Windows 11 Home, x86-64, Docker Desktop 28.2.2 (WSL2 backend).

## First-time setup (done in Phase 0)

```powershell
git clone -c core.autocrlf=input https://github.com/attendee-labs/attendee.git ..\attendee
cd ..\attendee
git checkout 2b59e3e36a197356613a9e0b9ad78d6e3452960d
docker compose -f dev.docker-compose.yaml build
```

Create `.env` **without a byte-order mark**. The README's `Out-File -Encoding utf8` adds one in Windows PowerShell 5.1, which corrupts the first line:

```powershell
$lines = docker compose -f dev.docker-compose.yaml run --rm attendee-app-local python init_env.py
# keep only KEY=VALUE lines, fill in the placeholders below, then:
[IO.File]::WriteAllText("$PWD\.env", (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
```

`.env` values used locally (secrets not shown; `.env` is git-ignored):

| Key | Value | Why |
|---|---|---|
| `CREDENTIALS_ENCRYPTION_KEY` | generated | from `init_env.py` |
| `DJANGO_SECRET_KEY` | generated, **no `$` characters** | Compose treats `$x` in `.env` as a variable and warns; regenerate if it contains `$` |
| `AWS_RECORDING_STORAGE_BUCKET_NAME` | `attendee-local-dummy` | placeholder; bots run with `recording_settings.format = "none"` |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | `dummy` | placeholder; switch to MinIO (`AWS_ENDPOINT_URL`) if a bot fails on storage |
| `AWS_DEFAULT_REGION` | `us-east-1` | default |
| `REQUIRE_HTTPS_WEBHOOKS` | `false` | lets webhooks go to `http://host.docker.internal:<port>` without a tunnel |

Django loads `.env` itself (`load_dotenv()` in `attendee/settings/base.py`).

```powershell
docker compose -f dev.docker-compose.yaml up -d
docker compose -f dev.docker-compose.yaml exec -T attendee-app-local python manage.py migrate
```

## Account and API key (manual)

1. Open http://localhost:8000 and sign up.
2. Get the confirmation link from the logs:
   ```powershell
   docker compose -f dev.docker-compose.yaml logs attendee-app-local | Select-String confirm-email
   ```
3. Open the link, log in, and create an API key in the project settings.
4. Store it as `ATTENDEE_API_KEY` in `inky/.env` (not committed).

## Daily use

```powershell
cd ..\attendee
docker compose -f dev.docker-compose.yaml up -d      # start
docker compose -f dev.docker-compose.yaml ps         # status
docker compose -f dev.docker-compose.yaml logs -f attendee-worker-local   # bot logs
docker compose -f dev.docker-compose.yaml stop       # stop (keeps data)
```

Ports: Attendee web/API on **8000**. Run the ADK api_server on **8001** (only clashes with Attendee's optional `webpage-streamer` profile, which we don't use) or another free port.

## Phase 0 check

```powershell
Invoke-RestMethod http://localhost:8000/api/v1/bots -Headers @{ Authorization = "Token $env:ATTENDEE_API_KEY" }
```

Done when that returns without a 401.
