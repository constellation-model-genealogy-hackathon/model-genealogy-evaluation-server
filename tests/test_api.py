import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from genealogy_eval import store
from genealogy_eval.app import MAX_BODY_BYTES, create_app
from genealogy_eval.challenge import Challenge, read_challenge

ADMIN = "synthetic-administrator-key-for-api-tests"
EXAMPLES = Path("examples")
SUBMISSION = json.loads((EXAMPLES / "submission.synthetic.json").read_text())


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def create_team(client, name="Example team"):
    response = client.post("/v1/teams", json={"name": name}, headers=auth(ADMIN))
    assert response.status_code == 201
    assert response.headers["location"] == "/v1/teams/" + response.json()["id"]
    return response.json()


@pytest.fixture
def service(tmp_path):
    challenge = read_challenge(EXAMPLES / "challenge.synthetic.json")
    current = [1_800_000_000.0]
    database = tmp_path / "organizer.db"
    app = create_app(challenge, database, ADMIN, clock=lambda: current[0])
    with TestClient(app) as client:
        yield client, current, database, challenge


def post(client, team, payload=SUBMISSION, **headers):
    return client.post("/v1/submissions", json=payload, headers=auth(team["api_key"]) | headers)


def test_mixed_submission_public_projection_and_role_boundaries(service):
    client, _, _, _ = service
    team = create_team(client)
    other = create_team(client)
    roster = client.get("/v1/challenge").json()
    assert set(roster) == {"id", "students", "capabilities", "cooldown_seconds"}
    assert roster["students"]["demo-private-a"]["split"] == "private"

    retry = {"Idempotency-Key": "mixed-entry"}
    response = post(client, team, **retry)
    assert response.status_code == 201
    explicit_variance = deepcopy(SUBMISSION)
    explicit_variance["demo-public-a"]["math"]["demo-teacher-b"]["variance"] = 6.25
    assert post(client, team, explicit_variance, **retry).status_code == 409
    replay = post(client, team, **retry)
    assert replay.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert (
        result["submission"]["public_score"]
        == result["best_public_score"]
        == pytest.approx(91.552868)
    )
    path = f"/v1/teams/{team['id']}"
    dashboard = client.get(path + "/dashboard", headers=auth(team["api_key"])).json()
    private_score = pytest.approx(75.877545)
    assert result["submission"]["private_score"] == private_score
    assert replay.json()["submission"] == result["submission"]
    assert result["latest"] == result["submission"]
    assert result["best_private_score"] == private_score
    assert dashboard["history"] == [result["submission"]]
    assert dashboard["latest"]["private_score"] == private_score
    assert dashboard["best_private_score"] == private_score
    assert client.get(path + "/dashboard", headers=auth(other["api_key"])).status_code == 404

    detail_url = path + "/submissions/" + result["submission"]["id"]
    assert client.get(detail_url).status_code == 401
    assert client.get(detail_url, headers=auth(other["api_key"])).status_code == 404
    assert (
        client.get(
            detail_url.replace(team["id"], other["id"]), headers=auth(other["api_key"])
        ).status_code
        == 404
    )
    detail = client.get(detail_url, headers=auth(team["api_key"])).json()
    assert [item["id"] for item in detail["students"]] == ["demo-public-a", "demo-public-b"]
    assert detail["private_score"] == private_score
    first = detail["students"][0]
    assert first["predictions"]["reasoning"]["demo-teacher-a"] == {"mean": 10, "variance": 4}
    assert first["predictions"]["math"]["demo-teacher-b"] == {"mean": 6}
    assert first["predictions"]["reasoning"]["demo-teacher-b"] == 0.15
    assert first["predictions"]["agentic"]["demo-teacher-b"] == 0.0
    assert first["reference"]["reasoning"]["demo-teacher-a"] == 12
    assert client.get("/v1/admin/standings", headers=auth(team["api_key"])).status_code == 403
    standings = client.get("/v1/admin/standings", headers=auth(ADMIN)).json()["items"]
    assert standings[0]["id"] == team["id"]
    assert standings[0]["best_private_score"] is not None
    assert standings[1]["best_private_score"] is None
    assert "score_history" not in standings[0]
    query = "/v1/admin/standings?history=true"
    assert client.get(query).status_code == 401
    assert client.get(query, headers=auth(team["api_key"])).status_code == 403
    history = client.get(query, headers=auth(ADMIN)).json()["items"]
    assert history[0]["score_history"] == [
        {
            "submitted_at": result["submission"]["submitted_at"],
            "score": standings[0]["latest_private_score"],
        }
    ]
    assert history[1]["score_history"] == []
    assert client.get("/v1/live-results").json() == {
        "best_public_scores": [result["best_public_score"]]
    }


