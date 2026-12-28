# -*- coding: utf-8 -*-
# Copyright (c) 2017  Red Hat, Inc.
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
#
# Written by Chenxiong Qi <cqi@redhat.com>


import flask
import ldap
import unittest

from unittest.mock import patch, Mock

import cts.auth

from werkzeug.exceptions import Unauthorized
from cts.auth import _validate_kerberos_config
from cts.auth import init_auth
from cts.auth import load_krb_user_from_request
from cts.auth import load_openidc_user
from cts.auth import query_ldap_groups
from cts.auth import require_scopes
from cts.auth import load_krb_or_ssl_user_from_request
from cts.auth import load_ssl_user_from_request
from cts.auth import load_anonymous_user
from cts.errors import Forbidden
from cts import app, create_app, db
from cts.models import User
from utils import ModelsBaseTest


class TestLoadSSLUserFromRequest(ModelsBaseTest):
    def setUp(self):
        super(TestLoadSSLUserFromRequest, self).setUp()

        self.user = User(username="CN=tester1,L=prod,DC=example,DC=com")
        db.session.add(self.user)
        db.session.commit()

    def test_create_new_user(self):
        environ_base = {
            "SSL_CLIENT_VERIFY": "SUCCESS",
            "SSL_CLIENT_S_DN": "CN=client,L=prod,DC=example,DC=com",
        }

        with app.test_request_context(environ_base=environ_base):
            load_ssl_user_from_request(flask.request)

            expected_user = db.session.query(User).filter(
                User.username == "CN=client,L=prod,DC=example,DC=com"
            )[0]

            self.assertEqual(expected_user.id, flask.g.user.id)
            self.assertEqual(expected_user.username, flask.g.user.username)

            # Ensure user's groups are set to empty list
            self.assertEqual(0, len(flask.g.groups))

    def test_return_existing_user(self):
        environ_base = {
            "SSL_CLIENT_VERIFY": "SUCCESS",
            "SSL_CLIENT_S_DN": self.user.username,
        }

        with app.test_request_context(environ_base=environ_base):
            load_ssl_user_from_request(flask.request)

            self.assertEqual(self.user.id, flask.g.user.id)
            self.assertEqual(self.user.username, flask.g.user.username)

            # Ensure user's groups are set to empty list
            self.assertEqual(0, len(flask.g.groups))

    def test_401_if_ssl_client_verify_not_success(self):
        environ_base = {
            "SSL_CLIENT_VERIFY": "GENEROUS",
            "SSL_CLIENT_S_DN": self.user.username,
        }

        with app.test_request_context(environ_base=environ_base, method="POST"):
            with self.assertRaises(Unauthorized) as ctx:
                load_ssl_user_from_request(flask.request)
            self.assertIn("Cannot verify client: GENEROUS", ctx.exception.description)

    def test_401_if_cn_not_set(self):
        environ_base = {
            "SSL_CLIENT_VERIFY": "SUCCESS",
        }

        with app.test_request_context(environ_base=environ_base):
            with self.assertRaises(Unauthorized) as ctx:
                load_ssl_user_from_request(flask.request)
            self.assertIn(
                "Unable to get user information (DN) from client certificate",
                ctx.exception.description,
            )


class TestLoadKrbOrSSLUserFromRequest(unittest.TestCase):
    @patch("cts.auth.load_ssl_user_from_request")
    @patch("cts.auth.load_krb_user_from_request")
    def test_load_krb_or_ssl_user_from_request_remote_user(
        self, load_krb_user, load_ssl_user
    ):
        load_krb_user.return_value = "krb_user"
        load_ssl_user.return_value = "ssl_user"

        environ_base = {"REMOTE_USER": "newuser@EXAMPLE.COM"}

        with app.test_request_context(environ_base=environ_base):
            user = load_krb_or_ssl_user_from_request(flask.request)
            self.assertEqual(user, "krb_user")

    @patch("cts.auth.load_ssl_user_from_request")
    @patch("cts.auth.load_krb_user_from_request")
    def test_load_krb_or_ssl_user_from_request_ssl_client(
        self, load_krb_user, load_ssl_user
    ):
        load_krb_user.return_value = "krb_user"
        load_ssl_user.return_value = "ssl_user"

        environ_base = {
            "SSL_CLIENT_VERIFY": "SUCCESS",
            "SSL_CLIENT_S_DN": "ssl_user",
        }

        with app.test_request_context(environ_base=environ_base):
            user = load_krb_or_ssl_user_from_request(flask.request)
            self.assertEqual(user, "ssl_user")


