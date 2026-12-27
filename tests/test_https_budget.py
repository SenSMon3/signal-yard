"""Exercise the CLI against a trusted local TLS endpoint. No global trust changes."""

import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lab.crossing import FIRST, LINES, server_for


@unittest.skipUnless(shutil.which("openssl"), "openssl required for an ephemeral test certificate")
class LocalTLSTests(unittest.TestCase):
    def test_cli_limit_interrupts_https_without_disabling_verification(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = base / "fixture"
        root.mkdir()
        (root / "policy.md").write_text("\n".join(LINES), encoding="utf8")
        cert, key = base / "localhost.crt", base / "localhost.key"
        config = base / "test.cnf"
        config.write_text(
            "[req]\n"
            "distinguished_name = subject\n"
            "x509_extensions = ext\n"
            "[subject]\n"
            "[ext]\n"
            "subjectAltName = IP:127.0.0.1\n"
            "basicConstraints = critical,CA:TRUE\n"
            "keyUsage = digitalSignature,keyCertSign,keyEncipherment\n"
            "extendedKeyUsage = serverAuth\n"
            "subjectKeyIdentifier = hash\n",
            encoding="ascii",
        )
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-config",
                str(config),
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            timeout=15,
            capture_output=True,
            check=True,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(certfile=cert, keyfile=key)
        with server_for("drip", tls=tls) as server:

            def invoke(name, *, trust=True, budget=None):
                args = [
                    sys.executable,
                    "-B",
                    "-m",
                    "signal_yard",
                    "ask",
                    FIRST,
                    "--root",
                    str(root),
                    "--endpoint",
                    f"https://127.0.0.1:{server.server_port}/v1/chat/completions",
                    "--model",
                    name,
                    "--timeout",
                    "1.2",
                    "--ttl",
                    "2",
                ]
                if budget is not None:
                    args.extend(["--response-budget", str(budget)])
                # Only the new client process knows about the temporary CA.
                env = dict(os.environ, PYTHONUTF8="1")
                if trust:
                    env["SSL_CERT_FILE"] = str(cert)
                p = subprocess.run(
                    args,
                    cwd=Path(__file__).resolve().parents[1],
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.assertIn(p.returncode, (0, 1), p.stderr)
                return json.loads(p.stdout)

            # Verify the negative control before trusting this certificate.
            self.assertEqual(invoke("B", trust=False)["state"], "failed")
            self.assertEqual(server.requests, [])
            out = invoke("A")
            self.assertTrue(server.blocked.is_set())
            self.assertGreater(len(server.drips), 2)
            self.assertEqual(out["state"], "failed")
            self.assertEqual(out["details"]["reason"], "model_error")
            self.assertIn("response budget exceeded", out["text"])
            self.assertEqual(len(server.requests), 2)
            self.assertEqual(out["token"], 1)
            self.assertEqual(invoke("B", budget=1.3)["text"], LINES[0])