def test_dry_run_scores_only_public_without_using_cooldown(service):
    client, _, _, challenge = service
    team = create_team(client)
    headers = auth(team["api_key"]) | {"Idempotency-Key": "first-entry"}
    path = "/v1/submissions?dry_run=true"
    public_predictions = {
        key: SUBMISSION[key]
        for key, student in challenge.students.items()
        if student.split == "public"
    }
    dashboard = f"/v1/teams/{team['id']}/dashboard"

    assert client.post(path, json=public_predictions).status_code == 401
    assert client.post(path, json=public_predictions, headers=auth(ADMIN)).status_code == 403
    assert client.post(path, json={}, headers=headers).status_code == 400
    initial = client.get(dashboard, headers=headers).json()
    preview = client.post(path, json=public_predictions, headers=headers)
    assert preview.status_code == 200
    assert client.post(path, json=SUBMISSION, headers=headers).json() == preview.json()
    assert client.get(dashboard, headers=headers).json() == initial
    assert client.get("/v1/live-results").json() == {"best_public_scores": []}

    improved = deepcopy(public_predictions)
    improved["demo-public-a"] = {
        capability: {
            teacher: {"mean": amount, "variance": 0.0} for teacher, amount in teachers.items()
        }
        for capability, teachers in challenge.truth["demo-public-a"].items()
    }
    improved_scores = client.post(path, json=improved, headers=headers).json()
    previous_scores = preview.json()["public_student_scores"]
    assert improved_scores["public_student_scores"] == previous_scores | {"demo-public-a": 100.0}
    assert improved_scores["public_score"] > preview.json()["public_score"]

    official = client.post("/v1/submissions", json=SUBMISSION, headers=headers)
    assert official.status_code == 201
    scores = preview.json()
    assert set(scores) == {"public_score", "public_student_scores"}
    assert set(scores["public_student_scores"]) == set(public_predictions)
    assert scores["public_score"] == official.json()["submission"]["public_score"]
    assert scores["public_score"] == pytest.approx(
        sum(scores["public_student_scores"].values()) / len(public_predictions)
    )
    assert "public_student_scores" not in official.json()["submission"]
    after = client.get(dashboard, headers=headers).json()
    assert client.post(path, json=public_predictions, headers=headers).json() == preview.json()
    assert client.get(dashboard, headers=headers).json() == after
    cooldown = post(client, team)
    assert cooldown.status_code == 429
    assert cooldown.headers["retry-after"] == "1800"


@pytest.mark.parametrize(
    "change",
    [
        lambda payload: payload.pop("demo-private-a"),
        lambda payload: payload.update({"unknown-student": {}}),
        lambda payload: payload["demo-public-a"].update({"if": {}}),
        lambda payload: payload["demo-public-b"].update({"math": {"demo-teacher-a": 0.6}}),
        lambda payload: payload["demo-public-b"].update(
            {"math": {"demo-teacher-b": {"variance": 10}}}
        ),
        lambda payload: payload["demo-public-b"].update(
            {"math": {"demo-teacher-b": {"mean": 2, "variance": -1}}}
        ),
        lambda payload: payload["demo-public-b"].update(
            {"math": {"demo-teacher-b": {"mean": 2, "variance": None}}}
        ),
        lambda payload: payload["demo-public-b"].update({"math": {"demo-teacher-b": 1.01}}),
        lambda payload: payload["demo-public-b"].update({"math": {"demo-teacher-b": True}}),
        lambda payload: payload["demo-public-b"].update({"math": {"demo-teacher-b": "0.5"}}),
    ],
)
def test_invalid_submission_does_not_start_cooldown(service, change):
    client, _, _, _ = service
    team = create_team(client)
    payload = deepcopy(SUBMISSION)
    change(payload)
    assert post(client, team, payload).status_code == 400
    assert post(client, team).status_code == 201


def test_rejects_duplicate_nonfinite_and_oversized_documents(service):
    client, _, _, _ = service
    team = create_team(client)
    headers = auth(team["api_key"]) | {"Content-Type": "application/json"}
    encoded = json.dumps(SUBMISSION)
    for content in [
        encoded.replace('"demo-private-a": {}', '"demo-private-a": {}, "demo-private-a": {}'),
        encoded.replace('"mean": 10', '"mean": 1e500'),
        encoded.replace('"mean": 10', '"mean": NaN'),
        encoded.replace('"mean": 10', '"mean": ' + "9" * 500),
    ]:
        assert client.post("/v1/submissions", content=content, headers=headers).status_code == 400
    response = client.post("/v1/submissions", content=b" " * (MAX_BODY_BYTES + 1), headers=headers)
    assert response.status_code == 413


