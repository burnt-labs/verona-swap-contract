"""Offline tests for instantiate.py. Keys are generated per run; the network is blocked."""

import base64
import contextlib
import hashlib
import io
import os
import runpy
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import instantiate as i

KEY, OTHER_KEY = ec.generate_private_key(ec.SECP256K1()), ec.generate_private_key(ec.SECP256K1())
ORDER = 2 * i.MAX_S + 1
RATE = "11.158593557323489622"
HEIGHT = 27_400_000
NUMBER, SEQUENCE = 129, 185
CONTRACT = "xion1contract"


def setUpModule():
    blocked = mock.patch("urllib.request.urlopen", side_effect=AssertionError("network used"))
    blocked.start()
    unittest.addModuleCleanup(blocked.stop)


def public_key(key=KEY):
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.CompressedPoint)


def sign(document, key=KEY, high_s=False):
    r, s = decode_dss_signature(key.sign(document, ec.ECDSA(hashes.SHA256())))
    s = max(s, ORDER - s) if high_s else min(s, ORDER - s)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def signed(rate=RATE, timeout=HEIGHT + 600, sequence=SEQUENCE, edit=None, key=KEY, chain=i.CHAIN_ID, high_s=False):
    """Base64 signed transaction. `edit` changes (body, auth_info) before signing."""
    body, auth = i.encode_tx(rate, timeout, public_key(key), sequence)
    if edit:
        body, auth = edit(body, auth)
    with mock.patch.object(i, "CHAIN_ID", chain):
        document = i.sign_doc(body, auth, NUMBER)
    return base64.b64encode(i.tx_raw(body, auth, sign(document, key, high_s))).decode()


def body_with(value=None, extra=b"", **changes):
    """An edit that rebuilds the message with changed fields and optional extra bytes."""

    def edit(_, auth):
        m = i.message(RATE)
        m["msg"] = value or i.json.dumps(m["msg"])
        m.update(changes)
        inner = b"".join(
            i.field(n, m[k]) for n, k in ((1, "sender"), (2, "admin"), (3, "code_id"), (4, "label"), (5, "msg"))
        )
        any_message = i.field(1, i.MSG_TYPE) + i.field(2, inner + extra)
        return i.field(1, any_message) + i.field(3, HEIGHT + 600), auth

    changes.setdefault("code_id", 70)
    return edit


def auth_with(fee="250", denom="uxion", gas=250_000, mode=1, extra=b""):
    def edit(body, _):
        key = i.field(1, i.KEY_TYPE) + i.field(2, i.field(1, public_key()))
        signer = i.field(1, key) + i.field(2, i.field(1, i.field(1, mode))) + i.field(3, SEQUENCE)
        fees = i.field(1, i.field(1, denom) + i.field(2, fee)) + i.field(2, gas) + extra
        return body, i.field(1, signer) + i.field(2, fees)

    return edit


