# Curriculum Designer Agent

Microservice in the AIEIC Lab Multi-Agent System. Generates lab materials (spec, quiz, rubric) from instructor-provided learning objectives and optional PDF uploads. Supports instructor approval and feedback-driven regeneration.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # LLM_BACKEND=mock by default; add Azure credentials to use a real model
# .env.example selects MongoDB (STORAGE_BACKEND=mongo). For a quick local try without a database, set STORAGE_BACKEND=memory in .env.
python -m uvicorn main:app --host 127.0.0.1 --port 8003 --reload
```

Set `LLM_BACKEND=mock` in `.env` to run without Azure credentials. In mock mode generation returns fixed stub content (a placeholder spec and the same three quiz questions) and cannot rewrite questions. A `request-changes` still bumps the version, and the mock puts your feedback inside each question (`(Mock revision for the feedback: ...)`) so you can see it arrived.

`requirements.txt` installs `aieic-shared` straight from a public GitHub repository, so `pip` needs `git` (the Dockerfile installs it for this reason). Nothing in this service imports that package and the service runs without it; to skip it locally, remove that line.

## Endpoints

Step by step (the instructor approves each step before the next is generated): `POST /curriculum/generate-spec`, then `POST /curriculum/{lab_id}/steps/{spec|quiz|rubric}/generate` (optional `feedback`) and `.../approve`. Add `"self_review": true` to the quiz `generate` call to have the agent review the quiz and rewrite it once if it finds problems (off by default: two extra model calls). The rubric grades the lab, so it is written from the spec alone and can be generated before the spec is approved; it is approved after the spec. The quiz needs an approved spec. Changing the spec sends the rubric and quiz back to pending; the rubric and quiz do not reset each other. `POST /curriculum/generate` still runs the whole pipeline at once.

### Agent configuration files

Everything this service tells the model is in two text files, `agent_files/curriculum.txt` and `agent_files/critique.txt`. An instructor can read and edit them per course: `GET`, `PUT {content}` and `DELETE` (reset) on `/agent-configs/{curriculum|critique}?course_id=`. Saving is refused if a section or a required `${...}` word was removed. Each file starts with `=== model settings ===`: `temperature: auto` (0.3 where the model accepts it, asked again without it if refused), `default` (send none) or a number from 0 to 2. Edited copies are stored in the shared `agent_configs` collection (course scope, key `config_file`).

### Critique agent

Each newly generated spec, quiz and rubric is read by a second agent (`agents/critique.py`) with the lab material, before the instructor sees it. It passes the work or sends it back once with concrete problems; there is never a second round. The response carries `critique: {step, outcome: passed|revised|unavailable, issues}` (not stored with the lab). If the review or rewrite fails, the first draft is returned. It does not run on changes the instructor asked for, or when `self_review` is set. It costs one extra model call per step, two when it sends work back: turn it off with `CRITIQUE_ENABLED=false` or `"critique": false` on a request.

| Method | Path | Description |
|---|---|---|
| GET  | `/health` | Health check (open: no sign-in) |
| GET  | `/me` | The signed-in instructor and the courses they own |
| POST | `/courses` | Create a course owned by the caller, `{"name": "CSC 580"}` |
| GET  | `/courses/{course_id}/labs` | The labs in one of the caller's courses |
| GET  | `/curriculum/{lab_id}/key` | The lab key to give students |
| POST | `/student/lab` | Open an approved lab with its key, `{"key": "..."}`. No sign-in |
| GET  | `/curriculum/models` | Models a teacher can pick when using their own API key |
| POST | `/curriculum/generate` | Generate lab from objectives; preserves any uploaded RAG context |
| POST | `/curriculum/generate-with-material` | Same as generate, as multipart form with optional PDF `files` (no `material_weight`) |
| GET  | `/curriculum/{lab_id}` | Fetch current `LabMaterial` |
| POST | `/curriculum/{lab_id}/upload-material` | Upload one or more PDFs → extract text as generation context |
| POST | `/curriculum/{lab_id}/upload-instructions` | Store instructor instructions as generation context |
| POST | `/curriculum/{lab_id}/approve` | Mark lab approved |
| POST | `/curriculum/{lab_id}/request-changes` | Inject feedback → regenerate quiz + rubric |
| POST | `/curriculum/{lab_id}/check-typos` | LLM proofread across spec, quiz, rubric |
| GET  | `/curriculum/{lab_id}/export/lab.pdf` | Download lab spec and metadata as PDF |
| GET  | `/curriculum/{lab_id}/export/quiz.pdf` | Download quiz as PDF |
| GET  | `/curriculum/{lab_id}/export/rubric.pdf` | Download rubric as PDF |

Every `/curriculum/{lab_id}/...` endpoint takes the lab's `course_id` as a query
parameter (`?course_id=...`); `generate`, `generate-spec` and
`generate-with-material` take it in the body or form instead. It defaults to
`csc580`, which is what older clients sent.

## Sign-in and course ownership

The instructor dashboard signs in with Microsoft and sends the ID token on every
request:

```
Authorization: Bearer <Microsoft ID token>
```

`auth.py` verifies it against Microsoft's published signing keys — signature,
audience (`AUTH_MS_CLIENT_ID`), issuer and tenant (`AUTH_MS_TENANT_ID`, Cal Poly
by default), expiry, and the `@calpoly.edu` domain. It is the same file the
assessment agent uses, so both services accept the same tokens.

| Setting | Default | Meaning |
|---|---|---|
| `AUTH_MS_CLIENT_ID` | empty — sign-in **off** | The dashboard's Microsoft app (client) ID (its `VITE_MS_CLIENT_ID`) |
| `AUTH_MS_TENANT_ID` | Cal Poly's tenant | The Microsoft directory sign-ins must come from |
| `AUTH_ALLOWED_EMAIL_DOMAIN` | `calpoly.edu` | The only email domain allowed in |

With `AUTH_MS_CLIENT_ID` set, every endpoint except `/` and `/health` answers
`401` without a valid token, and a course the caller does not own is `403`.
Leave it empty for local development and the tests: nothing then needs a
sign-in, and no ownership is checked.

Who is who:

- Anyone who signs in here is an **instructor** — the student UI has its own
  sign-in. First sign-in creates their row in the shared `users` collection,
  keyed by the token's `oid`; a new instructor starts with no courses.
- Instructors create their own courses, **one owner per course**. A lab belongs
  to a course, so only that course's owner can read or change it.
- `uploaded_by`, `approved_by` and `requested_by` are recorded as the signed-in
  user's email. What the browser sends in those fields is ignored while sign-in
  is on.

### Roles

By default any `@calpoly.edu` account that signs in to the dashboard becomes an
instructor, students included. Set `ENFORCE_ROLES=true` to change that:

| Setting | Meaning |
|---|---|
| `ENFORCE_ROLES` | `true` turns role checks on (default `false`) |
| `ADMIN_EMAILS` | Comma-separated emails that become `admin` at their first sign-in (and are made `admin` again if they were changed) |
| `INSTRUCTOR_EMAILS` | Comma-separated emails that become `instructor` at their first sign-in |

With roles on, a new user is a `student` unless listed. A student can sign in and `GET /me` (which now
returns their `role`), but every other dashboard endpoint answers `403 NOT_AN_INSTRUCTOR`. An admin gives
access with `PUT /admin/users/role` (`{"email": "...", "role": "instructor"}`); the person can be added
before they have signed in, and the row is matched to their account at their first sign-in. An admin cannot
change their own role. Course ownership is still checked on top of the role.

**Before turning it on**, make sure every instructor who already uses the tool has `instructor` (or
`admin`) in `users.role`, or is in `INSTRUCTOR_EMAILS`. Rows created while roles were off say `instructor`
for everyone, students included, so review them first. Changing a role in the shared database needs
`aied-db` with `update_user_role` (databases#8); until the pin is bumped, the endpoint answers `503`.
The Assessment Agent reads the same `users.role` with the same `ENFORCE_ROLES` setting.

## Lab keys

New ids are readable and each starts with the one it belongs to: `pkalathas_4821` (instructor), `pkalathas_4821_csc2050_0937` (course), `..._lab_5502`, `..._quiz_7316`. The numbers are random. A lab key is those four ids separated by spaces. Older courses keep their ids and their keys work the same way.

`POST /student/lab` needs only the key, so it returns the spec and quiz questions of a fully approved lab and nothing else: no expected answers, rubric or uploaded material. Random numbers make a key hard to guess, but it still shows the instructor and course names. Encrypting keys is left for a later version.

## Teacher API keys

Any endpoint that calls the model (`generate`, `generate-with-material`, `request-changes`, `check-typos`) accepts the teacher's own key:

| Header | Meaning |
|---|---|
| `X-LLM-API-Key` | The teacher's key for the vendor of the chosen model |
| `X-LLM-Model` | A model id from `GET /curriculum/models` (required whenever a key is sent) |

The key is used for that request only. It is never stored or logged, and it is scrubbed from error messages. Without the headers the server's own backend (`LLM_BACKEND`, Azure by default) is used. A key the vendor rejects returns `401` (`LLM_KEY_REJECTED`); any other model failure returns `502` (`LLM_ERROR`). The model list matches the assessment agent's.

Keys travel in headers, so serve this over HTTPS and restrict the CORS wildcard (`allow_origins=["*"]` in `main.py`) to the UI's origin before exposing it.

## Architecture

```
main.py                  App entry point; lifespan inits store + llm_client + graph
config.py                pydantic-settings (reads from .env)
models/curriculum.py     LabMaterial, QuizQuestion, Rubric, upload/response models
routers/curriculum.py    All endpoints
services/
  storage.py             MemoryStore (default) or MongoStore (STORAGE_BACKEND=mongo); see docs/data-model.md
  llm.py                 AzureLLMClient / MockLLMClient; build_llm_client() factory
  prompts.py             Prompt builders for 5 LLM tasks (return system, user tuples)
