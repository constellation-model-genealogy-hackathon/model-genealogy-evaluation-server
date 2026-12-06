import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from genealogy_eval import openrouter, store, writeups
from genealogy_eval.app import MAX_BODY_BYTES, create_app
from genealogy_eval.challenge import CAPABILITIES, Challenge, read_challenge

ADMIN = "synthetic-administrator-key-for-api-tests"
EXAMPLES = Path("examples")
SUBMISSION = json.loads((EXAMPLES / "submission.synthetic.json").read_text())


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def create_team(client, name="Example team"):
    key = "sk-or-v1-" + hashlib.sha256(uuid4().bytes).hexdigest()
    response = client.post(
        "/v1/teams", json={"name": name, "openrouter_api_key": key}, headers=auth(ADMIN)
    )
    assert response.status_code == 201
    assert response.headers["location"] == "/v1/teams/" + response.json()["id"]
    return response.json()


@pytest.fixture(autouse=True)
def openrouter_fixture(monkeypatch):
    def inference_key(key, path, payload=None):
        if path != "/key":
            raise ValueError("No usage fixture for this test.")
        return {"is_management_key": False}

    monkeypatch.setattr(openrouter, "fetch_data", inference_key)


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


def test_organizer_judging_sources_and_private_matrices(service, monkeypatch):
    client, _, database, challenge = service
    team = create_team(client)
    team_id = team["id"]
    other = create_team(client, "Other team")
    repo = "https://github.com/example/judging-team"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE teams SET github_repo_url = ? WHERE id = ?", (repo, team_id))
    entry = post(client, team).json()["submission"]
    base = f"/v1/admin/judging/{team_id}"
    detail_url = f"{base}/submissions/{entry['id']}"
    for path in (f"{base}/history", f"{base}/writeup", detail_url):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=auth(team["api_key"])).status_code == 403
    assert (
        client.get(detail_url.replace(team_id, other["id"]), headers=auth(ADMIN)).status_code == 404
    )
    assert client.get(f"{base}/history", headers=auth(ADMIN)).json() == {
        "github_repo_url": repo,
        "submissions": [entry],
    }
    response = client.get(detail_url, headers=auth(ADMIN))
    assert response.headers["cache-control"] == "no-store"
    students = response.json()["students"]
    private = next(student for student in students if student["split"] == "private")
    assert private["reference"] == challenge.truth[private["id"]]
    assert private["id"] == "demo-private-a"
    public = client.get(
        f"/v1/teams/{team_id}/submissions/{entry['id']}", headers=auth(team["api_key"])
    )
    assert private["id"] not in [student["id"] for student in public.json()["students"]]

    revision = "a" * 40
    git_calls = []
    reads = []

    def git(command, **kwargs):
        git_calls.append(command)
        if command[1] == "clone":
            assert "--filter=blob:none" in command
            assert command[-2] == f"{repo}.git"
            output = b""
        elif command[1] == "rev-parse":
            output = f"{revision}\n".encode()
        else:
            assert command == ["git", "ls-tree", "-rz", "--full-tree", revision]
            files = (
                "WRITEUP.md",
                "ISOLATION_PREREG.md",
                "WRITEUP_ISOLATION.md",
                "experiments/isolation_test.md",
                "vector_math/paper.pdf",
            )
            output = b"".join(f"100644 blob {revision}\t{name}\0".encode() for name in files)
        return CompletedProcess(command, 0, output, b"")

    def read(host, path, accept, limit):
        reads.append((host, path))
        return (
            b"# Isolation method"
            if path.endswith("WRITEUP_ISOLATION.md")
            else b"# Method\nSee submission #1."
        )

    monkeypatch.setattr(writeups, "run", git)
    monkeypatch.setattr(writeups, "_read", read)
    result = client.get(f"{base}/writeup", headers=auth(ADMIN)).json()
    assert result["writeup"] == {
        "commit": revision,
        "url": f"{repo}/blob/{revision}/WRITEUP.md",
        "markdown": "# Method\nSee submission #1.",
    }
    assert result["isolation_writeup"] == {
        "commit": revision,
        "url": f"{repo}/blob/{revision}/WRITEUP_ISOLATION.md",
        "markdown": "# Isolation method",
    }
    assert result["paper"] == {
        "path": "vector_math/paper.pdf",
        "commit": revision,
        "url": f"{repo}/blob/{revision}/vector_math/paper.pdf",
    }
    assert [command[1] for command in git_calls] == ["clone", "rev-parse", "ls-tree"]
    assert reads == [
        ("raw.githubusercontent.com", f"/example/judging-team/{revision}/WRITEUP.md"),
        ("raw.githubusercontent.com", f"/example/judging-team/{revision}/WRITEUP_ISOLATION.md"),
    ]