class Chain:
    """Stands in for i.http. Commits the broadcast unless told otherwise."""

    def __init__(self, **state):
        self.height, self.block_age, self.lag = HEIGHT, 1, {}
        self.chain_id, self.checksum, self.plan = i.CHAIN_ID, i.CHECKSUM, None
        self.instances, self.sequence, self.verona = [], SEQUENCE, "0.0895928"
        self.quote_age, self.gas = 0, "171307"
        self.broadcast_code, self.broadcast_error, self.commit = 0, False, True
        self.tx_code, self.config, self.balances, self.down = 0, {}, [], ()
        self.sent, self.posts = [], []
        for name, value in state.items():
            assert hasattr(self, name), name
            setattr(self, name, value)

    def __call__(self, url, body=None):
        path = url.removeprefix(i.LCD).split("?_=")[0]
        if body is not None:
            self.posts.append((path, body))
        if self.sent and any(part in path for part in self.down):
            raise i.Unavailable("TimeoutError")
        lag = next((blocks for part, blocks in self.lag.items() if part in path), 0)
        return self.answer(url, path, body), self.height - lag

    def answer(self, url, path, body):
        if url == i.PRICE_URL:
            at = int(time.time()) - self.quote_age
            return {
                "usd-coin": {"usd": Decimal("0.99972884"), "last_updated_at": at},
                "verona": {"usd": Decimal(self.verona), "last_updated_at": at},
            }
        if path.endswith("/blocks/latest"):
            self.height += 1
            now = (datetime.now(timezone.utc) - timedelta(seconds=self.block_age)).isoformat()
            return {"block": {"header": {"chain_id": self.chain_id, "height": str(self.height), "time": now}}}
        if path.endswith("/current_plan"):
            return {"plan": self.plan}
        if "/code-info/" in path:
            return {"checksum": self.checksum}
        if path.endswith("/contracts"):
            return {"contracts": self.instances}
        if "/accounts/" in path:
            key = base64.b64encode(public_key()).decode()
            return {"account": {"pub_key": {"key": key}, "account_number": str(NUMBER), "sequence": str(self.sequence)}}
        if path.endswith("/simulate"):
            return {"gas_info": {"gas_used": self.gas}}
        if path.endswith("/txs"):
            self.sent.append(body)
            if self.broadcast_error:
                raise i.Unavailable("TimeoutError")
            return {"tx_response": {"code": self.broadcast_code}}
        if "/txs/" in path:
            if not self.commit:
                raise i.Unavailable("HTTP 404: tx not found")
            return self.receipt(path.rsplit("/", 1)[1])
        if "/smart/" in path:
            config = {"admin": i.ADMIN, "pending_admin": None, "in_denom": i.IN_DENOM, "out_denom": "uxion"}
            return {"data": {**config, "rate": RATE, **self.config}}
        if "/balances/" in path:
            return {"balances": self.balances}
        if path.endswith(f"/contract/{CONTRACT}"):
            return {"contract_info": {"code_id": "70", "creator": i.ADMIN, "admin": i.ADMIN, "label": i.LABEL}}
        raise AssertionError(url)

    def receipt(self, tx_hash):
        attributes = [{"key": "_contract_address", "value": CONTRACT}, {"key": "code_id", "value": "70"}]
        response = {"txhash": tx_hash, "code": self.tx_code, "height": str(HEIGHT), "timestamp": "t"}
        response["events"] = [{"type": "instantiate", "attributes": attributes}]
        return {"tx_response": response, "tx": {"body": {"messages": [i.message(RATE)]}}}


