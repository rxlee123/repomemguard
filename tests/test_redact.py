import unittest

from tests.helpers import *  # noqa: F401,F403
from repomemguard.redact import contains_secret, luhn_ok, redact


class RedactTests(unittest.TestCase):
    def check(self, text, kind, secret):
        r = redact(text)
        self.assertIn(kind, [f.kind for f in r.findings], r.findings)
        self.assertNotIn(secret, r.text)
        self.assertIn(f"[REDACTED:{kind}#", r.text)

    def test_openai_key(self):
        self.check("key sk-proj-ABCDEFGHIJKLMNOPQRSTUV123 here", "openai_key", "sk-proj-ABCDEFGHIJKLMNOPQRSTUV123")

    def test_anthropic_key(self):
        self.check("sk-ant-api03-abcdefghijklmnopqrst", "anthropic_key", "sk-ant-api03-abcdefghijklmnopqrst")

    def test_meko_key(self):
        self.check("Authorization uses mko_tkn_abc123XYZ789", "meko_api_key", "mko_tkn_abc123XYZ789")

    def test_aws_key(self):
        self.check("AWS_ACCESS_KEY_ID AKIAABCDEFGHIJKLMNOP", "aws_access_key", "AKIAABCDEFGHIJKLMNOP")

    def test_github_token(self):
        tok = "ghp_" + "a1B2" * 9
        self.check(f"token {tok}", "github_token", tok)

    def test_slack_token(self):
        self.check("xoxb-1234567890-abcdefghij", "slack_token", "xoxb-1234567890-abcdefghij")

    def test_private_key_block(self):
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----"
        self.check("cert:\n" + pem, "private_key", "MIIEow")

    def test_jwt(self):
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N"
        self.check(jwt, "jwt", jwt)

    def test_url_credentials_keep_host(self):
        r = redact("postgres://app:hunter2pass@db.internal:5432/app")
        self.assertNotIn("hunter2pass", r.text)
        self.assertIn("db.internal:5432", r.text)

    def test_assigned_secret_keeps_name(self):
        r = redact("DB_PASSWORD=correcthorsebattery")
        self.assertTrue(r.text.startswith("DB_PASSWORD="))
        self.assertNotIn("correcthorsebattery", r.text)

    def test_email_pii_and_opt_out(self):
        self.check("mail bob@example.org", "email", "bob@example.org")
        self.assertIn("bob@example.org", redact("bob@example.org", redact_emails=False).text)

    def test_credit_card_luhn(self):
        self.check("card 4111 1111 1111 1111", "credit_card", "4111 1111 1111 1111")
        self.assertTrue(luhn_ok("4111111111111111"))
        self.assertFalse(luhn_ok("4111111111111112"))

    def test_non_luhn_number_kept(self):
        self.assertFalse(redact("order 1234567890123").redacted)

    def test_clean_text_untouched(self):
        text = "Use datetime.now(timezone.utc) in billing/invoice.py"
        r = redact(text)
        self.assertEqual(r.text, text)
        self.assertFalse(contains_secret(text))

    def test_fingerprint_stable_and_idempotent(self):
        a = redact("sk-proj-ABCDEFGHIJKLMNOPQRSTUV123")
        b = redact("again sk-proj-ABCDEFGHIJKLMNOPQRSTUV123")
        self.assertEqual(a.findings[0].fingerprint, b.findings[0].fingerprint)
        self.assertEqual(redact(a.text).text, a.text)
        self.assertFalse(redact(a.text).redacted)


if __name__ == "__main__":
    unittest.main()