def test_announcements_are_public_to_read_and_organizer_only_to_change(service):
    client, _, database, challenge = service
    team = create_team(client)
    path = "/v1/announcement"
    message = "First line.\n\nSecond line."
    payload = {"message": message}
    assert client.get(path).json() == {"announcement": None}
    assert client.post(path, json=payload).status_code == 401
    assert client.post(path, json=payload, headers=auth(team["api_key"])).status_code == 403
    assert client.post(path, json={"message": "  "}, headers=auth(ADMIN)).status_code == 400
    assert client.post(path, json={"message": "x" * 2001}, headers=auth(ADMIN)).status_code == 400

    published = client.post(path, json=payload, headers=auth(ADMIN))
    assert published.status_code == 201
    assert published.json()["announcement"]["message"] == message
    with TestClient(create_app(challenge, database, ADMIN)) as reopened:
        public = reopened.get(path)
        assert public.json() == published.json()
        assert public.headers["cache-control"] == "no-store"

    assert client.delete(path, headers=auth(team["api_key"])).status_code == 403
    replacement = client.post(path, json=payload, headers=auth(ADMIN)).json()
    assert replacement["announcement"]["id"] != published.json()["announcement"]["id"]
    assert client.get(path).json() == replacement
    assert client.delete(path, headers=auth(ADMIN)).status_code == 204
    assert client.get(path).json() == {"announcement": None}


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
        == pytest.approx(96.573474)
    )
    path = f"/v1/teams/{team['id']}"
    dashboard = client.get(path + "/dashboard", headers=auth(team["api_key"])).json()
    private_score = 50.0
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
    client, clock, _, challenge = service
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
    single = {"demo-public-a": {}}
    partial = client.post(path, json=single, headers=headers)
    assert partial.status_code == 200
    assert partial.json() == {
        "public_score": 50.0,
        "public_student_scores": {"demo-public-a": 50.0},
    }
    mixed = single | {"demo-private-a": SUBMISSION["demo-private-a"]}
    assert client.post(path, json=mixed, headers=headers).json() == partial.json()
    assert client.post(path, json={"demo-private-a": {}}, headers=headers).status_code == 400
    assert (
        client.post(path, json=single | {"unknown-student": {}}, headers=headers).status_code == 400
    )
    assert client.post("/v1/submissions", json=single, headers=headers).status_code == 400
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
    assert client.post(path, json=single, headers=headers).json() == partial.json()
    assert client.post(path, json=public_predictions, headers=headers).json() == preview.json()
    assert client.get(dashboard, headers=headers).json() == after
    cooldown = post(client, team)
    assert cooldown.status_code == 429
    assert cooldown.headers["retry-after"] == "600"
    assert after["cooldown_seconds"] == 600
    clock[0] += 599
    almost_ready = post(client, team)
    assert almost_ready.status_code == 429
    assert almost_ready.headers["retry-after"] == "1"
    clock[0] += 1
    assert post(client, team).status_code == 201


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
        lambda payload: payload["demo-public-a"].update({"demo-teacher-b": {"mean": 1}}),
        lambda payload: payload["demo-public-a"].update({"demo-teacher-b": 1.01}),
        lambda payload: payload["demo-public-b"].update({"demo-teacher-a": 1.0}),
    ],
)
def test_invalid_submission_does_not_start_cooldown(service, change):
    client, _, _, _ = service
    team = create_team(client)
    payload = deepcopy(SUBMISSION)
    change(payload)
    assert post(client, team, payload).status_code == 400
    assert post(client, team).status_code == 201