graphs/generation.py     LangGraph pipeline: spec → quiz → rubric → self_review
tests/                   Stage D (not yet implemented)
doc/
  plan.md                Design decisions and stage breakdown
  handoff.md             Session handoff — current status and where to look for what
  errors-log.md          Known pitfalls and fixes
```

**Generation flow:** `spec_generator → quiz_generator → rubric_generator → self_review`. Self-review issues trigger one retry back to `quiz_generator`. On `request-changes`, spec is preserved and only quiz+rubric are regenerated.

**RAG:** PDF text is extracted with `pypdf` and stored as `material_content` on the `LabMaterial` record. On generation, both `material_content` and `agent_instructions` are injected verbatim into every LLM prompt. No vector store.

## Deployment

```bash
docker build -t curriculum-designer .
docker run --env-file .env -p 8003:8003 curriculum-designer
```

Target: Azure Container Apps.

Deployment notes:
- **Health check:** `GET /health`. The service listens on `0.0.0.0:8003`.
- **The image builds and runs** (about 1.2 GB; verified with `LLM_BACKEND=mock STORAGE_BACKEND=memory`: generate, approve, typo check, the three PDF exports and CORS all work). It runs as root; add a non-root `USER` before exposing it to untrusted traffic.
- **Environment:** `LLM_BACKEND`, `AZURE_OPENAI_*`, `STORAGE_BACKEND` and, for MongoDB, `MONGODB_URI` / `MONGODB_DB` (see `.env.example`). Pass them with `--env` or `--env-file`. `docker run --env-file .env` fails if that file does not exist, so use `--env LLM_BACKEND=mock` for a quick try. Keep real credentials out of the image: add `.env` to a `.dockerignore` before building, since `COPY . .` would otherwise bake a local `.env` into it.
- **Storage:** with `STORAGE_BACKEND=memory` (the code default) a restart loses all labs and more than one replica would each hold different labs, so run a single replica. With `STORAGE_BACKEND=mongo` labs and uploaded files persist in MongoDB (set `MONGODB_URI`, keep the connection string out of the image and out of git).
- **Generation is synchronous** and can take 30-60 seconds on a real model, so raise any proxy or ingress timeout above that.
- **CORS** currently allows every origin (`allow_origins=["*"]` in `main.py`, marked TODO). Restrict it before exposing the service publicly.
- **Sign-in:** set `AUTH_MS_CLIENT_ID` (and `CORS` as above) in the deployed environment, or every endpoint stays open. See **Sign-in and course ownership**.

Before trusting a MongoDB deployment, run the connection check against it:

```bash
STORAGE_BACKEND=mongo python scripts/check_db.py
```

It reads `.env`, creates the indexes, writes a throwaway lab, file, user and
course, reads them back **on a second connection** — so what survives is the
database, not the process — and deletes them again. It never prints the
password, and it exits non-zero on the first problem, so it can gate a deploy.

## Updating dependencies

`requirements.in` lists what the service needs as version ranges. `requirements.txt` is generated from it and
records the exact version of everything installed, including indirect dependencies and the commit of each
package taken from GitHub, so a deploy only changes when this file changes. Do not edit it by hand.

After editing `requirements.in`, regenerate it with [uv](https://docs.astral.sh/uv/):

```bash
uv pip compile requirements.in -o requirements.txt --universal --python-version 3.10 --no-annotate
```

That keeps the versions already locked where it can. To move to newer ones, add `--upgrade` (everything) or
`--upgrade-package NAME` (one package, which is also how to take a newer commit of a GitHub package). Then
install into a fresh virtual environment, run the tests, and put both files in the same pull request.