class TestLoadKrbUserFromRequest(ModelsBaseTest):
    def setUp(self):
        super(TestLoadKrbUserFromRequest, self).setUp()

        self.user = User(username="tester1")
        db.session.add(self.user)
        db.session.commit()

    @patch("cts.auth.query_ldap_groups")
    def test_create_new_user(self, query_ldap_groups):
        query_ldap_groups.return_value = ["devel", "admins"]

        environ_base = {"REMOTE_USER": "newuser@EXAMPLE.COM"}

        with app.test_request_context(environ_base=environ_base):
            load_krb_user_from_request(flask.request)

            expected_user = db.session.query(User).filter(User.username == "newuser")[0]

            self.assertEqual(expected_user.id, flask.g.user.id)
            self.assertEqual(expected_user.username, flask.g.user.username)

            # Ensure user's groups are created
            self.assertEqual(2, len(flask.g.groups))
            self.assertEqual(["admins", "devel"], sorted(flask.g.groups))

    @patch("cts.auth.query_ldap_groups")
    def test_return_existing_user(self, query_ldap_groups):
        query_ldap_groups.return_value = ["devel", "admins"]
        original_users_count = db.session.query(User.id).count()

        environ_base = {"REMOTE_USER": "{0}@EXAMPLE.COM".format(self.user.username)}

        with app.test_request_context(environ_base=environ_base):
            load_krb_user_from_request(flask.request)

            self.assertEqual(original_users_count, db.session.query(User.id).count())
            self.assertEqual(self.user.id, flask.g.user.id)
            self.assertEqual(self.user.username, flask.g.user.username)
            self.assertEqual(["admins", "devel"], sorted(flask.g.groups))

    def test_401_if_remote_user_not_present(self):
        with app.test_request_context(method="POST"):
            with self.assertRaises(Unauthorized) as ctx:
                load_krb_user_from_request(flask.request)
            self.assertIn(
                "REMOTE_USER is not present in request.", ctx.exception.description
            )


