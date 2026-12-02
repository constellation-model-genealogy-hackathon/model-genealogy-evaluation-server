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
| Probability | `0.8` | 80% probability the teacher contributed a positive amount |
| Amount | `{"mean": 12, "variance": 4}` | Gaussian location of 12 million tokens and variance of 4 million-tokens squared (standard deviation 2 million) |
| Amount with default variance | `{"mean": 12}` | Mean forecast with variance omitted |
| Omitted capability or teacher | Omitted or empty map | Probability zero for the corresponding cells |

Mix formats cell by cell. Numbers must be finite. Means and variances must be
nonnegative, and probabilities must be between zero and one. A zero variance
means an exact point forecast. Use `0` or `{"mean":0,"variance":0}`
to explicitly forecast none.

The maximum body size is 2 MiB. An accepted entry returns `201` and includes
the submission ID and both scores, latest and best scores, and the next
eligible submission timestamp before the announced deadline. Only accepted
requests start a cooldown. It is based on the stable team ID across restarts,
workers sharing the database, and key rotations. The regular cooldown is 30
minutes and drops to five minutes for the final 30 minutes before a configured
deadline. The challenge manifest supplies the announced deadline and transition. An attempt to submit a new entry during cooldown
returns `429` with `Retry-After` in whole seconds before the server reads the entry.

For practice, use `POST /v1/submissions?dry_run=true` with the team key. Include
every public student. Private students can be omitted. The response is `200`
with `public_score` and `public_student_scores`, a map from each public student
ID to its score. Dry runs can run during a cooldown and leave the dashboard,
standings, and team cooldown unchanged.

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
| `POST /v1/teams` | Organizer registers a team with `{"name":"…"}` and receives its generated key |
| `GET /v1/teams` | Organizer roster, including archived records |
| `GET /v1/teams/{id}` | Organizer or team profile |
| `PATCH /v1/teams/{id}` | Organizer or team rename with `{"name":"…"}` |
| `POST /v1/teams/{id}/api-key/rotate` | Organizer or team replaces the shared key |
| `DELETE /v1/teams/{id}` | Organizer archives a team, revokes its key, and retains history |
| `GET /v1/teams/{id}/dashboard` | Public and aggregate private score summaries and history for the authorized team |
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

## Organizer-only scoring rule

The loss is a weighted sum of two Brier-based terms. Both report formats are
evaluated on the same prediction targets and weights.

For an observed amount `y`, let `z = 1[y > 0]`. Let `p` be the probability
of positive distillation, and `q(t)` the probability that the amount exceeds
threshold `t` given positive distillation. A cell incurs:

```text
loss = 0.70 × (p − z)²
     + 0.30 × z × mean over thresholds t of (q(t) − 1[y > t])²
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
  Average the cell losses for each student, then average student losses within
  each split. The split score is `100 × (1 − mean loss)`. Each student carries
  equal weight, independent of how many candidate teachers it has.

The expected loss rewards truthful presence probabilities and truthful
conditional threshold probabilities. For a probability-only forecast, the
conditional term is independent of the reported probability, preserving the
incentive to give a calibrated probability even if the baseline amount model is
inaccurate. Amount predictions can improve on that baseline when they carry
better information. A zero outcome gives both formats the same loss when they
imply the same presence probability. The formats differ in which reports they
can express. A Gaussian with a nonnegative mean and positive variance implies
at least 50% presence. When the true chance is lower, a team can sometimes
improve its expected score by giving an amount forecast that captures the
positive amounts well but overstates presence. Letting teams report an
independent presence probability alongside a conditional amount forecast
would remove that coupling. The finite thresholds distinguish amounts
by the events they predict, so point forecasts in the same interval can tie.
A raw Gaussian density at the observed value can favor arbitrarily narrow
variances on exact hits and has a scale-dependent, unbounded reward. The bounded
Brier-based rule avoids that behavior.

The use of Brier losses at a grid of thresholds follows the ranked probability
score construction. [Gneiting and Raftery, 2007, section 6.4](https://doi.org/10.1198/016214506000001437)
