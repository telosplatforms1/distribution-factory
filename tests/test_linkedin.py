import contextlib
import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen
from unittest.mock import patch

import httpx

from campaign_mcp import linkedin, oauth


class LinkedInLoginTests(unittest.TestCase):
    def test_callback_rejects_wrong_state_before_accepting_correct_state(self):
        with ThreadPoolExecutor(1) as worker:
            def visit_callback(authorization_url):
                params = parse_qs(urlsplit(authorization_url).query)

                def complete_sign_in():
                    self.assertEqual(params["scope"], ["r_ads"])
                    self.assertEqual(params["code_challenge_method"], ["S256"])
                    callback = params["redirect_uri"][0]
                    self.assertEqual(urlsplit(callback).hostname, "127.0.0.1")
                    with self.assertRaises(HTTPError) as rejected:
                        urlopen(callback + "?" + urlencode({"state": "wrong", "code": "wrong"}), timeout=5)
                    self.assertEqual(rejected.exception.code, 400)
                    query = urlencode({"state": params["state"][0], "code": "expected"})
                    with urlopen(callback + "?" + query, timeout=5) as response:
                        self.assertEqual(response.status, 200)

                self.callback = worker.submit(complete_sign_in)
                return True

            with patch.object(oauth.webbrowser, "open", side_effect=visit_callback):
                code, _ = linkedin.await_authorization("test-client", "test-verifier")
                self.callback.result()
        self.assertEqual(code, "expected")

    def test_login_stores_a_verified_grant_and_status_hides_account_data(self):
        token_response = httpx.Response(200, json={"access_token": "test-token", "expires_in": 120})
        account_response = httpx.Response(200, json={"elements": [{"account": "test-account"}]})
        with tempfile.TemporaryDirectory() as config:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": config}), \
                    patch.object(linkedin, "await_authorization", return_value=("test-code", "http://127.0.0.1:1/callback")), \
                    patch.object(linkedin.httpx, "post", return_value=token_response) as exchange, \
                    patch.object(linkedin.httpx, "get", return_value=account_response) as probe, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(linkedin.login("test-client")["status"], "connected")
                self.assertEqual(linkedin.connection_status()["status"], "connected")
                fields = exchange.call_args.kwargs["data"]
                self.assertIn("code_verifier", fields)
                self.assertNotIn("client_secret", fields)
                self.assertEqual(probe.call_args.kwargs["headers"]["Authorization"], "Bearer test-token")
                self.assertEqual(oauth.credential_path("linkedin").stat().st_mode & 0o777, 0o600)
                self.assertNotIn("test-token", output.getvalue())
                self.assertNotIn("test-account", str(linkedin.connection_status()))

    def test_access_denied_does_not_save_a_grant(self):
        token_response = httpx.Response(200, json={"access_token": "test-token", "expires_in": 120})
        with tempfile.TemporaryDirectory() as config:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": config}), \
                    patch.object(linkedin, "await_authorization", return_value=("test-code", "http://127.0.0.1:1/callback")), \
                    patch.object(linkedin.httpx, "post", return_value=token_response), \
                    patch.object(linkedin.httpx, "get", return_value=httpx.Response(403)):
                with self.assertRaisesRegex(oauth.SignInError, "denied Advertising API access"):
                    linkedin.login("test-client")
                self.assertFalse(oauth.credential_path("linkedin").exists())


class LinkedInScopeTests(unittest.TestCase):
    def test_requested_scopes(self):
        self.assertEqual(linkedin.requested_scopes(), ("r_ads",))
        self.assertEqual(linkedin.requested_scopes(reporting=True), ("r_ads", "r_ads_reporting"))
        self.assertEqual(
            linkedin.requested_scopes(write=True, reporting=True, page_write=True),
            ("rw_ads", "r_ads_reporting", "w_organization_social"),
        )