class TestLoadOpenIDCUserFromRequest(ModelsBaseTest):
    def setUp(self):
        super(TestLoadOpenIDCUserFromRequest, self).setUp()

        self.user = User(username="tester1")
        db.session.add(self.user)
        db.session.commit()

    @patch("cts.auth.requests.get")
    def test_create_new_user(self, get):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "groups": ["tester", "admin"],
            "name": "new_user",
        }

        environ_base = {
            "REMOTE_USER": "new_user",
            "OIDC_access_token": "39283",
            "OIDC_CLAIM_iss": "https://iddev.fedorainfracloud.org/openidc/",
            "OIDC_CLAIM_scope": "openid https://id.fedoraproject.org/scope/groups "
            "https://pagure.io/cts/new-compose "
            "https://pagure.io/cts/renew-compose "
            "https://pagure.io/cts/delete-compose",
        }

        with app.test_request_context(environ_base=environ_base):
            load_openidc_user(flask.request)

            new_user = db.session.query(User).filter(User.username == "new_user")[0]

            self.assertEqual(new_user, flask.g.user)
            self.assertEqual("new_user", flask.g.user.username)
            self.assertEqual(sorted(["admin", "tester"]), sorted(flask.g.groups))

    @patch("cts.auth.query_ldap_groups")
    @patch("cts.auth.requests.get")
    def test_return_existing_user(self, get, mock_query_ldap_groups):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "groups": ["testers", "admins"],
            "name": self.user.username,
        }
        mock_query_ldap_groups.return_value = ["othergroup"]

        environ_base = {
            "REMOTE_USER": self.user.username,
            "OIDC_access_token": "39283",
            "OIDC_CLAIM_iss": "https://iddev.fedorainfracloud.org/openidc/",
            "OIDC_CLAIM_scope": "openid https://id.fedoraproject.org/scope/groups "
            "https://pagure.io/cts/new-compose "
            "https://pagure.io/cts/renew-compose "
            "https://pagure.io/cts/delete-compose",
        }

        with app.test_request_context(environ_base=environ_base):
            original_users_count = db.session.query(User.id).count()

            load_openidc_user(flask.request)

            users_count = db.session.query(User.id).count()
            self.assertEqual(original_users_count, users_count)

            # Ensure existing user is set in g
            self.assertEqual(self.user.id, flask.g.user.id)
            self.assertEqual(
                ["admins", "othergroup", "testers"], sorted(flask.g.groups)
            )

    @patch("cts.auth.requests.get")
    def test_user_info_failure(self, get):
        # If the user_info endpoint errors out, we continue to authenticate
        # based only on the user (which we have from the token), ignoring groups.
        get.return_value.status_code = 400

        environ_base = {
            "REMOTE_USER": self.user.username,
            "OIDC_access_token": "39283",
            "OIDC_CLAIM_iss": "https://iddev.fedorainfracloud.org/openidc/",
            "OIDC_CLAIM_scope": "openid https://id.fedoraproject.org/scope/groups "
            "https://pagure.io/cts/new-compose "
            "https://pagure.io/cts/renew-compose "
            "https://pagure.io/cts/delete-compose",
        }

        with app.test_request_context(environ_base=environ_base):
            load_openidc_user(flask.request)

            self.assertEqual(self.user.id, flask.g.user.id)
            self.assertEqual([], sorted(flask.g.groups))

    def test_401_if_remote_user_not_present(self):
        environ_base = {
            # Missing REMOTE_USER here
            "OIDC_access_token": "39283",
            "OIDC_CLAIM_iss": "https://iddev.fedorainfracloud.org/openidc/",
            "OIDC_CLAIM_scope": "openid https://id.fedoraproject.org/scope/groups",
        }
        with app.test_request_context(environ_base=environ_base, method="POST"):
            self.assertRaises(Unauthorized, load_openidc_user, flask.request)

    def test_401_if_access_token_not_present(self):
        environ_base = {
            "REMOTE_USER": "tester1",
            # Missing OIDC_access_token here
            "OIDC_CLAIM_iss": "https://iddev.fedorainfracloud.org/openidc/",
            "OIDC_CLAIM_scope": "openid https://id.fedoraproject.org/scope/groups",
        }
        with app.test_request_context(environ_base=environ_base):
            self.assertRaises(Unauthorized, load_openidc_user, flask.request)

    def test_401_if_scope_not_present(self):
        environ_base = {
            "REMOTE_USER": "tester1",
            "OIDC_access_token": "39283",
            "OIDC_CLAIM_iss": "https://iddev.fedorainfracloud.org/openidc/",
            # Missing OIDC_CLAIM_scope here
        }
        with app.test_request_context(environ_base=environ_base):
            self.assertRaises(Unauthorized, load_openidc_user, flask.request)

    def test_401_if_required_scope_not_present_in_token_scope(self):
        environ_base = {
            "REMOTE_USER": "new_user",
            "OIDC_access_token": "39283",
            "OIDC_CLAIM_iss": "https://iddev.fedorainfracloud.org/openidc/",
            "OIDC_CLAIM_scope": "openid https://id.fedoraproject.org/scope/groups",
        }

        with patch.dict(app.config, {"AUTH_OPENIDC_REQUIRED_SCOPES": ["new-compose"]}):
            with app.test_request_context(environ_base=environ_base):
                with self.assertRaises(Unauthorized) as ctx:
                    load_openidc_user(flask.request)
                self.assertIn(
                    "Required OIDC scope new-compose not present.",
                    ctx.exception.description,
                )


