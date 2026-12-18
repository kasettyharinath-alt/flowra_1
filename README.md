<<<<<<< HEAD
# Flowra

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![React](https://img.shields.io/badge/Frontend-React-61DAFB?logo=react&logoColor=white)
![FastAPI](https://img.shields.io/badge/Gateway-FastAPI-009688?logo=fastapi&logoColor=white)
![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)

## About

**Flowra** is an interactive, graph-based workspace for branching AI conversations. It lets users explore alternative conversation paths while carrying relevant project constraints into each branch.

## Table of Contents

- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Setup & Installation](#setup--installation)
- [Database](#database)
- [Deployment](#deployment)
- [Tests](#tests)
- [How the App Works](#how-the-app-works)
- [Screenshots](#screenshots)
- [Security & Privacy Notes](#security--privacy-notes)
- [Future Improvements](#future-improvements)
- [License](#license)

## Tech Stack

- **Frontend:** React, Vite, Tailwind CSS, interactive node canvas UI
- **Backend Orchestration:** Python API gateway (FastAPI)
- **Constraint Management:** Decision and Constraint Propagation Graph
- **Database:** PostgreSQL (via `psycopg` 3, with a connection pool)

## Project Structure

```text
Flowra/
├── backend/                 # Backend orchestration and database layer
├── frontend/                # React + Vite client
├── docs/
│   └── images/              # README screenshots
├── .gitignore
└── README.md
```

## Setup & Installation

### 1. Create and activate a virtual environment

```bash
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# Windows Command Prompt
.\.venv\Scripts\activate.bat

# macOS / Linux
source .venv/bin/activate
```

### 2. Install dependencies

Run these commands from the project root:

```bash
cd backend
pip install -r requirements.txt

cd ../frontend
npm install
```

### 3. Set up PostgreSQL

Flowra needs a PostgreSQL 12+ database (UTF8 encoding). Locally, for example with Docker:

```bash
docker run --name flowra-pg -e POSTGRES_PASSWORD=change-me -e POSTGRES_DB=flowra -p 5432:5432 -d postgres:16
```

Or create a database on an existing server: `createdb flowra`.

### 4. Configure environment variables

Copy `backend/.env.example` to `backend/.env` and fill in real values:

```env
DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DBNAME
GROQ_API_KEY=your_groq_api_key
# GROQ_MODEL=openai/gpt-oss-20b   (optional)
# DB_POOL_MAX=10                  (optional, connections per process)
```

`DATABASE_URL` is a standard libpq connection URI (`postgresql://` or `postgres://`; SQLAlchemy-style `postgresql+psycopg://` is not supported). Most hosted providers require `?sslmode=require`.

Do not commit your real `.env` file or API key. Keep `.env` listed in `.gitignore` (but commit `.env.example`, which holds placeholders only).

### 5. Run the app

Start the backend in one terminal:

```bash
cd backend
uvicorn main:app --reload
```

The schema is created automatically on startup (see [Database](#database)). Start the frontend in a second terminal:

```bash
cd frontend
npm run dev
```

Open the local URL printed by Vite (commonly `http://localhost:5173`).

## Database

### Schema and migrations

The backend applies schema migrations automatically on every startup (`db.init()`). Applied versions are recorded in the `schema_migrations` table; each missing version is applied inside a single transaction guarded by a PostgreSQL advisory lock, so several workers (or serverless cold starts) starting at once are safe, and a failure leaves nothing half-applied. Running it repeatedly is a no-op.

To change the schema, append a new `(version, sql)` entry to `MIGRATIONS` in `backend/db.py`. The role in `DATABASE_URL` needs permission to create tables in its schema.

Ordering of threads and messages is explicit: both tables have a `seq` identity column, and every query sorts by it. (This replaces SQLite's implicit `rowid`.)

### Importing an existing SQLite database (optional, one-off)

If you have data in a SQLite file from an earlier version, copy it over with the separate import script. It is not run automatically.

```bash
cd backend
python migrate_sqlite_to_postgres.py --sqlite forkcanvas.db --dry-run   # just count rows
python migrate_sqlite_to_postgres.py --sqlite forkcanvas.db             # import
```

- The SQLite file is opened read-only and is never modified, renamed or deleted. Keep it as your backup.
- The target comes from `DATABASE_URL`. The script creates the schema if needed, imports threads, messages and constraint edges in their original order in one transaction, and compares row counts at the end.
- It refuses to run if the target database already contains threads, so it cannot duplicate or overwrite data. To re-run, start from an empty database.
- The SQLite file must already be at schema version 3. If it is older, run the previous SQLite version of the app against it once (it upgrades itself), or against a copy, then retry. Stop that app first so nothing writes during the import.

## Deployment

1. Provision a managed PostgreSQL database (Neon, Supabase, RDS, Railway, etc.) and copy its connection string.
2. Set `DATABASE_URL` (usually with `?sslmode=require`) and `GROQ_API_KEY` as environment variables in your host (for Vercel: Project Settings, then Environment Variables). Do not put them in the repository.
3. Deploy the backend. The first start creates the schema; to bring over old data, run the import script once from your machine with `DATABASE_URL` pointing at the production database.
4. Serverless hosts (e.g. Vercel) open many short-lived instances, each with its own pool. Use your provider's **pooled** connection string (PgBouncer / Neon pooler / Supabase pooler) and consider a small `DB_POOL_MAX` (for example `3`) so you stay under the database's connection limit. The backend disables server-side prepared statements, so transaction-mode poolers work.
5. Data now lives in PostgreSQL, so the old Vercel `/tmp` SQLite workaround no longer applies and data persists across deployments. If the database is unreachable at runtime, API calls return `503 database unavailable`.

## Tests

```bash
pip install pytest httpx
cd backend
pytest
```

Tests that touch the database need a **disposable** PostgreSQL database in `TEST_DATABASE_URL`; they create and drop a throwaway schema per test and never use `DATABASE_URL`. Without it, those tests are skipped and only the tests that need no database run.

```bash
TEST_DATABASE_URL=postgresql://postgres:change-me@localhost:5432/flowra_test pytest
```

## How the App Works

1. **Rule Initialization:** The root chat node establishes project parameters, such as the technology stack and storage policies. These are represented as structured constraints.
2. **Fork-Boundary Interception:** When a thread is forked, the gateway processes the conversation context before sending the request to the model.
3. **Active Constraint Propagation:** Relevant rules are passed along graph branches and displayed as badges, with an expandable parent-context summary.
4. **Constraint Enforcement:** The backend includes active constraints with each request and checks for conflicts before forwarding the prompt. A conflicting request can be rejected with an architectural conflict response.
5. **Persistence:** Nodes, edges, constraints, and chat transcripts are stored in PostgreSQL.

## Screenshots

### Flowra canvas and branching conversations

![Flowra canvas showing the root conversation and two branches](docs/images/flowra-canvas-overview.png)

### Example: response that follows active constraints

![A login endpoint response that uses parameterized PostgreSQL queries and JSON formatting](docs/images/constraint-success-example.png)

### Example: conflicting request blocked by active constraints

![A request to concatenate user input into raw SQL is rejected](docs/images/constraint-conflict-example.png)

## Security & Privacy Notes

- **Server-side constraints:** Keep constraint enforcement on the backend; do not rely only on frontend badges or client-side checks.
- **Persistence:** Conversation data is stored in the PostgreSQL database named by `DATABASE_URL`. Requests are sent to the LLM provider you configure. Use TLS (`sslmode=require`) for remote databases.
- **Secrets handling:** Store `DATABASE_URL` and API keys in `.env` (or your host's environment variables), add `.env` to `.gitignore`, and never commit secrets.

## Future Improvements

- Add Docker and Docker Compose support.
- Implement automated constraint extraction from natural-language messages.
- Add branch merging with constraint reconciliation.

## License

MIT — see the `LICENSE` file.
=======
# flowra_1
>>>>>>> d3a7982375143200a04f2501aff70a6e76f185b6