def test_concurrent_admission_retry_exact_boundary_and_restart(service, monkeypatch):
    client, clock, database, challenge = service
    received_grades = []
    grade = store.grade

    def track_grade(challenge, predictions):
        received_grades.append(predictions)
        return grade(challenge, predictions)

    monkeypatch.setattr(store, "grade", track_grade)
    team = create_team(client)
    keys = ["request-one", "request-two"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda key: post(client, team, **{"Idempotency-Key": key}), keys))
    assert sorted(result.status_code for result in results) == [201, 429]
    won = next(index for index, result in enumerate(results) if result.status_code == 201)
    first = results[won].json()["submission"]
    assert results[1 - won].headers["retry-after"] == "1800"
    header = {"Idempotency-Key": keys[won]}
    assert (replay := post(client, team, **header)).status_code == 200
    assert replay.json()["submission"] == first
    empty = {student: {} for student in SUBMISSION}
    assert post(client, team, payload=empty, **header).status_code == 409
    assert len(received_grades) == 1
    cooling = client.post("/v1/submissions", headers=auth(team["api_key"]), content=b"")
    assert cooling.status_code == 429
    replacement = client.post(
        f"/v1/teams/{team['id']}/api-key/rotate", headers=auth(team["api_key"])
    ).json()
    assert post(client, team).status_code == 401
    clock[0] += 1799.5
    with TestClient(create_app(challenge, database, ADMIN, clock=lambda: clock[0])) as restarted:
        cooling = post(restarted, replacement, payload=empty)
        assert cooling.status_code == 429
        assert cooling.headers["retry-after"] == "1"
        clock[0] += 0.5
        second = post(restarted, replacement, payload=empty)
        assert second.status_code == 201
        assert second.json()["latest"]["public_score"] < second.json()["best_public_score"]
        assert second.json()["best_public_score"] == first["public_score"]
    assert len(received_grades) == 2


def test_team_rename_archive_and_results(service):
    client, _, _, _ = service
    team = create_team(client)
    headers = auth(team["api_key"])
    path = f"/v1/teams/{team['id']}"
    assert client.get(f"/v1/me?key={team['api_key']}").status_code == 401
    assert client.get("/v1/teams", headers=headers).status_code == 403
    assert client.get("/v1/me", headers=headers).json() == {"role": "team", "team_id": team["id"]}
    assert (
        client.patch(path, headers=headers, json={"name": " Updated "}).json()["name"] == "Updated"
    )
    assert post(client, team).status_code == 201
    assert client.delete(path, headers=headers).status_code == 403
    assert client.delete(path, headers=auth(ADMIN)).status_code == 204
    assert client.get("/v1/me", headers=headers).status_code == 401
    assert client.get("/v1/live-results").json() == {"best_public_scores": []}
    assert client.get("/v1/admin/standings?history=true", headers=auth(ADMIN)).json() == {
        "items": []
    }
    kept = client.get(path + "/dashboard", headers=auth(ADMIN)).json()
    assert len(kept["history"]) == 1
    assert kept["team"]["api_key"] is None


def test_database_fails_closed_when_challenge_changes(service):
    _, _, path, challenge = service
    changed = challenge.model_dump()
    changed["truth"]["demo-private-a"]["math"]["demo-teacher-b"] = 12
    with (
        pytest.raises(ValueError, match="Challenge or scoring changed"),
        TestClient(create_app(Challenge.model_validate(changed), path, ADMIN)),
    ):
        pass


def test_workers_bootstrap_fresh_database_together(tmp_path):
    challenge = read_challenge(EXAMPLES / "challenge.synthetic.json")

    def open_worker(database, barrier):
        worker = store.Store(database, ADMIN, challenge)
        barrier.wait()
        worker.open()
        assert worker.public_results() == []

    with ThreadPoolExecutor(max_workers=4) as pool:
        for attempt in range(6):
            database = tmp_path / f"worker-test-{attempt}.sqlite3"
            barrier = Barrier(4, timeout=5)
            for future in [pool.submit(open_worker, database, barrier) for _ in range(4)]:
                future.result(timeout=15)