class TestQueryLdapGroups(unittest.TestCase):
    """Test auth.query_ldap_groups"""

    def setUp(self):
        self._ctx = app.app_context()
        self._ctx.push()

    def tearDown(self):
        self._ctx.pop()

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_GROUPS": [
                ("ou=Groups,dc=example,dc=com", "memberUid={}"),
                (
                    "ou=adhoc,ou=managedGroups,dc=example,dc=com",
                    "uniqueMember=uid={},ou=users,dc=example,dc=com",
                ),
            ],
            "AUTH_LDAP_BIND_MECHANISM": "none",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_get_groups(self, initialize):
        initialize.return_value.search_s.side_effect = [
            [
                (
                    "cn=ctsdev,ou=Groups,dc=example,dc=com",
                    {"cn": [b"ctsdev"]},
                ),
                (
                    "cn=devel,ou=Groups,dc=example,dc=com",
                    {"cn": [b"devel"]},
                ),
            ],
            [
                (
                    "cn=ctsadmin,ou=adhoc,ou=managedGroups,dc=example,dc=com",
                    {"cn": [b"ctsadmin"]},
                )
            ],
        ]

        groups = query_ldap_groups("me")
        self.assertEqual(sorted(["ctsdev", "devel", "ctsadmin"]), sorted(groups))
        initialize.return_value.unbind_s.assert_called_once_with()

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_GROUPS": [
                ("ou=Groups,dc=example,dc=com", "memberUid={}"),
            ],
            "AUTH_LDAP_BIND_MECHANISM": "gssapi",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_get_groups_with_gssapi_bind(self, initialize):
        initialize.return_value.search_s.return_value = [
            ("cn=devel,ou=Groups,dc=example,dc=com", {"cn": [b"devel"]}),
        ]

        groups = query_ldap_groups("me")
        self.assertEqual(["devel"], groups)
        initialize.return_value.sasl_gssapi_bind_s.assert_called_once_with()

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_GROUPS": [
                ("ou=Groups,dc=example,dc=com", "memberUid={}"),
            ],
            "AUTH_LDAP_BIND_PASSWORD": "secret",
            "AUTH_LDAP_BIND_DN": "cn=svc,dc=example,dc=com",
            "AUTH_LDAP_BIND_MECHANISM": "simple",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_get_groups_with_simple_bind(self, initialize):
        initialize.return_value.search_s.return_value = [
            ("cn=devel,ou=Groups,dc=example,dc=com", {"cn": [b"devel"]}),
        ]

        groups = query_ldap_groups("me")
        self.assertEqual(["devel"], groups)
        initialize.return_value.simple_bind_s.assert_called_once_with(
            "cn=svc,dc=example,dc=com",
            "secret",
        )

    @patch.dict(app.config, {"AUTH_LDAP_BIND_MECHANISM": "gssapi"})
    @patch("cts.auth.ldap.initialize")
    def test_ldap_error_with_unexpected_args_is_logged(self, initialize):
        initialize.return_value.sasl_gssapi_bind_s.side_effect = ldap.LDAPError(
            "bind failed"
        )

        groups = query_ldap_groups("me")
        self.assertEqual([], groups)
        initialize.return_value.unbind_s.assert_called_once_with()

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_GROUPS": [("ou=Groups,dc=example,dc=com", "memberUid={}")],
            "AUTH_LDAP_BIND_MECHANISM": "none",
            "AUTH_LDAP_TIMEOUT": 30,
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_timeout_is_configured(self, initialize):
        initialize.return_value.search_s.return_value = []

        query_ldap_groups("me")

        set_option_calls = [
            args for args, _ in initialize.return_value.set_option.call_args_list
        ]
        self.assertIn((ldap.OPT_NETWORK_TIMEOUT, 30), set_option_calls)
        self.assertIn((ldap.OPT_TIMEOUT, 30), set_option_calls)
        self.assertIn((ldap.OPT_TIMELIMIT, 30), set_option_calls)

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_SERVER": "ldap://a.example.com ldap://b.example.com",
            "AUTH_LDAP_GROUPS": [("ou=Groups,dc=example,dc=com", "memberUid={}")],
            "AUTH_LDAP_BIND_MECHANISM": "none",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_failover_to_next_server_on_error(self, initialize):
        """First server raises LDAPError; second succeeds; groups from second."""
        first_client = Mock()
        first_client.search_s.side_effect = ldap.LDAPError(
            {"desc": "Can't contact LDAP server", "info": "Connection timed out"}
        )
        second_client = Mock()
        second_client.search_s.return_value = [
            ("cn=devel,ou=Groups,dc=example,dc=com", {"cn": [b"devel"]}),
        ]
        initialize.side_effect = [first_client, second_client]

        groups = query_ldap_groups("me")

        self.assertEqual(["devel"], groups)
        initialize.assert_any_call("ldap://a.example.com")
        initialize.assert_any_call("ldap://b.example.com")
        first_client.unbind_s.assert_called_once_with()
        second_client.unbind_s.assert_called_once_with()

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_SERVER": "ldap://a.example.com ldap://b.example.com",
            "AUTH_LDAP_GROUPS": [("ou=Groups,dc=example,dc=com", "memberUid={}")],
            "AUTH_LDAP_BIND_MECHANISM": "none",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_returns_empty_list_when_all_servers_fail(self, initialize):
        """All servers raise LDAPError; returns [] and unbind attempted for each."""
        first_client = Mock()
        first_client.search_s.side_effect = ldap.LDAPError(
            {"desc": "Can't contact LDAP server", "info": "Connection timed out"}
        )
        second_client = Mock()
        second_client.search_s.side_effect = ldap.LDAPError(
            {"desc": "Can't contact LDAP server", "info": "Connection timed out"}
        )
        initialize.side_effect = [first_client, second_client]

        groups = query_ldap_groups("me")

        self.assertEqual([], groups)
        first_client.unbind_s.assert_called_once_with()
        second_client.unbind_s.assert_called_once_with()

    def test_ldap_error_description_includes_info_field(self):
        """_ldap_error_description joins desc and info fields with ': '."""
        from cts.auth import _ldap_error_description

        error = ldap.LDAPError(
            {"desc": "Can't contact LDAP server", "info": "Connection timed out"}
        )
        self.assertEqual(
            "Can't contact LDAP server: Connection timed out",
            _ldap_error_description(error),
        )

    def test_ldap_error_description_no_args_falls_back_to_class_name(self):
        """LDAPError with no args produces class name, not empty string."""
        from cts.auth import _ldap_error_description

        # LDAPError subclasses like ldap.TIMEOUT are raised by the C library
        # with no arguments, making str(err) an empty string. The fallback
        # must use the class name so the log line is never silently blank.
        error = ldap.LDAPError()
        self.assertEqual("LDAPError", _ldap_error_description(error))

    def test_ldap_error_description_timeout_falls_back_to_class_name(self):
        """ldap.TIMEOUT with no args produces 'TIMEOUT', not empty string."""
        from cts.auth import _ldap_error_description

        # ldap.TIMEOUT is the most common real-world case: the C library
        # raises it with empty args when OPT_TIMEOUT fires.
        error = ldap.TIMEOUT()
        self.assertEqual("TIMEOUT", _ldap_error_description(error))

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_GROUPS": [("ou=Groups,dc=example,dc=com", "memberUid={}")],
            "AUTH_LDAP_BIND_MECHANISM": "none",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_uid_is_escaped_in_filter(self, initialize):
        """Special characters in uid are escaped before use in LDAP filter."""
        initialize.return_value.search_s.return_value = []

        query_ldap_groups("user(1)")

        filterstr = initialize.return_value.search_s.call_args.kwargs["filterstr"]
        self.assertIn("user\\281\\29", filterstr)
        self.assertNotIn("user(1)", filterstr)

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_SERVER": "ldap://a.example.com ldap://b.example.com",
            "AUTH_LDAP_GROUPS": [("ou=Groups,dc=example,dc=com", "memberUid={}")],
            "AUTH_LDAP_BIND_MECHANISM": "none",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_non_retryable_error_stops_server_loop(self, initialize):
        """Non-retryable errors (e.g. INVALID_CREDENTIALS) stop the loop immediately."""
        first_client = Mock()
        first_client.search_s.side_effect = ldap.INVALID_CREDENTIALS(
            {"desc": "Invalid credentials"}
        )
        second_client = Mock()
        initialize.side_effect = [first_client, second_client]

        groups = query_ldap_groups("me")

        self.assertEqual([], groups)
        # Second server must never be contacted.
        second_client.search_s.assert_not_called()
        first_client.unbind_s.assert_called_once_with()

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_SERVER": "ldap://a.example.com ldap://b.example.com",
            "AUTH_LDAP_GROUPS": [("ou=Groups,dc=example,dc=com", "memberUid={}")],
            "AUTH_LDAP_BIND_MECHANISM": "simple",
            "AUTH_LDAP_BIND_DN": "cn=svc,dc=example,dc=com",
            "AUTH_LDAP_BIND_PASSWORD": "wrong",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_invalid_credentials_on_bind_stops_loop(self, initialize):
        """INVALID_CREDENTIALS raised during bind stops the loop immediately."""
        first_client = Mock()
        first_client.simple_bind_s.side_effect = ldap.INVALID_CREDENTIALS(
            {"desc": "Invalid credentials"}
        )
        second_client = Mock()
        initialize.side_effect = [first_client, second_client]

        groups = query_ldap_groups("me")

        self.assertEqual([], groups)
        second_client.simple_bind_s.assert_not_called()
        first_client.unbind_s.assert_called_once_with()

    @patch.dict(
        app.config,
        {
            "AUTH_LDAP_SERVER": "ldap://a.example.com ldap://b.example.com",
            "AUTH_LDAP_GROUPS": [("ou=BadBase,dc=example,dc=com", "memberUid={}")],
            "AUTH_LDAP_BIND_MECHANISM": "none",
        },
    )
    @patch("cts.auth.ldap.initialize")
    def test_no_such_object_stops_loop(self, initialize):
        """NO_SUCH_OBJECT (bad base DN) stops the loop immediately."""
        first_client = Mock()
        first_client.search_s.side_effect = ldap.NO_SUCH_OBJECT(
            {"desc": "No such object"}
        )
        second_client = Mock()
        initialize.side_effect = [first_client, second_client]

        groups = query_ldap_groups("me")

        self.assertEqual([], groups)
        second_client.search_s.assert_not_called()
        first_client.unbind_s.assert_called_once_with()


