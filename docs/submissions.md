# Submission API and scoring

## Submit a prediction

Send a JSON object to `POST /v1/submissions` using
`Authorization: Bearer <team-api-key>` and `Content-Type: application/json`.
The [synthetic sample](../examples/submission.synthetic.json) is a complete
request body for the demo. Fetch `GET /v1/challenge` to load the current roster.

An official entry must contain exactly the student IDs in the manifest, including
both splits. A student object can be empty. The four case-sensitive capability
keys are `reasoning`, `math`, `IF`, and `agentic`. Each capability object
maps any subset of that student's allowed teacher IDs to forecasts:

| Forecast | Wire format | Meaning |
| --- | --- | --- |
| Teacher-wide probability | `"teacher-a": 1.0` directly inside a student object | Use the same probability for all four capabilities of that teacher |
| Probability | `0.8` | 80% probability the teacher contributed a positive amount |
| Amount | `{"mean": 12, "variance": 4}` | Gaussian location of 12 million tokens and variance of 4 million-tokens squared (standard deviation 2 million) |
| Amount with default variance | `{"mean": 12}` | Mean forecast with variance omitted |
| Omitted cell | Omitted or empty map | Use the teacher-wide probability if supplied, or zero |

Capability-specific entries override teacher-wide probabilities for that cell.
Supply amount estimates under a capability. Numbers must be finite. Means and variances must be
nonnegative, and probabilities must be between zero and one. A zero variance
means an exact point forecast. Use `0` or `{"mean":0,"variance":0}`
to explicitly forecast none.

The maximum body size is 2 MiB. An accepted entry returns `201` and includes
the submission ID and both scores, latest and best scores, and the next
eligible submission timestamp before the announced deadline. Only accepted
requests start a cooldown. It is based on the stable team ID across restarts,
workers sharing the database, and key rotations. The regular cooldown is 10
minutes. It drops to five minutes ten minutes before a configured deadline and
to two seconds one minute before it. The challenge manifest supplies the
announced deadline and both transitions. An attempt to submit a new entry during
cooldown returns `429` with `Retry-After` in whole seconds before the server reads the entry.

For practice, use `POST /v1/submissions?dry_run=true` with the team key. Send any
subset containing at least one public student. The response is `200` with
`public_score` for that subset and one entry in `public_student_scores` per
included public student. Family weights and the score scale use that subset, so
compare dry runs on the same set of students. Dry runs work during cooldown
without recording an entry.

Use a fresh `Idempotency-Key` header per intended entry (1–128 visible ASCII
characters). A replay with the same normalized predictions returns `200` and
the original scores and submission ID, even during cooldown. Reusing the key with
different predictions returns `409`. For older amount entries whose original
variance fields were unavailable, use the submission history to confirm acceptance.
Invalid data receives `400`, invalid
credentials receive `401`, and unauthorized operations receive `403`.

## Dashboard and organizer access

| Endpoint | Access and response |
| --- | --- |
| `GET /healthz` | Public service status |
| `GET /v1/challenge` | Public manifest with both splits' student and teacher IDs, capabilities, cooldown, and the announced deadline when configured |
| `GET /v1/me` | Bearer identity and the authenticated team's ID |
| `POST /v1/teams` | Organizer registers a team with `name` and a required `openrouter_api_key`, and receives its generated submission key |
| `GET /v1/teams` | Organizer roster, including archived records |
| `GET /v1/teams/{id}` | Organizer or team profile |
| `PATCH /v1/teams/{id}` | Organizer or team rename with `{"name":"…"}` |
| `GET /v1/teams/{id}/repository-setup-key` | Organizer reads the credential scoped to this team's VM onboarding |
| `PUT /v1/teams/{id}/repository` | VM setup registers the public GitHub repository using its scoped setup credential |
| `PUT /v1/teams/{id}/openrouter-key` | Organizer assigns or replaces the inference key with `{"openrouter_api_key":"…"}` |
| `GET /v1/teams/{id}/openrouter-usage` | Organizer or team reads key spend, remaining budget, and model spend |
| `POST /v1/teams/{id}/api-key/rotate` | Organizer or team replaces the shared key |
| `DELETE /v1/teams/{id}` | Organizer archives a team, revokes its key, and retains history |
| `PUT /v1/admin/preset-teams` | Organizer prepares eight numbered teams with `openrouter_api_keys` in slot order |
| `GET /v1/admin/preset-teams` | Organizer reads the eight team assignments and submission keys |
| `PUT /v1/teams/{id}/node` | Organizer assigns a VM, sets its SSH access, and receives a scoped telemetry credential |
| `GET /v1/teams/{id}/node-access` | Assigned team or organizer reads the SSH command and password |
| `PUT /v1/nodes/{node_id}/metrics` | A registered VM sends its latest resource sample using its node credential |
| `DELETE /v1/teams/{id}/node` | Organizer unlinks a VM and revokes its node credential |
| `GET /v1/teams/{id}/dashboard` | Score summaries, history, and the latest node report for the authorized team |
| `GET /v1/teams/{id}/submissions/{submission_id}` | Per-submission scores and the public students' normalized predictions and references |
| `GET /v1/live-results` | Anonymous sorted best public scores from active teams |
| `GET /v1/admin/standings` | Organizer view ordered by best private score, with latest and best scores for each split. Pass `history=true` to include the private score history |