class Tests(unittest.TestCase):
    def run_command(self, chain, command, *args):
        """(record text or None, error or None, stdout), checking that nothing signed leaks."""
        out, error = io.StringIO(), None
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / "record.md"
            with mock.patch.object(i, "http", chain), mock.patch.object(i.time, "sleep"):
                with contextlib.redirect_stdout(out):
                    try:
                        command(*args, *([] if command is i.check else [str(record)]))
                    except (i.Refused, i.Unavailable, i.Uncertain) as caught:
                        error = caught
            text = record.read_text() if record.exists() else None
        if command in (i.check, i.send):
            for secret in (args[0], args[0][-80:]):
                self.assertNotIn(secret, f"{out.getvalue()}{error}{text}")
        return text, error, out.getvalue()

    def run_main(self, chain, *argv, signed_tx=None, **env):
        """(exit status, stdout, stderr) of the command line, which must drop SIGNED_TX from the environment."""
        env = {"PATH": "", **env, **({"SIGNED_TX": signed_tx} if signed_tx else {})}
        out, err, status = io.StringIO(), io.StringIO(), 0
        with mock.patch.object(i, "http", chain), mock.patch.object(i.time, "sleep"):
            with mock.patch("sys.argv", ["instantiate.py", *argv]), mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        i.main()
                    except SystemExit as stopped:
                        status = stopped.code
                self.assertNotIn("SIGNED_TX", os.environ)
        if signed_tx:
            self.assertNotIn(signed_tx, f"{out.getvalue()}{err.getvalue()}{status}")
        return status, out.getvalue(), err.getvalue()

    def refused(self, encoded, text, kind=i.Refused, **state):
        chain = Chain(**state)
        record, error, _ = self.run_command(chain, i.send, encoded)
        self.assertIsInstance(error, kind, text)
        self.assertIn(text, str(error))
        self.assertEqual((chain.sent, record), ([], None), text)

    def test_sends_once_then_verifies_and_records(self):
        chain, encoded = Chain(), signed()
        record, error, _ = self.run_command(chain, i.send, encoded)
        self.assertIsNone(error)
        self.assertEqual(chain.sent, [{"tx_bytes": encoded, "mode": "BROADCAST_MODE_SYNC"}])
        tx_hash = hashlib.sha256(base64.b64decode(encoded)).hexdigest().upper()
        for text in (CONTRACT, i.ADMIN, RATE, i.IN_DENOM, tx_hash):
            self.assertIn(text, record)

    def test_only_send_transmits_the_signature(self):
        encoded = signed()
        tx = i.parse_signed(encoded)
        placeholder = base64.b64encode(i.tx_raw(tx["body"], tx["auth_info"], bytes(64))).decode()
        simulation = ("/cosmos/tx/v1beta1/simulate", {"tx_bytes": placeholder})
        checked, sent = Chain(), Chain()
        self.assertIsNone(self.run_command(checked, i.check, encoded)[1])
        self.assertEqual(checked.posts, [simulation])
        self.run_command(sent, i.send, encoded)
        self.assertEqual(sent.posts, [simulation, ("/cosmos/tx/v1beta1/txs", sent.sent[0])])

    def test_prepare_writes_an_unsigned_transaction(self):
        chain = Chain()
        record, error, _ = self.run_command(chain, i.prepare)
        self.assertIsNone(error)
        tx = i.json.loads(record)
        self.assertEqual((tx["signatures"], tx["body"]["messages"][0]["funds"]), ([], []))
        self.assertEqual(tx["auth_info"]["fee"]["amount"], [{"denom": "uxion", "amount": "250"}])
        raw = base64.b64decode(chain.posts[0][1]["tx_bytes"])
        self.assertEqual((len(chain.posts), raw[-64:]), (1, bytes(64)))

    def test_refuses_any_other_transaction(self):
        msg = i.message(RATE)["msg"]
        good = i.json.dumps(msg)
        coin = i.field(6, i.field(1, "uxion") + i.field(2, "1"))
        for text, edit in (
            ("sender is not", body_with(sender="xion1other")),
            ("admin is not", body_with(admin="xion1other")),
            ("code_id is not", body_with(code_id=69)),
            ("label is not", body_with(label="other")),
            ("msg is not the", body_with(value=good.replace("uxion", "uverona"))),
            ("msg is not the", body_with(value=good[:-1] + ', "x": "1"}')),
            ("repeats a field", body_with(value=good[:-1] + f', "rate": "{RATE}"}}')),
            ("sender is not text", body_with(sender=b"\xff")),
            ("not JSON", body_with(value="[]x")),
            ("not a JSON object", body_with(value=i.json.dumps(list(msg.items())))),
            ("not a JSON object", body_with(value='"text"')),
            ("not a JSON object", body_with(value="null")),
            ("not a decimal", body_with(value=good.replace(RATE, "1e3"))),
            ("rate is zero", body_with(value=good.replace(RATE, "0.000"))),
            ("unexpected field 6", body_with(extra=coin)),
            ("repeated field admin", body_with(extra=i.field(2, "xion1other"))),
            ("unexpected field 2 beside", lambda b, a: (b + i.field(2, "memo"), a)),
            ("repeated field message", lambda b, a: (b + b, a)),
            ("fee is not exactly 250", auth_with(fee="251")),
            ("fee is not exactly 250", auth_with(fee="249")),
            ("fee is not exactly 250", auth_with(fee="0250")),
            ("fee is not exactly 250", auth_with(denom="ibc/other")),
            ("gas limit", auth_with(gas=250_001)),
            ("SIGN_MODE_DIRECT", auth_with(mode=127)),
            ("unexpected field 4", auth_with(extra=i.field(4, i.ADMIN))),
        ):
            with self.subTest(text):
                self.refused(signed(edit=edit), text)
        self.refused("not base64!", "not base64")
        self.refused(base64.b64encode(b"\xff" * 40).decode(), "malformed")

    def test_refuses_wrong_signature_chain_or_key(self):
        raw = bytearray(base64.b64decode(signed()))
        raw[-1] ^= 1
        self.refused(base64.b64encode(raw).decode(), "signature is not valid")
        self.refused(base64.b64encode(raw[:-64] + bytes(64)).decode(), "signature is not valid")
        self.refused(signed(high_s=True), "signature is not valid")
        self.refused(signed(chain="xion-testnet-2"), "signature is not valid")
        self.refused(signed(key=OTHER_KEY), "different key")

    def test_refuses_wrong_signature_or_key_length(self):
        document = b"document"
        good, key = sign(document), public_key()
        self.assertTrue(i.signature_ok(key, good, document))
        uncompressed = KEY.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        for name, bad_key, signature in (
            ("short signature", key, good[:-1]),
            ("long signature", key, good + b"\0"),
            ("empty signature", key, b""),
            ("same numbers, padded", key, good[:32] + b"\0" + good[32:]),
            ("uncompressed key", uncompressed, good),
            ("not a curve point", b"\5" + key[1:], good),
        ):
            with self.subTest(name):
                self.assertFalse(i.signature_ok(bad_key, signature, document))
        tx = i.parse_signed(signed())
        padded = tx["signature"][:32] + b"\0" + tx["signature"][32:]
        encoded = base64.b64encode(i.tx_raw(tx["body"], tx["auth_info"], padded)).decode()
        self.refused(encoded, "signature is not valid")

    def test_refuses_wrong_chain_state(self):
        self.refused(signed(timeout=HEIGHT + 5), "expires in")
        self.refused(signed(timeout=HEIGHT - 5), "expires in")
        self.refused(signed(timeout=HEIGHT + 5_000), "expires in")
        self.refused(signed(sequence=SEQUENCE - 1), "signed sequence")
        self.refused(signed(rate="11.30"), "from the market")
        for text, state in (
            ("already has an instance", {"instances": ["xion1x"]}),
            ("already has an instance", {"instances": None}),
            ("has checksum", {"checksum": "00"}),
            ("upgrade v35", {"plan": {"name": "v35", "height": str(HEIGHT + 100)}}),
            ("quote is 700s", {"quote_age": 700}),
            ("quote is -", {"quote_age": -30}),
            ("price is not positive", {"verona": "0"}),
            ("market rate is zero", {"verona": "1e30"}),
            ("signed sequence", {"sequence": SEQUENCE + 1}),
            ("simulation used", {"gas": "250000"}),
        ):
            with self.subTest(text):
                self.refused(signed(), text, **state)

    def test_refuses_unusable_endpoint_answers(self):
        for text, state in (
            ("endpoint serves", {"chain_id": "xion-testnet-2"}),
            ("latest block is", {"block_age": 120}),
            ("latest block is -", {"block_age": -30}),
            ("current_plan: stale", {"lag": {"/current_plan": 50}}),
            ("code-info/70: stale", {"lag": {"/code-info/": 50}}),
            ("contracts: stale", {"lag": {"/contracts": 50}}),
            (f"{i.ADMIN}: stale", {"lag": {"/accounts/": 50}}),
        ):
            with self.subTest(text):
                self.refused(signed(), text, kind=i.Unavailable, **state)

    def test_http_requires_a_json_object(self):
        for text, body in (("not a JSON object", b"[1]"), ("JSONDecodeError", b"<html>")):
            answer = mock.MagicMock()
            answer.__enter__.return_value = mock.Mock(read=lambda b=body: b, headers={"x-cosmos-block-height": "7"})
            with mock.patch("urllib.request.urlopen", return_value=answer):
                with self.assertRaisesRegex(i.Unavailable, text):
                    i.http("https://example.invalid/x")

    def test_http_returns_the_object_and_height(self):
        for headers, height in (({"x-cosmos-block-height": "7"}, 7), ({}, 0)):
            answer = mock.MagicMock()
            answer.__enter__.return_value = mock.Mock(read=lambda: b'{"price": 0.1}', headers=headers)
            with mock.patch("urllib.request.urlopen", return_value=answer) as urlopen:
                self.assertEqual(i.http("https://example.invalid/x", {"a": 1}), ({"price": Decimal("0.1")}, height))
            request = urlopen.call_args.args[0]
            self.assertEqual((request.get_method(), request.data), ("POST", b'{"a": 1}'))

    def test_http_errors_are_unavailable(self):
        def failure(status, body):
            error = urllib.error.HTTPError("https://example.invalid/x", status, "", {}, io.BytesIO(body))
            self.addCleanup(error.close)
            return error

        for text, error in (
            ("x: HTTP 503: node is down", failure(503, b'{"message": "node is down"}')),
            ("x: HTTP 502: no detail", failure(502, b"<html>")),
            ("x: HTTP 500: no detail", failure(500, b"{}")),
            ("x: HTTP 500: no detail", failure(500, b"[]")),
            ("x: TimeoutError", TimeoutError("private detail")),
        ):
            with self.subTest(text), mock.patch("urllib.request.urlopen", side_effect=error):
                with self.assertRaises(i.Unavailable) as caught:
                    i.http("https://example.invalid/x?query")
                self.assertEqual(str(caught.exception), f"https://example.invalid/{text}")
        missing = failure(404, b'{"code": 5, "message": "tx not found: AA"}')
        with mock.patch("urllib.request.urlopen", side_effect=missing):
            self.assertIsNone(i.get_tx("AA"))

    def test_lost_reply_is_looked_up_and_never_resent(self):
        chain = Chain(broadcast_error=True)
        record, error, _ = self.run_command(chain, i.send, signed())
        self.assertIsNone(error)
        self.assertIn(CONTRACT, record)
        self.assertEqual(len(chain.sent), 1)

    def test_unproven_outcomes_are_unknown(self):
        for text, state in (
            ("past its expiry height with no receipt", {"commit": False}),
            ("answered code 13", {"broadcast_code": 13}),
            ("no receipt yet", {"down": ("/txs/",)}),
            ("could not read it back", {"down": ("/smart/",)}),
            ("stale answer", {"lag": {"/smart/": 5_000}}),
        ):
            with self.subTest(text), mock.patch.object(i.time, "monotonic", side_effect=range(0, 10**6, 4)):
                chain = Chain(**state)
                record, error, _ = self.run_command(chain, i.send, signed())
                self.assertIsInstance(error, i.Uncertain)
                self.assertIn(text, str(error))
                self.assertEqual((record, len(chain.sent)), (None, 1))

    def test_unknown_exit_status_never_invites_a_resend(self):
        errors = io.StringIO()
        with mock.patch.object(i, "send", side_effect=i.Uncertain("H: no receipt")):
            with mock.patch("sys.argv", ["x", "send", "--record", "r"]), contextlib.redirect_stderr(errors):
                with self.assertRaises(SystemExit) as stopped:
                    i.main()
        self.assertEqual(stopped.exception.code, 3)
        self.assertIn("Do not send or sign again", errors.getvalue())

    def test_unexpected_errors_do_not_quote_data(self):
        with mock.patch.object(i, "check", side_effect=KeyError("signed-bytes")):
            with mock.patch("sys.argv", ["x", "check"]), self.assertRaises(SystemExit) as stopped:
                i.main()
        self.assertEqual(stopped.exception.code, "REFUSED: unexpected KeyError")

    def test_committed_but_wrong_leaves_no_record(self):
        for text, state in (
            ("failed with code 5", {"tx_code": 5}),
            ("do not fund", {"config": {"admin": "xion1other"}}),
            ("pending_admin", {"config": {"pending_admin": "xion1other"}}),
        ):
            with self.subTest(text):
                chain = Chain(**state)
                record, error, _ = self.run_command(chain, i.send, signed())
                self.assertIsInstance(error, i.Refused)
                self.assertIn(text, str(error))
                self.assertEqual((record, len(chain.sent)), (None, 1))

    def test_record_reads_back_and_checks_chain_and_code(self):
        chain = Chain()
        record, error, _ = self.run_command(chain, i.readback, "A" * 64)
        self.assertIsNone(error)
        self.assertIn(CONTRACT, record)
        self.assertEqual(chain.posts, [])
        for kind, text, state in (
            (i.Refused, "has checksum", {"checksum": "00"}),
            (i.Uncertain, "endpoint serves", {"chain_id": "xion-testnet-2"}),
            (i.Uncertain, "no receipt", {"commit": False}),
        ):
            with self.subTest(text):
                record, error, _ = self.run_command(Chain(**state), i.readback, "A" * 64)
                self.assertIsInstance(error, kind)
                self.assertIn(text, str(error))
                self.assertIsNone(record)

    def test_command_line(self):
        encoded, tx_hash = signed(), "ab" * 32
        with tempfile.TemporaryDirectory() as folder:
            unsigned, sent, read = (Path(folder) / name for name in ("unsigned.json", "sent.md", "read.md"))
            chain = Chain()
            status, out, _ = self.run_main(chain, "prepare", "--out", str(unsigned))
            self.assertEqual((status, chain.sent), (0, []))
            self.assertIn("no funds", out)
            self.assertEqual(i.json.loads(unsigned.read_text())["signatures"], [])

            status, out, _ = self.run_main(chain, "check", signed_tx=encoded)
            self.assertEqual((status, chain.sent), (0, []))
            self.assertIn("checks passed", out)

            self.assertEqual(self.run_main(chain, "send", "--record", str(sent), signed_tx=encoded)[0], 0)
            self.assertEqual(len(chain.sent), 1)
            self.assertIn("- Verified by: local readback\n", sent.read_text())
            self.assertIn("- Balance at readback: none\n", sent.read_text())

            run = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "42"}
            chain = Chain(balances=[{"amount": "5", "denom": "uxion"}])
            arguments = ("record", "--tx-hash", tx_hash, "--record", str(read))
            self.assertEqual(self.run_main(chain, *arguments, **run)[0], 0)
            self.assertEqual(chain.posts, [])
            for text in (tx_hash.upper(), "by: https://github.com/o/r/actions/runs/42\n", "readback: 5 uxion\n"):
                self.assertIn(text, read.read_text())

    def test_command_line_refusals(self):
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / "record.md"
            write = ("--record", str(record))
            for text, argv, state in (
                ("REFUSED: SIGNED_TX is empty", ("check",), {}),
                ("REFUSED: SIGNED_TX is empty", ("send", *write), {}),
                ("REFUSED: --tx-hash must be 64 hex", ("record", "--tx-hash", "../" + "a" * 61, *write), {}),
                ("REFUSED: endpoint serves", ("prepare", "--out", str(record)), {"chain_id": "xion-testnet-2"}),
            ):
                with self.subTest(text):
                    chain = Chain(**state)
                    status, _, _ = self.run_main(chain, *argv)
                    self.assertIn(text, status)
                    self.assertEqual((chain.posts, record.exists()), ([], False))
            status, _, errors = self.run_main(Chain(commit=False), "record", "--tx-hash", "a" * 64, *write)
            self.assertEqual((status, record.exists()), (3, False))
            self.assertIn("Do not send or sign again", errors)

    def test_runs_as_a_script(self):
        with mock.patch("sys.argv", ["instantiate.py", "check"]), mock.patch.dict(os.environ, {"SIGNED_TX": ""}):
            with self.assertRaises(SystemExit) as stopped:
                runpy.run_path(i.__file__, run_name="__main__")
        self.assertEqual(stopped.exception.code, "REFUSED: SIGNED_TX is empty")

    def test_rate_matches_testnet_instance(self):
        now = int(time.time())
        quote = {
            "usd-coin": {"usd": Decimal(1), "last_updated_at": now},
            "verona": {"usd": Decimal("0.08883"), "last_updated_at": now},
        }
        with mock.patch.object(i, "http", lambda url: (quote, 0)):
            self.assertEqual(format(i.market_rate()[0], "f"), "11.257458065968704266")


if __name__ == "__main__":
    unittest.main()