class TestInitAuth(unittest.TestCase):
    """Test init_auth"""

    def setUp(self):
        self.login_manager = Mock()

    def test_select_kerberos_auth_backend(self):
        init_auth(self.login_manager, "kerberos", app.config)
        self.login_manager.request_loader.assert_called_once_with(
            load_krb_user_from_request
        )

    def test_select_openidc_auth_backend(self):
        init_auth(self.login_manager, "openidc", app.config)
        self.login_manager.request_loader.assert_called_once_with(load_openidc_user)

    def test_select_ssl_auth_backend(self):
        init_auth(self.login_manager, "ssl", app.config)
        self.login_manager.request_loader.assert_called_once_with(
            load_ssl_user_from_request
        )

    def test_select_kerberos_or_ssl_auth_backend(self):
        init_auth(self.login_manager, "kerberos_or_ssl", app.config)
        self.login_manager.request_loader.assert_called_once_with(
            load_krb_or_ssl_user_from_request
        )

    def test_not_use_auth_backend(self):
        init_auth(self.login_manager, "noauth", app.config)
        self.login_manager.request_loader.assert_called_once_with(load_anonymous_user)

    def test_error_if_select_an_unknown_backend(self):
        self.assertRaises(ValueError, init_auth, self.login_manager, "xxx", app.config)
        self.assertRaises(ValueError, init_auth, self.login_manager, "", app.config)
        self.assertRaises(ValueError, init_auth, self.login_manager, None, app.config)

    def test_init_auth_no_ldap_server(self):
        with patch.dict(app.config, {"AUTH_LDAP_SERVER": ""}):
            self.assertRaises(
                ValueError, init_auth, self.login_manager, "kerberos", app.config
            )

    def test_init_auths_no_ldap_group_base(self):
        with patch.dict(app.config, {"AUTH_LDAP_GROUPS": ""}):
            self.assertRaises(
                ValueError, init_auth, self.login_manager, "kerberos", app.config
            )

    def test_init_auth_simple_bind_missing_credentials(self):
        with patch.dict(
            app.config,
            {
                "AUTH_LDAP_BIND_MECHANISM": "simple",
                "AUTH_LDAP_BIND_DN": "",
                "AUTH_LDAP_BIND_PASSWORD": "",
            },
        ):
            self.assertRaises(
                ValueError, init_auth, self.login_manager, "kerberos", app.config
            )