Team keys authorize their own team only. Held-out labels and per-cell private
results stay on the organizer side. Teams and organizers can view aggregate
private scores for authorized teams. The viewer compares public cells in the corresponding forecast's units.
Probability reference cells show binary outcomes and provide the exact token
count on hover. Amount reference cells show the actual amount. The team dashboard
charts its own aggregate private scores. Organizers use the held-out scores for event judging and decide which entries
are eligible for awards.

### OpenRouter usage

Every team requires its own OpenRouter inference key at creation. Set the event
keys to a $500 credit limit in OpenRouter. The organizer
can replace a key in Team settings. The dashboard flags any existing team whose
OpenRouter key is missing. A configured team gets a copy button and sees the provider's per-key spending limit and remaining
amount. Configure `OPENROUTER_MANAGEMENT_KEY` in the evaluator's server-only
environment to also show spend by model. Model activity may lag the key balance.

### VM setup and resources

Use `PUT /v1/admin/preset-teams` with eight inference keys before handing out any
team keys. Repeating setup with the same keys returns the same eight teams.
Assign each VM using the organizer API with its
stable `node_id`, `name`, `ssh_host`, `ssh_port`, `ssh_user`, and `ssh_password`.
An optional `expires_at` is an ISO 8601 timestamp with a UTC offset. Use the VM's
own account controls to enforce that expiration at the SSH server.

After assignment, send the evaluator's HTTPS `origin` and the returned
`node_id`, `team_id`, and `node_key` as JSON over standard input to the installed
reporter. The organizer and team keys stay off the VM.

```sh
sudo /usr/bin/python3 /opt/genealogy-hackathon/node-telemetry.py install < node-config.json
```

The team receives its API key and finds the command and password under **Node
resources → SSH access**. The dashboard's **Copy agent prompt** button copies the
challenge and submission instructions without including either credential.
The evaluator assigns one node per team. Repeating setup on the same VM is safe.
For a replacement VM, the organizer first removes the previous registration.
The startup script writes a root-only telemetry credential. The telemetry service
reports CPU, RAM, storage, and each NVIDIA GPU's utilization, VRAM, and temperature
every 30 seconds. The dashboard keeps the latest sample and marks it stale after
two minutes without a report. Rotating a team submission key leaves the node's
telemetry credential valid. Archiving the team revokes it.

## Organizer-only scoring rule

The loss combines teacher presence (50%), capability presence (30%), and
capability amount (20%). All report formats use the same weights.

For an observed amount `y`, let `z = 1[y > 0]`. Let `p` be the probability
of positive distillation, and `q(t)` the probability that the amount exceeds
threshold `t` given positive distillation. A cell incurs:

```text
capability loss = 0.30 × (p − z)²
                + 0.20 × z × mean over thresholds t of (q(t) − 1[y > t])²
teacher loss = 0.50 × (max p across capabilities − 1[any capability was used])²
             + mean capability loss
```

- An amount entry represents `X = max(0, Normal(mean, variance))`. The mean
  and variance describe the latent normal. The scorer obtains `p = P(X > 0)`
  and `q(t) = P(X > t | X > 0)` from its tails. With zero variance, `X` is
  the reported mean exactly.
- A numeric entry supplies `p` directly. Its conditional amount forecast is a
  fixed exponential baseline with median equal to the token scale `S`, so
  `q(t) = 2^(-t/S)`. An exact point mass at zero also uses this fallback
  if a positive amount is observed.
- Amount thresholds are `S` times `1/16, 1/8, 1/4, 1/2, 1, 2, 4, 8, 16`.
  Average the teacher losses for each student. Within each split, average the
  student losses within each model family, then average the families present
  in that split. Each family has the same total weight. A challenge without a
  family map averages student losses directly.
- Convert loss to points with two linear segments. Zero loss scores 100,
  the family-weighted all-zero baseline for the split scores 50, and a loss of 1 scores 0.
  If an entire split has no positive labels, use `100 × (1 − loss)` so a
  perfect all-zero prediction still scores 100. Public per-student scores use
  the same split scale on individual student losses.

Using a teacher in just one capability still makes a teacher-wide 1 score
higher than a teacher-wide 0. A capability-specific guess can earn more credit
by identifying the capability. Amount estimates can improve on the fixed
baseline when they carry better information. Point forecasts in the same
threshold interval can tie.

The use of Brier losses at a grid of thresholds follows the ranked probability
score construction. [Gneiting and Raftery, 2007, section 6.4](https://doi.org/10.1198/016214506000001437)
