import base64
import hashlib
import os
import tempfile
import unittest
from dataclasses import replace
from time import time
from unittest.mock import patch

from campaign_mcp import oauth, x_ads

CLIENT_ID = "your-x-app-client-id"


class XSignInTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": home}, clear=True))

    def test_sign_in_uses_the_users_own_app_and_verifier(self):
        scopes = x_ads.WRITE_SCOPES
        callback = "http://127.0.0.1:8765/x/callback"
        grant = oauth.Grant("example", time() + 300, scopes, "refresh")
        with patch.object(oauth, "await_authorization", return_value=("code", callback)) as consent, \
             patch.object(oauth, "exchange_code", return_value=grant) as exchange, \
             patch.object(x_ads, "discover_tools", return_value=["example"]):
            self.assertEqual(x_ads.login(CLIENT_ID, write=True)["status"], "connected")
        params = consent.call_args.args[1]
        fields = exchange.call_args.args[1]
        self.assertEqual(params["client_id"], CLIENT_ID)
        self.assertEqual(fields["client_id"], CLIENT_ID)
        self.assertEqual(params["scope"].split(), list(scopes))
        self.assertNotIn("client_secret", fields)
        digest = hashlib.sha256(fields["code_verifier"].encode()).digest()
        self.assertEqual(params["code_challenge"], base64.urlsafe_b64encode(digest).decode().rstrip("="))
        self.assertEqual(oauth.load_grant("x", x_ads.LOGIN), replace(grant, client_id=CLIENT_ID))

    def test_client_id_can_come_from_the_environment(self):
        os.environ[x_ads.CLIENT_ID_ENV] = CLIENT_ID
        self.assertEqual(x_ads.configured_client_id(), CLIENT_ID)

    def test_sign_in_requires_a_client_id(self):
        with patch.object(oauth, "await_authorization") as consent:
            with self.assertRaisesRegex(oauth.SignInError, x_ads.CLIENT_ID_ENV):
                x_ads.login()
        consent.assert_not_called()

    def test_rotated_token_is_persisted_with_the_stored_client_id(self):
        oauth.save_grant("x", oauth.Grant("old", time() - 5, x_ads.READ_SCOPES, "old-refresh", client_id=CLIENT_ID))
        new = oauth.Grant("new", time() + 300, x_ads.READ_SCOPES, "rotated")
        expected = replace(new, client_id=CLIENT_ID)
        with patch.object(oauth, "exchange_code", return_value=new) as exchange:
            self.assertEqual(oauth.load_grant("x", x_ads.LOGIN), expected)
            self.assertEqual(oauth.load_grant("x", x_ads.LOGIN), expected)
            exchange.assert_called_once()
        self.assertEqual(exchange.call_args.args[1]["refresh_token"], "old-refresh")
        self.assertEqual(exchange.call_args.args[1]["client_id"], CLIENT_ID)

    def test_brokered_grant_without_a_broker_asks_for_sign_in(self):
        oauth.save_grant("x", oauth.Grant("old", time() - 5, x_ads.READ_SCOPES, "refresh", "https://broker.example"))
        with self.assertRaises(oauth.GrantUnavailable) as error:
            oauth.load_grant("x", x_ads.LOGIN)
        self.assertEqual(error.exception.status, "expired")

    def test_signed_out_points_to_the_terminal_login(self):
        result = x_ads.connection_status()
        self.assertEqual(result["status"], "signed_out")
        self.assertIn("login --provider x", result["message"])
