"""T-186: shell and root ``.env`` values with common secret names are masked, without putting
common text in the mask list (a value in it also makes backups, Studio sends and publishing
refuse content that holds it)."""

import pytest

from agent_dev.adapters import secrets
from agent_dev.domain.env_secret_names import maskable, secret_name, url_secrets


def nowhere(path):
    return False


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("GITHUB_TOKEN", "old"),
        ("OPENAI_API_KEY", "old"),
        ("AWS_SECRET_ACCESS_KEY", "old"),
        ("PGPASSWORD", "new"),
        ("DB_PASSWD", "new"),
        ("MYSQL_PWD", "new"),
        ("DB_PASSWORD2", "new"),
        ("DB_PASSWORDS", "new"),
        ("APIKEY", "new"),
        ("SIGNINGKEY", "new"),
        ("signingKey", "new"),
        ("TS_AUTHKEY", "new"),
        ("BASIC_AUTH", "new"),
        ("SESSION_COOKIE", "new"),
        ("CI_JOB_JWT_V2", "new"),
        ("GOOGLE_APPLICATION_CREDENTIALS", "new"),
        ("DOCKER_AUTH_CONFIG", "new"),
        ("BW_SESSION", "new"),
        ("OP_SESSION_my_team", "new"),
        ("NPM_CONFIG__AUTH", "new"),
        ("PWD", None),
        ("OLDPWD", None),
        ("SSH_AUTH_SOCK", None),
        ("TOKENIZERS_PARALLELISM", None),
        ("TIKTOKEN_ENCODING", None),
        ("GIT_AUTHOR_NAME", None),
        ("GIT_ASKPASS", None),
        ("AUTH_PROVIDER", None),
        ("AUTH_URL", None),
        ("AUTH0_DOMAIN", None),
        ("COOKIE_SAMESITE", None),
        ("PASS_THROUGH", None),
        ("JWT_ISSUER", None),
        ("GOTRUE_JWT_AUD", None),
        ("APIKEY_HEADER", None),
        ("DESKTOP_SESSION", None),
        ("DEVROSTER_VAULT", None),
        ("KEYCHAIN_PATH", None),
    ],
)
def test_which_names_hold_secrets(name, kind):
    assert secret_name(name) == kind


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        ("s3cr3t-Value-91", True),
        ("/8fJk2LmNpQrStUvWxYz0123456789abcdEFGH+==", True),  # base64 that starts with "/"
        ("short", False),
        ("4096", False),
        ("false", False),
        ("Postgres", False),
        ("cram-md5", False),
        ("http://localhost:3000", False),
        ("/app/keys/sa.json", False),  # a path that is not on this computer
        ("~/.aws/credentials", False),
        ("C:\\keys\\sa.json", False),
    ],
)
def test_which_values_found_by_the_wider_rule_are_masked(value, kept):
    assert maskable(value, nowhere) is kept


def test_a_path_that_exists_is_not_masked(tmp_path):
    folder = tmp_path / "Secret Keys"  # a space: not read as a path by its letters
    folder.mkdir()
    assert not maskable(str(folder), lambda path: path == str(folder))


@pytest.mark.parametrize(
    ("value", "found"),
    [
        ("postgres://app:Kq9-zT7xLm@db.internal:5432/main", {"Kq9-zT7xLm"}),
        ("postgres://app:p%40ss%2Fw0rd99@db/main", {"p%40ss%2Fw0rd99", "p@ss/w0rd99"}),
        ("redis://u:Pw4@x!Zq77@cache:6379", {"Pw4@x!Zq77"}),  # an unencoded "@": the last one ends it
        ("redis://a:Xk82mmQ1@h1,redis://b:Yt73nnR2@h2", {"Xk82mmQ1", "Yt73nnR2"}),
        ("amqp://a:Xk82mmQ1@h1;amqp://b:Yt73nnR2@h2", {"Xk82mmQ1", "Yt73nnR2"}),
        ("postgres://postgres:postgres@localhost/db", set()),
        ("mysql://appuser1:appuser1@db/x", set()),  # the user name again: not a secret
        ("smtp://u:Pq8xLm2z@h1,ops@h2", {"Pq8xLm2z"}),  # "," ends the first authority
        ("mysql://root:password@localhost/db", set()),
        ("https://ghp0123456789abcdefABCD@github.com/o/r", {"ghp0123456789abcdefABCD"}),
        ("https://abc0123456789defABCDE1:x-oauth-basic@github.com/o/r", {"abc0123456789defABCDE1"}),
        ("https://user@example.com/x", set()),  # a short user name: not a token
        ("https://example.com/x?y=1", set()),
    ],
)
def test_address_passwords(value, found):
    assert url_secrets(value, nowhere) == found


def test_the_shell_and_the_root_env_file_mask_wider_names_and_address_passwords(tmp_path, monkeypatch):
    monkeypatch.setenv("PGPASSWORD", "shell-pg-Secret-1")
    monkeypatch.setenv("SERVICE_DSN", "postgres://svc:Shell7Pw-x@db/main")
    monkeypatch.setenv("APP_SECRET_KEY", "abc")  # the old rule: masked whatever it is, as before
    (tmp_path / ".env").write_text(
        "export DB_PASSWD=dotenv-Passwd-2\n"
        "MYSQL_PWD='quoted-Pwd-3'\n"
        "CACHE_URL=redis://u:Dot8env-Pw@cache\n",
        encoding="utf-8",
    )
    values = set(secrets._plain(tmp_path))
    assert {"shell-pg-Secret-1", "Shell7Pw-x", "abc", "dotenv-Passwd-2", "quoted-Pwd-3", "Dot8env-Pw"} <= values


def test_common_text_never_reaches_the_mask_list(tmp_path, monkeypatch):
    """Each of these would hide common words everywhere and make backups and sends refuse."""
    for name, value in {
        "AUTH_PROVIDER": "github",
        "COOKIE_SAMESITE": "strict",
        "AUTH_URL": "http://localhost:3000",
        "TOKENIZERS_PARALLELISM": "false",
        "TIKTOKEN_ENCODING": "cl100k_base",
        "APIKEY_HEADER": "X-API-KEY",
        "GOTRUE_JWT_AUD": "authenticated",
        "SMTP_AUTH": "cram-md5",
        "MAX_TOKENS": "4096",
        "DATABASE_URL": "postgres://postgres:postgres@localhost:5432/app",
        "GOOGLE_APPLICATION_CREDENTIALS": "/app/keys/sa.json",
        "PWD": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    values = set(secrets._plain(tmp_path))
    for common in ("github", "strict", "http://localhost:3000", "false", "cl100k_base", "X-API-KEY",
                   "authenticated", "cram-md5", "4096", "postgres", "/app/keys/sa.json"):  # fmt: skip
        assert common not in values
    assert str(tmp_path) not in values  # PWD: the shell's own folder
