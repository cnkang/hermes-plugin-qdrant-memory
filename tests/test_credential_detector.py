"""Check classifier boundaries and content-free reasons using synthetic text."""

import base64

import pytest

from qdrant_memory.credential_detector import credential_reason

PEM_MARKER = "-----" + "BEGIN PRIVATE KEY-----"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("A local fixture has ghp_FixtureNotValid00000000000000001.", "structured_token"),
        ("The password is 'fixture-only word pair'.", "credential_assignment"),
        ("测试令牌：‘FixtureOnly#72mX’。", "credential_assignment"),
        ("Use https://fixture-user:Fixture%21Only7@sample.example.invalid.", "url_credentials"),
        (PEM_MARKER + "\nRklYVFVSRV9PTkxZX05PVF9BX1ZBTElEX0tFWQ==", "private_key"),
        ("Authorization: Basic dTp4", "authorization_header"),
        (
            "Authorization: Basic " + base64.b64encode("fixture:测试Only42".encode()).decode(),
            "authorization_header",
        ),
        ("Authorization: Basic Ong=", "authorization_header"),
        ("Authorization: Basic Og==", None),  # A colon with both fields empty.
        ("Authorization: Basic authentication is disabled.", None),
        ("Database password is 'X7!k'.", "credential_assignment"),
        ('Database password is "fixtureonly".', "credential_assignment"),
        ("Database password is `fixtureonly` for this test.", "credential_assignment"),
        ("Database password is fixtureonly.", "credential_assignment"),
        ("Database password is fixtureonly for this test.", "credential_assignment"),
        ("Database password was fixtureonly. Rotate it immediately.", "credential_assignment"),
        ("Database password is `generated` for this test.", "credential_assignment"),
        ("PASSWORD=generated", "credential_assignment"),
        ("PASSWORD=abc`FixtureOnly42", "credential_assignment"),
        ("API key is 'fixtureonly' for staging.", "credential_assignment"),
        ("`SERVICE_TOKEN=fixtureonly` is the test setting.", "credential_assignment"),
        ("SERVICE_TOKEN=fixtureonly", "credential_assignment"),
        ("SERVICE_TOKEN:fixtureonly", "credential_assignment"),
        ("The password is fixtureonly.", "credential_assignment"),
        ("Password: fixtureonly", "credential_assignment"),
        ("AWS_SECRET_ACCESS_KEY=" + "FixtureKey" * 4, "credential_assignment"),
        ("AWS_SECRET_ACCESS_KEY=" + "Fixture/1+" * 4, "credential_assignment"),
        ("AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY}", None),
        ("Secret key is AWS_SECRET_ACCESS_KEY.", None),
        ("Unlabelled identifier " + "FixtureKey" * 4, None),
        ("PASSWORD=${DATABASE_PASSWORD:-Fixture-Only-42}", "credential_assignment"),
        ('API key = os.getenv("KEY", "Fixture-Only-42")', "credential_assignment"),
        ('SERVICE_TOKEN = os.environ.get("SERVICE_TOKEN")', None),
        ("QDRANT_API_KEY=${QDRANT_API_KEY}", None),
        ("API key is QDRANT_API_KEY.", None),
        ('Password is "managed in Vault".', None),
        ("Secret is arn:aws:secretsmanager:us-east-1:000000000000:secret:synthetic/Cedar.", None),
        ("QDRANT_API_KEY: op://Team/Synthetic/api-key", None),
        ("Authorization: Bearer <YOUR_ACCESS_TOKEN>", None),
        ("Password: hash with Argon2id and retain no plaintext.", None),
        ("The password is generated randomly by the password manager.", None),
        ("The API key is configured through an environment variable.", None),
        ("The access token was provisioned during deployment.", None),
        ("API key is configured through environment variables.", None),
        ("Password: generated randomly by the password manager.", None),
        (
            "The password is generated randomly. SERVICE_TOKEN=fixtureonly",
            "credential_assignment",
        ),
        ("Never persist an API key, secret or password.", None),
        ("A marker alone is " + PEM_MARKER + ".", None),
    ],
)
def test_credential_detector_assigns_only_a_stable_reason(text, reason):
    """The caller receives a reason code without the matched literal."""
    assert credential_reason(text) == reason
