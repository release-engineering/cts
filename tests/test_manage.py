# -*- coding: utf-8 -*-
# Copyright (c) 2026  Red Hat, Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import contextvars
import json
import logging
import sys
from pathlib import Path
from typing import Iterator
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

import cts.manage as manage
from cts import create_app
from cts.extensions import db
from cts.models import User


def _invoke_cli_isolated(*args: str):
    """Run ``manage.cli`` in a clean ContextVar scope so conftest's pushed
    app context does not bypass FlaskGroup's ``create_app`` hook."""
    runner = CliRunner()
    return contextvars.Context().run(runner.invoke, manage.cli, list(args))


@pytest.fixture
def prod_config_without_ldap_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Create a ProdConfiguration file matching production where LDAP simple
    bind has no password injected (the RHELCMP-15574 CronJob scenario)."""
    db_path = tmp_path / "cts.db"
    config_file = tmp_path / "config.py"
    config_file.write_text(
        "class ProdConfiguration:\n"
        f'    SQLALCHEMY_DATABASE_URI = "sqlite:///{db_path}"\n'
        "    SQLALCHEMY_TRACK_MODIFICATIONS = False\n"
        '    AUTH_BACKEND = "oidc_or_kerberos"\n'
        '    AUTH_LDAP_SERVER = "ldaps://ldap.example.com"\n'
        '    AUTH_LDAP_GROUPS = [("ou=groups,dc=example,dc=com", "memberUid={}")]\n'
        '    AUTH_LDAP_BIND_MECHANISM = "simple"\n'
        '    AUTH_LDAP_BIND_DN = "uid=cts,cn=users,dc=example,dc=com"\n'
        '    AUTH_LDAP_BIND_PASSWORD = ""\n'
        '    LOG_BACKEND = "console"\n'
        '    LOG_LEVEL = "info"\n',
        encoding="utf-8",
    )

    prev_log_level = logging.getLogger().level
    monkeypatch.setenv("CTS_CONFIG_FILE", str(config_file))
    monkeypatch.delenv("CTS_DEVELOPER_ENV", raising=False)
    monkeypatch.delenv("CTS_CONFIG_SECTION", raising=False)
    monkeypatch.delenv("FLASK_RUN_FROM_CLI", raising=False)
    monkeypatch.setattr("cts.config._is_pytest", lambda: False)

    bootstrap_app = create_app(config_section="ProdConfiguration", enable_auth=False)
    with bootstrap_app.app_context():
        db.create_all()

    try:
        yield config_file
    finally:
        logging.getLogger().setLevel(prev_log_level)
        sys.modules.pop("cts_runtime_config", None)


def test_prod_config_fails_with_auth_enabled_and_is_fail_closed_without_auth(
    prod_config_without_ldap_password: Path,
) -> None:
    """Reproduce RHELCMP-15574: web startup validates LDAP credentials, while
    enable_auth=False loads ProdConfiguration cleanly and rejects HTTP auth."""
    with pytest.raises(ValueError, match="Invalid configuration for kerberos"):
        create_app(config_section="ProdConfiguration")

    cli_app = create_app(config_section="ProdConfiguration", enable_auth=False)
    assert cli_app.config["AUTH_BACKEND"] == "oidc_or_kerberos"
    assert cli_app.config["LOGIN_DISABLED"] is False

    # Fail-closed end-to-end: an isolated LoginManager with no request loader
    # must reject @login_required endpoints with 401 rather than inheriting
    # callbacks from another app in the process.
    response = cli_app.test_client().post("/api/1/tags/", json={"name": "test"})
    assert response.status_code == 401


def test_enable_auth_false_is_fail_closed_even_for_noauth_config() -> None:
    """enable_auth=False enforces LOGIN_DISABLED=False even when AUTH_BACKEND='noauth'."""
    cli_app = create_app(config_section="DevConfiguration", enable_auth=False)
    assert cli_app.config["LOGIN_DISABLED"] is False

    response = cli_app.test_client().post("/api/1/tags/", json={"name": "test"})
    assert response.status_code == 401


def test_builtin_run_command_is_disabled() -> None:
    """Flask's built-in `run` command is removed so HTTP is served only via `runssl`."""
    assert "run" not in manage.cli.commands


def test_check_stale_requests_runs_without_ldap_bind_password(
    prod_config_without_ldap_password: Path,
) -> None:
    """cts-manager check-stale-requests succeeds under ProdConfiguration without
    LDAP bind credentials and creates the SYSTEM user."""
    result = _invoke_cli_isolated("check-stale-requests", "--timeout", "6")

    assert result.exit_code == 0, result.output

    verify_app = create_app(config_section="ProdConfiguration", enable_auth=False)
    with verify_app.app_context():
        assert User.find_user_by_name(username="SYSTEM") is not None


def test_db_command_runs_without_ldap_bind_password(
    prod_config_without_ldap_password: Path,
) -> None:
    """cts-manager db commands (e.g. db upgrade initContainer) run without LDAP creds."""
    result = _invoke_cli_isolated("db", "stamp", "head")

    assert result.exit_code == 0, result.output

    verify_app = create_app(config_section="ProdConfiguration", enable_auth=False)
    with verify_app.app_context():
        version = db.session.execute("SELECT version_num FROM alembic_version").scalar()
        assert version is not None


def test_openapispec_runs_without_ldap_bind_password(
    prod_config_without_ldap_password: Path,
) -> None:
    """cts-manager openapispec dumps valid OpenAPI JSON without LDAP credentials."""
    result = _invoke_cli_isolated("openapispec")

    assert result.exit_code == 0, result.output
    spec = json.loads(result.stdout)
    assert spec["openapi"] == "3.0.2"
    assert "paths" in spec


def test_runssl_builds_web_app_once_with_auth_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cts-manager runssl does not build a throwaway CLI app and enables auth."""
    monkeypatch.delenv("CTS_CONFIG_SECTION", raising=False)
    monkeypatch.setenv("CTS_DEVELOPER_ENV", "1")
    fake_app = MagicMock(config={"SSL_ENABLED": False})

    with (
        patch("cts.manage.create_app", return_value=fake_app) as mock_create_app,
        patch("cts.manage.run_simple") as mock_run_simple,
    ):
        result = _invoke_cli_isolated("runssl", "-h", "127.0.0.1", "-p", "5005")

    assert result.exit_code == 0, result.output
    mock_create_app.assert_called_once_with(config_section="DevConfiguration")
    mock_run_simple.assert_called_once_with(
        "127.0.0.1", 5005, fake_app, use_debugger=False, ssl_context=None
    )