def test_teacher_wide_shorthand_rewards_a_teacher_used_for_one_capability(service):
    client, _, _, _ = service
    team = create_team(client)
    payload = {student: {} for student in SUBMISSION}
    preview_path = "/v1/submissions?dry_run=true"

    def preview(body):
        response = client.post(preview_path, json=body, headers=auth(team["api_key"]))
        assert response.status_code == 200
        return response.json()["public_score"]

    student, teacher = "demo-public-a", "demo-teacher-b"
    assert preview(payload) == 50
    payload[student] = {teacher: 1.0}
    wide_score = preview(payload)
    assert wide_score > 50

    explicit = deepcopy(payload)
    explicit[student] = {capability: {teacher: 1.0} for capability in CAPABILITIES}
    assert preview(explicit) == wide_score
    payload[student].update(
        {capability: {teacher: 0} for capability in CAPABILITIES if capability != "math"}
    )
    assert preview(payload) > wide_score

    retry = {"Idempotency-Key": "same-shorthand"}
    assert post(client, team, explicit, **retry).status_code == 201
    assert post(client, team, explicit | {student: {teacher: 1}}, **retry).status_code == 200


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
    assert results[1 - won].headers["retry-after"] == "600"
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
    clock[0] += 599.5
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


@pytest.mark.parametrize(
    "version",
    ["conditional-brier-v1", "teacher-capability-brier-v2", "teacher-capability-brier-v3"],
)
def test_scoring_upgrade_regrades_saved_submissions_in_place(service, version):
    client, _, path, challenge = service
    team = create_team(client)
    retry = {"Idempotency-Key": "before-upgrade"}
    expected = post(client, team, **retry).json()["submission"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE challenge SET fingerprint = ?",
            (challenge.fingerprint(scoring_version=version),),
        )
        db.execute("UPDATE submissions SET public_score = 98, private_score = 99")
        record = db.execute("SELECT predictions, payload_sha256 FROM submissions").fetchone()

    grouped = Challenge.model_validate(
        challenge.model_dump() | {"families": {student: student for student in challenge.students}}
    )
    with TestClient(create_app(grouped, path, ADMIN)) as upgraded:
        response = post(upgraded, team, **retry)
        assert response.status_code == 200
        assert response.json()["submission"] == expected
        assert upgraded.get("/v1/challenge").json() == challenge.manifest() | {
            "capabilities": list(CAPABILITIES)
        }

    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT fingerprint FROM challenge").fetchone() == (
            grouped.fingerprint(),
        )
        assert (
            db.execute("SELECT predictions, payload_sha256 FROM submissions").fetchone() == record
        )


def test_repository_link_migrates_existing_team_and_respects_authorization(service):
    client, _, path, challenge = service
    team = create_team(client)
    other = create_team(client, "Other team")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE teams DROP COLUMN github_repo_url")

    endpoint = f"/v1/teams/{team['id']}/repository"
    url = "https://github.com/example/team-methods"
    body = {"github_repo_url": url}
    with TestClient(create_app(challenge, path, ADMIN)) as migrated:
        admin = auth(ADMIN)
        team_auth = auth(team["api_key"])
        assert (
            migrated.get("/v1/teams", headers=admin).json()["items"][0]["github_repo_url"] is None
        )
        assert migrated.put(endpoint, json=body).status_code == 401
        assert migrated.put(endpoint, headers=auth(other["api_key"]), json=body).status_code == 403
        assert migrated.put(endpoint, headers=team_auth, json=body).status_code == 403
        setup = f"/v1/teams/{team['id']}/repository-setup-key"
        assert migrated.get(setup, headers=team_auth).status_code == 403
        machine = auth(migrated.get(setup, headers=admin).json()["repository_setup_key"])
        assert (
            migrated.put(
                f"/v1/teams/{other['id']}/repository", headers=machine, json=body
            ).status_code
            == 401
        )
        for invalid_url in (
            "https://github.com.evil.test/example/team",
            "https://github.com/example/..",
            "https://github.com/example/team?token=abc",
        ):
            assert (
                migrated.put(
                    endpoint, headers=machine, json={"github_repo_url": invalid_url}
                ).status_code
                == 400
            )
        assert migrated.put(endpoint, headers=machine, json=body).json() == body
        assert (
            migrated.put(
                endpoint,
                headers=machine,
                json={"github_repo_url": "https://github.com/example/other"},
            ).status_code
            == 409
        )
        roster = migrated.get("/v1/teams", headers=admin).json()["items"]
        assert {row["id"]: row["github_repo_url"] for row in roster} == {
            team["id"]: url,
            other["id"]: None,
        }
        assert migrated.put(endpoint, headers=admin, json=body).status_code == 200


