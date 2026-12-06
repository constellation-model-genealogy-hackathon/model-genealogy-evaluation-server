# Model Genealogy Evaluation Server

Team registration, an authenticated submission API, and score dashboards for the
Model Genealogy Hackathon. Participants submit
forecasts of how much distillation data each student received from each candidate
teacher across reasoning, math, instruction following, and agentic tasks.

The team workflow follows the
[reference evaluation server](https://github.com/constellation-model-genealogy-hackathon/redteam-hackathon-evaluation-server)
at `7b001f0`. Organizers register teams, distribute shared keys, view score
histories, and archive teams. Teams can rename themselves and rotate their keys.

## Local demo

With Python 3.13, uv, and Node.js 24, run from the repository root.

```bash
uv sync --locked
npm ci --prefix frontend
npm run --prefix frontend build

export GENEALOGY_ADMIN_KEY="$(openssl rand -hex 32)"
export GENEALOGY_CHALLENGE="$PWD/examples/challenge.synthetic.json"
export GENEALOGY_DATABASE="$PWD/data/demo/organizer.sqlite3"
uv run --locked uvicorn genealogy_eval.app:create_app --factory --host 127.0.0.1 --port 8000
```

Sign in at `http://127.0.0.1:8000/admin` using the administrator key. Create a
team, copy its API key, and open its shareable dashboard link in a fresh tab.
In a terminal with `TEAM_API_KEY` set to that team's key, submit the sample:

```bash
curl --fail-with-body http://127.0.0.1:8000/v1/submissions \
  -H "Authorization: Bearer $TEAM_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: sample-1" \
  --data-binary @examples/submission.synthetic.json
```

The dashboard polls for scores. Open the latest score to browse the public
students and compare each submission against the reference. The example covers
both submission formats and leaves the synthetic private student as an empty
object, giving that student zero predictions.

## Challenge setup

The production inputs are the organizer's final student IDs, the public/private
assignment of each student, their allowed teacher IDs, and realized distilled
token counts by capability and teacher. The checked-in example is synthetic.
The challenge JSON uses the example's shape.

- `id` identifies the challenge. `token_scale_m` is a representative positive
  amount in millions of tokens. It sets the scoring thresholds, probability
  baseline and default variance. Choose and document it using
  the challenge design or public data before accepting submissions.
- `students` maps every student ID to a `split` and an ordered, nonempty
  `teachers` list. The challenge has at least one student per split. Include
  candidate teachers for undistilled students so false positives can be scored.
- `truth` maps the same IDs to all four capabilities. Every capability must
  have an explicit nonnegative count for every allowed teacher, including zeros.
  Divide token counts by 1,000,000 when producing this file. Use realized counts
  from the final artifact accounting, including the intended definition of
  repeated training exposure.
- `families` maps every student ID to a model family. The scorer weights the
  families present in a split equally. When the map is omitted, the scorer
  weights students equally. The family map stays in the organizer file.

Keep the challenge JSON, the database and its backups, and credentials outside
Git. Configure `GENEALOGY_CHALLENGE` and `GENEALOGY_DATABASE` with absolute
paths. The database directory and files should have modes `0700` and `0600`,
respectively. New directories and files are created with those permissions.
The database is bound to the challenge manifest, answers, and scoring version.
When upgrading from an earlier supported scoring version, the evaluator
regrades the stored predictions in one transaction and keeps teams,
submission IDs, and timestamps. Start with a separate database for changes to
the challenge data. Use SQLite's backup API for a consistent backup of an active
database in WAL mode.

Set `GENEALOGY_PUBLIC_CUTOFF` to an ISO 8601 timestamp with an explicit
offset on every worker to schedule the announced deadline. For the December 5
event, use `2026-12-05T18:30:00-08:00`. The cooldown drops to five minutes ten
minutes before the deadline and to two seconds one minute before it. The server
accepts new entries for one additional minute at the two-second cadence, then
closes admission. Keep this additional window organizer-only. An unset cutoff
leaves the ordinary demo admission schedule in effect.

The production build is served from the same origin as the API. Use an HTTPS
reverse proxy and pass the administrator key through your deployment secret
store. Install Git on the evaluator host to load team write-ups in the judging
dashboard. For local development, the shell and API use the same loopback port.
Organizer sign-in survives a reload in the same browser tab and clears on
sign-out or key revocation. Team invite links pass the team key in a URL
fragment, which the dashboard consumes on opening the page.

[Submission API and scoring](docs/submissions.md) · [Synthetic manifest](examples/challenge.synthetic.json)

## Verification

```bash
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked pytest -q
npm run --prefix frontend build
npm exec --prefix frontend playwright -- install chromium
npm test --prefix frontend
```

The browser tests start the built dashboard with an isolated SQLite database and
synthetic challenge on loopback.

The landing-page model logos are from [Lobe Icons](https://github.com/lobehub/lobe-icons/tree/5034719d101444e1e5931831bdc1a858c9111f8a/packages/static-png/light). The paths are illustrative. The shared sample pool contains [excerpts from public benchmarks](frontend/public/assets/lineage/BENCHMARKS.md).