def test_equivalent_signed_zero_replay_with_current_and_legacy_rows(service):
    client, _, database, _ = service
    team = create_team(client)
    retry = {"Idempotency-Key": "zero-comparison"}
    signed = {
        "reasoning": {
            "demo-teacher-a": -0.0,
            "demo-teacher-b": {"mean": -0.0, "variance": -0.0},
        }
    }
    request = {student: {} for student in SUBMISSION} | {"demo-public-a": signed}
    first = post(client, team, payload=request, **retry)
    assert first.status_code == 201
    submission_id = first.json()["submission"]["id"]
    unsigned = deepcopy(request)
    unsigned["demo-public-a"]["reasoning"] = {
        "demo-teacher-a": 0.0,
        "demo-teacher-b": {"mean": 0.0, "variance": 0.0},
    }
    assert post(client, team, payload=unsigned, **retry).status_code == 200
    with closing(sqlite3.connect(database)) as db, db:
        stored = json.loads(db.execute("SELECT predictions FROM submissions").fetchone()[0])[
            "_submitted"
        ]
        assert "-0.0" not in json.dumps(stored["demo-public-a"]["reasoning"])
        stored["demo-public-a"]["reasoning"].update(signed["reasoning"])
        legacy = store.canonical_json(stored)
        db.execute(
            "UPDATE submissions SET predictions = ?, payload_sha256 = ?",
            (legacy, hashlib.sha256(legacy.encode()).hexdigest()),
        )
    replay = post(client, team, payload=unsigned, **retry)
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "legacy_retry_unavailable"
    detail = client.get(
        f"/v1/teams/{team['id']}/submissions/{submission_id}", headers=auth(team["api_key"])
    ).json()
    assert detail["students"][0]["predictions"]["reasoning"]["demo-teacher-b"] == {"mean": 0}


def test_scheduled_submission_boundaries_and_private_grace(tmp_path, monkeypatch):
    challenge = read_challenge(EXAMPLES / "challenge.synthetic.json")
    deadline = datetime.fromisoformat("2026-12-05T18:30:00-08:00").timestamp()
    clock = [deadline - 35 * 60]
    monkeypatch.setenv("GENEALOGY_PUBLIC_CUTOFF", store.iso(deadline))
    app = create_app(challenge, tmp_path / "organizer.db", ADMIN, clock=lambda: clock[0])

    with TestClient(app) as client:
        team = create_team(client)
        other = create_team(client, "Other team")
        announced = {
            "submission_deadline": store.iso(deadline),
            "reduced_cooldown_from": store.iso(deadline - 30 * 60),
            "reduced_cooldown_seconds": 300,
        }
        assert (
            client.get("/v1/challenge").json()
            == json.loads(json.dumps(challenge.manifest())) | announced
        )
        first = post(client, team)
        assert first.status_code == 201
        assert first.json()["next_submission_at"] == announced["reduced_cooldown_from"]

        def retry_after(team, expected):
            response = post(client, team)
            assert response.status_code == 429
            assert response.headers["Retry-After"] == str(expected)

        retry_after(team, 300)
        clock[0] = deadline - 32 * 60
        assert post(client, other).status_code == 201
        clock[0] = deadline - 30 * 60 - 0.5
        retry_after(team, 1)
        clock[0] = deadline - 30 * 60
        assert post(client, team).status_code == 201
        retry_after(team, 300)
        retry_after(other, 180)
        clock[0] += 3 * 60
        assert post(client, other).status_code == 201
        retry_after(team, 120)
        clock[0] += 2 * 60
        assert post(client, team).status_code == 201

        clock[0] = deadline - 1
        last_before = post(client, team)
        assert last_before.status_code == 201
        assert last_before.json()["next_submission_at"] is None
        retry_after(team, 1)

        clock[0] = deadline
        paths = [post(client, team) for _ in range(3)]
        assert all(response.status_code == 201 for response in paths)
        assert len({response.json()["submission"]["id"] for response in paths}) == 3
        assert all(response.json()["next_submission_at"] is None for response in paths)
        clock[0] = deadline + 599.9
        retry_key = {"Idempotency-Key": "last-accepted"}
        last = post(client, team, **retry_key)
        assert last.status_code == 201
        clock[0] = deadline + 600
        closed = post(client, team)
        assert closed.status_code == 403
        assert closed.json() == {
            "error": {"code": "submissions_closed", "message": "Submissions are closed."}
        }
        assert "Retry-After" not in closed.headers
        assert post(client, other).status_code == 403
        replay = post(client, team, **retry_key)
        assert replay.status_code == 200
        assert replay.json()["submission"] == last.json()["submission"]

        view = client.get(f"/v1/teams/{team['id']}/dashboard", headers=auth(team["api_key"])).json()
        assert view["latest"]["private_score"] is not None
        assert view["submission_deadline"] == announced["submission_deadline"]
        assert view["next_submission_at"] is None