def test_node_registration_and_latest_telemetry(service):
    client, clock, _, _ = service
    admin = auth(ADMIN)
    keys = {"openrouter_api_keys": ["sk-or-v1-" + format(value, "064x") for value in range(1, 9)]}
    assert client.put("/v1/admin/preset-teams", json={}, headers=admin).status_code == 400
    assert client.get("/v1/admin/preset-teams", headers=admin).json()["items"] == []
    presets = client.put("/v1/admin/preset-teams", json=keys, headers=admin).json()["items"]
    assert len(presets) == 8 and presets[0]["name"] == "Team 01"
    assert all(team["openrouter_key_configured"] for team in presets)
    assert client.put("/v1/admin/preset-teams", json=keys, headers=admin).json()["items"] == presets
    team, other = presets[:2]
    dashboard = f"/v1/teams/{team['id']}/dashboard"
    detach = f"/v1/teams/{team['id']}/node"
    access = f"/v1/teams/{team['id']}/node-access"
    registration = {
        "name": "team01",
        "node_id": str(uuid4()),
        "ssh_host": "node.example.org",
        "ssh_port": 2222,
        "ssh_user": "team01",
        "ssh_password": "temporary-test-password",
    }
    metrics = f"/v1/nodes/{registration['node_id']}/metrics"
    member = auth(team["api_key"])
    assert client.get(dashboard, headers=member).json()["node"] is None
    assert client.get(access, headers=member).status_code == 404
    assert client.put(detach, json=registration, headers=member).status_code == 403
    assert client.put(detach, json=registration, headers=auth("wrong")).status_code == 401
    claimed = client.put(detach, json=registration, headers=admin)
    assert claimed.status_code == 200
    assert claimed.json()["team_id"] == team["id"]
    node_key = claimed.json()["node_key"]
    assert client.put(detach, json=registration, headers=admin).json() == claimed.json()
    assert (
        client.put(f"/v1/teams/{other['id']}/node", json=registration, headers=admin).status_code
        == 409
    )
    assert (
        client.put(detach, json=registration | {"node_id": str(uuid4())}, headers=admin).status_code
        == 409
    )
    ssh = client.get(access, headers=member)
    assert ssh.json() == {
        "command": "ssh -o PubkeyAuthentication=no -p 2222 team01@node.example.org",
        "password": "temporary-test-password",
        "expires_at": None,
    }
    assert ssh.headers["cache-control"] == "no-store"
    assert client.get(access, headers=auth(other["api_key"])).status_code == 404
    assert "temporary-test-password" not in client.get(dashboard, headers=member).text
    assert client.get(dashboard, headers=member).json()["node"]["status"] == "waiting"

    sample = {
        "cpu_percent": 25,
        "memory": {"used_bytes": 50, "total_bytes": 100},
        "storage": [
            {"label": "Root disk", "available_bytes": 55, "used_bytes": 40, "total_bytes": 100}
        ],
        "gpus": [
            {
                "index": 0,
                "name": "NVIDIA H100",
                "utilization_percent": 76,
                "memory": {"used_bytes": 40, "total_bytes": 80},
                "temperature_c": 59,
            }
        ],
    }
    agent = auth(node_key)
    assert client.put(metrics, json=sample, headers=member).status_code == 401
    assert client.get(dashboard, headers=agent).status_code == 401
    assert client.put(metrics, json=sample | {"cpu_percent": 101}, headers=agent).status_code == 400
    assert (
        client.put(
            metrics, json=sample | {"memory": {"used_bytes": 0, "total_bytes": 0}}, headers=agent
        ).status_code
        == 400
    )
    assert client.put(metrics, json=sample, headers=agent).status_code == 204
    assert client.get(dashboard, headers=auth(other["api_key"])).status_code == 404
    node = client.get(dashboard, headers=admin).json()["node"]
    assert node["status"] == "online" and node["metrics"] == sample
    assert node_key not in json.dumps(node)
    clock[0] += store.NODE_STALE_SECONDS
    assert client.get(dashboard, headers=member).json()["node"]["status"] == "stale"
    rotate = client.post(f"/v1/teams/{team['id']}/api-key/rotate", headers=member)
    assert rotate.status_code == 200
    member = auth(rotate.json()["api_key"])
    assert client.put(metrics, json=sample | {"cpu_percent": 73}, headers=agent).status_code == 204
    assert client.get(dashboard, headers=member).json()["node"]["metrics"]["cpu_percent"] == 73
    assert client.delete(detach, headers=member).status_code == 403
    assert client.delete(detach, headers=admin).status_code == 204
    expiry = datetime.fromtimestamp(clock[0] + 60, tz=UTC).isoformat()
    new_key = client.put(detach, json=registration | {"expires_at": expiry}, headers=admin).json()[
        "node_key"
    ]
    assert node_key != new_key
    assert client.put(metrics, json=sample, headers=agent).status_code == 401
    clock[0] += 60
    assert client.get(access, headers=member).status_code == 404
    assert client.delete(f"/v1/teams/{team['id']}", headers=admin).status_code == 204
    assert client.put(metrics, json=sample, headers=auth(new_key)).status_code == 401


