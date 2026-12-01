import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
    assert set(roster) == {"id", "students", "capabilities", "cooldown_seconds", "scoring"}
    assert roster["students"]["demo-private-a"]["split"] == "private"

    response = post(client, team)
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert (
        result["submission"]["public_score"]
        == result["best_public_score"]
        == pytest.approx(91.552868)
    )
    assert set(result["latest"]) == {"id", "public_score", "submitted_at"}
    path = f"/v1/teams/{team['id']}"
    dashboard = client.get(path + "/dashboard", headers=auth(team["api_key"])).json()
    assert dashboard["history"] == [result["submission"]]
    assert "best_private_score" not in dashboard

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
    assert "private_score" not in detail
    first = detail["students"][0]
    assert first["predictions"]["math"]["demo-teacher-b"] == {"mean": 6, "variance": 6.25}
    assert first["predictions"]["reasoning"]["demo-teacher-b"] == 0.15
    assert first["predictions"]["agentic"]["demo-teacher-b"] == 0.0
    assert first["reference"]["reasoning"]["demo-teacher-a"] == 12
    assert client.get("/v1/admin/standings", headers=auth(team["api_key"])).status_code == 403
    standings = client.get("/v1/admin/standings", headers=auth(ADMIN)).json()["items"]
    assert standings[0]["id"] == team["id"]
    assert standings[0]["best_private_score"] is not None
    assert standings[1]["best_private_score"] is None
    assert client.get("/v1/live-results").json() == {
        "best_public_scores": [result["best_public_score"]]
    }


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


def test_concurrent_admission_retry_exact_boundary_and_restart(service):
    client, clock, database, challenge = service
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