class TestDecoratorRequireScopes(unittest.TestCase):
    """Test decorator require_scopes"""

    @patch.dict(
        app.config,
        {"OIDC_BASE_NAMESPACE": "http://example.com/", "AUTH_BACKEND": "openidc"},
    )
    def test_function_is_called(self):
        with app.test_request_context():
            flask.g.oidc_scopes = ["http://example.com/renew-compose"]

            mock_func = Mock()
            mock_func.__name__ = "real_function"
            decorated_func = require_scopes("renew-compose")(mock_func)
            decorated_func(1, 2, 3)

        mock_func.assert_called_once_with(1, 2, 3)

    @patch.dict(
        app.config,
        {"OIDC_BASE_NAMESPACE": "http://example.com/", "AUTH_BACKEND": "openidc"},
    )
    def test_function_is_not_called_if_scope_is_not_present(self):
        with app.test_request_context():
            flask.g.oidc_scopes = [
                "http://example.com/new-compose",
                "http://example.com/renew-compose",
            ]

            mock_func = Mock()
            mock_func.__name__ = "real_function"
            decorated_func = require_scopes("delete-compose")(mock_func)
            self.assertRaises(Forbidden, decorated_func, 1, 2, 3)

    @patch.dict(
        app.config,
        {"OIDC_BASE_NAMESPACE": "http://example.com/", "AUTH_BACKEND": "kerberos"},
    )
    def test_function_is_called_for_non_openidc_backend(self):
        with app.test_request_context():
            flask.g.oidc_scopes = [
                "http://example.com/new-compose",
                "http://example.com/renew-compose",
            ]

            mock_func = Mock()
            mock_func.__name__ = "real_function"
            decorated_func = require_scopes("delete-compose")(mock_func)
            decorated_func(1, 2, 3)
            mock_func.assert_called_once_with(1, 2, 3)