def test_openrouter_usage_is_scoped_to_assigned_team(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MANAGEMENT_KEY", "synthetic-management-key")
    inference_key = "sk-or-v1-" + "a" * 64
    key_hash = hashlib.sha256(inference_key.encode()).hexdigest()
    called = []

    def provider(key, path, payload=None):
        if path == "/key":
            return {
                "is_management_key": key == "sk-or-v1-" + "b" * 64,
                "is_provisioning_key": False,
            }
        assert key == "synthetic-management-key"
        called.append(path)
        if path == f"/keys/{key_hash}":
            return {
                "hash": key_hash,
                "limit": 500,
                "limit_remaining": 465.25,
                "created_at": "2026-01-01T00:00:00Z",
            }
        assert path == "/analytics/query"
        assert payload["dimensions"] == ["model"]
        assert payload["filters"] == [{"field": "api_key_id", "operator": "eq", "value": key_hash}]
        assert all(value.endswith("Z") for value in payload["time_range"].values())
        return {
            "data": [
                {"model": "provider/example", "credits_usage": "31.10", "request_count": "25"}
            ],
            "metadata": {"truncated": False},
        }

    monkeypatch.setattr(openrouter, "fetch_data", provider)
    challenge = read_challenge(EXAMPLES / "challenge.synthetic.json")
    with TestClient(create_app(challenge, tmp_path / "organizer.db", ADMIN)) as client:
        other = create_team(client, "Other team")
        body = {"name": "Funded team", "openrouter_api_key": inference_key}
        assert (
            client.post("/v1/teams", headers=auth(ADMIN), json={"name": "Unfunded"}).status_code
            == 400
        )
        assert (
            client.post("/v1/teams", headers=auth(other["api_key"]), json=body).status_code == 403
        )
        assert (
            client.post(
                "/v1/teams",
                headers=auth(ADMIN),
                json={**body, "openrouter_api_key": "sk-or-v1-" + "b" * 64},
            ).status_code
            == 400
        )
        created = client.post("/v1/teams", headers=auth(ADMIN), json=body)
        assert created.status_code == 201 and inference_key not in created.text
        team = created.json()
        base = f"/v1/teams/{team['id']}"
        assignment = {"openrouter_api_key": inference_key}
        assert (
            client.put(
                base + "/openrouter-key", headers=auth(team["api_key"]), json=assignment
            ).status_code
            == 403
        )
        assert (
            client.put(
                f"/v1/teams/{other['id']}/openrouter-key", headers=auth(ADMIN), json=assignment
            ).status_code
            == 409
        )
        assert (
            client.get(base + "/openrouter-usage", headers=auth(other["api_key"])).status_code
            == 404
        )
        assert not called

        usage = client.get(base + "/openrouter-usage", headers=auth(team["api_key"])).json()[
            "usage"
        ]
        assert usage["budget_usd"] == 500
        assert usage["spent_usd"] == 34.75
        assert usage["remaining_usd"] == 465.25
        assert usage["models"] == [
            {"model": "provider/example", "spent_usd": 31.10, "requests": 25}
        ]
        assert key_hash not in json.dumps(usage)
        assert "openrouter_key_hash" not in client.get(base, headers=auth(team["api_key"])).json()
        assert inference_key not in client.get("/v1/teams", headers=auth(ADMIN)).text
        dashboard = client.get(base + "/dashboard", headers=auth(team["api_key"])).json()
        assert dashboard["team"]["openrouter_api_key"] == inference_key
        assert client.get(base + "/dashboard", headers=auth(other["api_key"])).status_code == 404
        assert (
            client.put(
                base + "/openrouter-key", headers=auth(ADMIN), json={"openrouter_api_key": None}
            ).status_code
            == 400
        )
        assert (
            client.get(base + "/dashboard", headers=auth(team["api_key"])).json()["team"][
                "openrouter_api_key"
            ]
            == inference_key
        )
        with closing(sqlite3.connect(tmp_path / "organizer.db")) as db, db:
            db.execute("UPDATE teams SET openrouter_api_key = NULL WHERE id = ?", (team["id"],))
        missing = client.get(base + "/openrouter-usage", headers=auth(team["api_key"]))
        assert (
            missing.status_code == 409
            and missing.json()["error"]["code"] == "missing_openrouter_key"
        )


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
    clock = [deadline - 15 * 60]
    monkeypatch.setenv("GENEALOGY_PUBLIC_CUTOFF", store.iso(deadline))
    app = create_app(challenge, tmp_path / "organizer.db", ADMIN, clock=lambda: clock[0])

    with TestClient(app) as client:
        team = create_team(client)
        other = create_team(client, "Other team")
        announced = {
            "submission_deadline": store.iso(deadline),
            "reduced_cooldown_from": store.iso(deadline - 10 * 60),
            "reduced_cooldown_seconds": 300,
            "last_minute_cooldown_from": store.iso(deadline - 60),
            "last_minute_cooldown_seconds": 2,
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
        clock[0] = deadline - 12 * 60
        assert post(client, other).status_code == 201
        clock[0] = deadline - 10 * 60 - 0.5
        retry_after(team, 1)
        clock[0] = deadline - 10 * 60
        assert post(client, team).status_code == 201
        retry_after(team, 300)
        retry_after(other, 180)
        clock[0] += 3 * 60
        assert post(client, other).status_code == 201
        retry_after(team, 120)
        clock[0] += 2 * 60
        assert post(client, team).status_code == 201

        clock[0] = deadline - 60 - 0.5
        retry_after(team, 1)
        clock[0] = deadline - 60
        assert post(client, team).status_code == 201
        retry_after(team, 2)
        clock[0] += 2
        assert post(client, team).status_code == 201

        clock[0] = deadline - 1
        last_before = post(client, other)
        assert last_before.status_code == 201
        assert last_before.json()["next_submission_at"] is None
        retry_after(other, 2)

        clock[0] = deadline
        first_in_grace = post(client, team)
        assert first_in_grace.status_code == 201
        assert first_in_grace.json()["next_submission_at"] is None
        retry_after(team, 2)
        retry_after(other, 1)
        clock[0] += 1
        assert post(client, other).status_code == 201
        retry_after(team, 1)
        clock[0] += 1
        second_in_grace = post(client, team)
        assert second_in_grace.status_code == 201
        assert (
            second_in_grace.json()["submission"]["id"] != first_in_grace.json()["submission"]["id"]
        )
        clock[0] = deadline + 59.9
        retry_key = {"Idempotency-Key": "last-accepted"}
        last = post(client, team, **retry_key)
        assert last.status_code == 201
        clock[0] = deadline + 60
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