class TestCreateApp(unittest.TestCase):
    def test_cronjob_configuration_skips_auth(self):
        """CronJobConfiguration has empty AUTH_BACKEND so init_auth is not called."""
        with patch("cts.init_auth") as mock_init_auth:
            test_app = create_app(config_section="CronJobConfiguration")
        mock_init_auth.assert_not_called()
        self.assertEqual(test_app.config.get("AUTH_BACKEND"), "")

    def test_dev_configuration_initializes_auth(self):
        """DevConfiguration has AUTH_BACKEND='noauth' so init_auth IS called."""
        with patch("cts.init_auth") as mock_init_auth:
            create_app(config_section="DevConfiguration")
        mock_init_auth.assert_called_once()

    def test_enable_auth_false_skips_init_auth(self):
        """create_app(enable_auth=False) skips init_auth even when AUTH_BACKEND is set."""
        with patch("cts.init_auth") as mock_init_auth:
            test_app = create_app(config_section="DevConfiguration", enable_auth=False)
        mock_init_auth.assert_not_called()
        self.assertEqual(test_app.config.get("AUTH_BACKEND"), "noauth")

    def test_kerberos_backend_validates_config_at_startup(self):
        """_validate_kerberos_config receives config explicitly,
        so it works during create_app without an app context."""
        # TestConfiguration has valid LDAP settings so validation succeeds.
        _validate_kerberos_config(app.config)

    def test_kerberos_backend_rejects_missing_ldap_server(self):
        """_validate_kerberos_config raises when LDAP is misconfigured."""
        bad_config = dict(app.config)
        bad_config["AUTH_LDAP_SERVER"] = ""
        with self.assertRaises(ValueError):
            _validate_kerberos_config(bad_config)
