#!/usr/bin/env python3
"""Create the one mainnet one_way_swap instance from an externally signed transaction.

Use Python 3 with cryptography installed. Set SCRIPT to the absolute path of this file.
Run these commands in a private directory outside the checkout. Review unsigned.json before
signing with the proposal 68 wallet.

  python3 "$SCRIPT" prepare --out unsigned.json
  xiond tx sign unsigned.json --from <key> --sign-mode direct --chain-id xion-mainnet-1 \\
      --node https://rpc.xion-mainnet-1.burnt.com:443 --output-document signed.json
  xiond tx encode signed.json > signed.b64
  SIGNED_TX="$(cat signed.b64)" python3 "$SCRIPT" check

"Instantiate on mainnet" (.github/workflows/instantiate-mainnet.yml) then runs, with SIGNED_TX
from the `mainnet` environment:

  check     Validate and simulate without broadcasting.
  send      Repeat validation, broadcast once and verify the committed receipt.
  record    Read a previous receipt by hash without broadcasting.

Only `send` transmits the signature, once. Simulation uses 64 zero bytes in its place.
Exit code 0 means success. Code 1 indicates a refusal or a failed verification. Code 3 means
the outcome is uncertain. Run `record` and do not send or sign again.
"""

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal, getcontext

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

getcontext().prec = 60

CHAIN_ID = "xion-mainnet-1"
LCD = "https://api.xion-mainnet-1.burnt.com"
ADMIN = "xion1qc8wmrvppsrpamn0yxn6sjfaz3722hqzhps4ld"  # proposal 68 wallet; both admin roles
CODE_ID = "70"
CHECKSUM = "E6E3E10F2149686763A3B2643A4DEF44DC1731BB8746922943F057BB6E201DF4"
LABEL = "one-way-swap-usdc-verona"
IN_DENOM = "ibc/F082B65C88E4B6D5EF1DB243CDA1D331D002759E938A0F5CD3FFDC5D53B3E349"
OUT_DENOM = "uxion"
GAS_LIMIT = 250_000
FEE = "250"  # uxion: GAS_LIMIT at the chain's 0.001 uxion global minimum

TIMEOUT_BLOCKS = 1_200  # about 34 minutes
MIN_BLOCKS_LEFT = 20
UPGRADE_MARGIN = 2_000
MAX_BLOCK_AGE = 60
MAX_NODE_LAG = 5  # blocks a later response may be behind the latest block
INDEX_GRACE = 20
MAX_QUOTE_AGE = 600
MAX_RATE_DRIFT = Decimal("0.01")
PRICE_URL = (
    "https://api.coingecko.com/api/v3/simple/price"
    "?ids=usd-coin,verona&vs_currencies=usd&include_last_updated_at=true&precision=full"
)
MSG_TYPE = "/cosmwasm.wasm.v1.MsgInstantiateContract"
KEY_TYPE = "/cosmos.crypto.secp256k1.PubKey"


class Refused(Exception):
    """A check failed."""


class Unavailable(Exception):
    """No usable answer: an error, or a stale, future or wrong-chain response."""


class Uncertain(Exception):
    """A transaction was or may have been sent and its outcome is not known."""


def need(ok, message, kind=Refused):
    if not ok:
        raise kind(message)


def http(url, body=None):
    """(JSON object, block height the node answered at)."""
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={"content-type": "application/json", "user-agent": "one-way-swap-setup"},
    )
    where = url.split("?")[0]
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read(), parse_float=Decimal)
            height = int(response.headers.get("x-cosmos-block-height") or 0)
    except urllib.error.HTTPError as error:
        try:
            detail = str(json.loads(error.read())["message"])[:300]
        except (ValueError, KeyError, TypeError):
            detail = "no detail"
        raise Unavailable(f"{where}: HTTP {error.code}: {detail}") from None
    except (OSError, ValueError) as error:
        raise Unavailable(f"{where}: {type(error).__name__}") from None
    need(isinstance(data, dict), f"{where}: not a JSON object", Unavailable)
    return data, height


def lcd(path, at):
    """Chain state no older than height `at`. The unique query skips the endpoint's CDN cache."""
    data, height = http(f"{LCD}{path}?_={time.time_ns()}")
    need(height >= at, f"{path}: stale answer from height {height}, need {at}", Unavailable)
    return data


# --- protobuf ----------------------------------------------------------------------------


def varint(value):
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes(out) + bytes([value])


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    if isinstance(value, str):
        value = value.encode()
    return varint(number << 3 | 2) + varint(len(value)) + value


def read_varint(data, at):
    value = shift = 0
    while True:
        need(at < len(data) and shift < 64, "malformed transaction")
        value |= (data[at] & 0x7F) << shift
        at, shift = at + 1, shift + 7
        if data[at - 1] < 0x80:
            return value, at


def decode(data, spec):
    """Decode exactly the fields in spec {number: (name, type)}; refuse unknown or repeated ones."""
    names = [name for name, _ in spec.values()]
    out, at = {}, 0
    while at < len(data):
        tag, at = read_varint(data, at)
        need(tag >> 3 in spec, f"unexpected field {tag >> 3} beside {', '.join(names)}")
        name, kind = spec[tag >> 3]
        need(name not in out, f"repeated field {name}")
        need(tag & 7 == (0 if kind is int else 2), f"wrong type for {name}")
        value, at = read_varint(data, at)
        if kind is not int:
            need(at + value <= len(data), "malformed transaction")
            value, at = data[at : at + value], at + value
            if kind is str:
                try:
                    value = value.decode()
                except UnicodeDecodeError:
                    raise Refused(f"{name} is not text") from None
        out[name] = value
    missing = [name for name in names if name not in out]
    need(not missing, f"missing {', '.join(missing)}")
    return out


# --- signature ---------------------------------------------------------------------------

MAX_S = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0  # half the curve order


def signature_ok(public_key, signature, document):
    """secp256k1 ECDSA over SHA-256 with a compressed key and low S, as the chain requires."""
    if len(public_key) != 33 or len(signature) != 64:
        return False
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    if s > MAX_S:
        return False
    try:
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(), public_key)
        key.verify(encode_dss_signature(r, s), document, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        return False
    return True


def sign_doc(body, auth, account_number):
    return field(1, body) + field(2, auth) + field(3, CHAIN_ID) + field(4, account_number)


# --- the one intended transaction --------------------------------------------------------


def message(rate):
    return {
        "@type": MSG_TYPE,
        "sender": ADMIN,
        "admin": ADMIN,
        "code_id": CODE_ID,
        "label": LABEL,
        "msg": {"in_denom": IN_DENOM, "out_denom": OUT_DENOM, "rate": rate},
        "funds": [],
    }


def unsigned_tx(rate, timeout_height):
    return {
        "body": {
            "messages": [message(rate)],
            "memo": "",
            "timeout_height": str(timeout_height),
            "extension_options": [],
            "non_critical_extension_options": [],
        },
        "auth_info": {
            "signer_infos": [],
            "fee": {
                "amount": [{"denom": OUT_DENOM, "amount": FEE}],
                "gas_limit": str(GAS_LIMIT),
                "payer": "",
                "granter": "",
            },
        },
        "signatures": [],
    }


def encode_tx(rate, timeout_height, public_key, sequence):
    """(body, auth_info) bytes for the intended transaction."""
    m = message(rate)
    instantiate = (
        field(1, m["sender"])
        + field(2, m["admin"])
        + field(3, int(m["code_id"]))
        + field(4, m["label"])
        + field(5, json.dumps(m["msg"], separators=(",", ":")))
    )
    body = field(1, field(1, MSG_TYPE) + field(2, instantiate)) + field(3, timeout_height)
    key = field(1, KEY_TYPE) + field(2, field(1, public_key))
    signer = field(1, key) + field(2, field(1, field(1, 1))) + field(3, sequence)
    fee = field(1, field(1, OUT_DENOM) + field(2, FEE)) + field(2, GAS_LIMIT)
    return body, field(1, signer) + field(2, fee)


def tx_raw(body, auth, signature):
    return field(1, body) + field(2, auth) + field(3, signature)


def unique(pairs):
    need(len(dict(pairs)) == len(pairs), "instantiate msg repeats a field")
    return dict(pairs)


def parse_signed(encoded):
    """Decode SIGNED_TX, refusing anything but the one intended instantiate.

    Errors name the field and never its value: these logs are public.
    """
    need(encoded, "SIGNED_TX is empty")
    try:
        raw = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise Refused("SIGNED_TX is not base64 from `xiond tx encode`") from None
    tx = decode(raw, {1: ("body", bytes), 2: ("auth_info", bytes), 3: ("signature", bytes)})
    body = decode(tx["body"], {1: ("message", bytes), 3: ("timeout_height", int)})
    any_message = decode(body["message"], {1: ("type", str), 2: ("value", bytes)})
    need(any_message["type"] == MSG_TYPE, "message type is not the intended one")
    # Field 6 (funds) is not listed, so a transaction that attaches any is refused here.
    m = decode(
        any_message["value"],
        {1: ("sender", str), 2: ("admin", str), 3: ("code_id", int), 4: ("label", str), 5: ("msg", str)},
    )
    try:
        msg = json.loads(m["msg"], object_pairs_hook=unique)
    except ValueError:
        raise Refused("instantiate msg is not JSON") from None
    need(isinstance(msg, dict), "instantiate msg is not a JSON object")
    rate = msg.get("rate")
    need(isinstance(rate, str) and re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,18}", rate), "rate is not a decimal")
    need(Decimal(rate) > 0, "rate is zero")
    actual = {"@type": MSG_TYPE, **m, "code_id": str(m["code_id"]), "msg": msg, "funds": []}
    for name, value in message(rate).items():
        need(actual[name] == value, f"{name} is not the intended value")

    auth = decode(tx["auth_info"], {1: ("signer", bytes), 2: ("fee", bytes)})
    signer = decode(auth["signer"], {1: ("key", bytes), 2: ("mode", bytes), 3: ("sequence", int)})
    key = decode(signer["key"], {1: ("type", str), 2: ("value", bytes)})
    need(key["type"] == KEY_TYPE, "signer key is not secp256k1")
    need(signer["mode"] == field(1, field(1, 1)), "sign mode must be SIGN_MODE_DIRECT")
    fee = decode(auth["fee"], {1: ("coin", bytes), 2: ("gas_limit", int)})
    coin = decode(fee["coin"], {1: ("denom", str), 2: ("amount", str)})
    need(coin == {"denom": OUT_DENOM, "amount": FEE}, f"fee is not exactly {FEE} {OUT_DENOM}")
    need(fee["gas_limit"] == GAS_LIMIT, f"gas limit is not {GAS_LIMIT}")
    return {
        "raw": raw,
        "hash": hashlib.sha256(raw).hexdigest().upper(),
        "body": tx["body"],
        "auth_info": tx["auth_info"],
        "signature": tx["signature"],
        "public_key": decode(key["value"], {1: ("key", bytes)})["key"],
        "sequence": signer["sequence"],
        "timeout_height": body["timeout_height"],
        "rate": rate,
    }


# --- chain state -------------------------------------------------------------------------


def market_rate():
    """USDC/USD divided by VERONA/USD, floored to 18 places. Both tokens use 6 decimals."""
    quote, prices = http(PRICE_URL)[0], {}
    for token in ("usd-coin", "verona"):
        entry = quote[token]
        age = int(time.time()) - int(entry["last_updated_at"])
        need(0 <= age <= MAX_QUOTE_AGE, f"{token} quote is {age}s old")
        prices[token] = Decimal(entry["usd"])
        need(prices[token] > 0, f"{token} price is not positive")
    need(Decimal("0.98") <= prices["usd-coin"] <= Decimal("1.02"), "USDC price is outside 0.98..1.02")
    rate = (prices["usd-coin"] / prices["verona"]).quantize(Decimal(1).scaleb(-18), ROUND_DOWN)
    need(rate > 0, "market rate is zero")
    return rate, prices


def latest():
    """Current height, only from a live view of the right chain."""
    header = lcd("/cosmos/base/tendermint/v1beta1/blocks/latest", 0)["block"]["header"]
    need(header["chain_id"] == CHAIN_ID, f"endpoint serves {header['chain_id']}", Unavailable)
    when = datetime.fromisoformat(header["time"][:19] + "+00:00")
    age = (datetime.now(timezone.utc) - when).total_seconds()
    need(0 <= age <= MAX_BLOCK_AGE, f"latest block is {age:.0f}s old", Unavailable)
    return int(header["height"])


def check_code(at):
    info = lcd(f"/cosmwasm/wasm/v1/code-info/{CODE_ID}", at)
    need(info["checksum"].upper() == CHECKSUM, f"code {CODE_ID} has checksum {info['checksum']}")


def chain_ready():
    """(current height, oldest height accepted from later answers)."""
    height = latest()
    at = height - MAX_NODE_LAG
    plan = lcd("/cosmos/upgrade/v1beta1/current_plan", at)["plan"]
    if plan:
        left = int(plan["height"]) - height
        need(left > UPGRADE_MARGIN, f"upgrade {plan['name']} is pending, {left} blocks away")
    check_code(at)
    return height, at


def no_instance(at):
    found = lcd(f"/cosmwasm/wasm/v1/code/{CODE_ID}/contracts", at)["contracts"]
    need(found == [], f"code {CODE_ID} already has an instance: {found}")


def signer_account(at):
    account = lcd(f"/cosmos/auth/v1beta1/accounts/{ADMIN}", at)["account"]
    key = base64.b64decode(account["pub_key"]["key"])
    return key, int(account["account_number"]), int(account["sequence"])


def simulate(body, auth):
    """Simulation ignores the signature, so the real one is never sent to it."""
    raw = tx_raw(body, auth, bytes(64))
    answer, _ = http(f"{LCD}/cosmos/tx/v1beta1/simulate", {"tx_bytes": base64.b64encode(raw).decode()})
    gas = int(answer["gas_info"]["gas_used"])
    need(0 < gas < GAS_LIMIT, f"simulation used {gas} gas, limit {GAS_LIMIT}")
    return gas


# --- commands ----------------------------------------------------------------------------


def prepare(out):
    height, at = chain_ready()
    no_instance(at)
    rate, prices = market_rate()
    text = format(rate, "f")
    key, _, sequence = signer_account(at)
    expires = height + TIMEOUT_BLOCKS
    gas = simulate(*encode_tx(text, expires, key, sequence))
    with open(out, "x") as stream:
        json.dump(unsigned_tx(text, expires), stream, indent=2)
        stream.write("\n")
    print(f"prices     USDC {prices['usd-coin']}  VERONA {prices['verona']}")
    print(f"rate       {text} VERONA per USDC")
    print(f"simulated  {gas} gas of {GAS_LIMIT}; fee {FEE} {OUT_DENOM}; no funds")
    print(f"sequence   {sequence}")
    print(f"expires    at height {expires}, {TIMEOUT_BLOCKS} blocks from now")
    print(f"unsigned   {out}")


def check(encoded):
    tx = parse_signed(encoded)
    height, at = chain_ready()
    left = tx["timeout_height"] - height
    need(MIN_BLOCKS_LEFT <= left <= TIMEOUT_BLOCKS, f"transaction expires in {left} blocks")
    market, _ = market_rate()
    drift = abs(Decimal(tx["rate"]) - market) / market
    need(drift <= MAX_RATE_DRIFT, f"signed rate is {drift:.2%} from the market")
    # Last, so they are as close to the broadcast as possible.
    key, number, sequence = signer_account(at)
    need(tx["public_key"] == key, "signed by a different key than the proposal 68 wallet")
    need(tx["sequence"] == sequence, f"signed sequence is not the account's current {sequence}")
    document = sign_doc(tx["body"], tx["auth_info"], number)
    need(signature_ok(key, tx["signature"], document), f"signature is not valid for {CHAIN_ID}")
    gas = simulate(tx["body"], tx["auth_info"])
    no_instance(at)
    print(f"checks passed: rate {drift:.2%} from market, {gas} gas, {left} blocks left")
    return tx


def send(encoded, record_path):
    need(not os.path.exists(record_path), "the record file already exists")
    tx = check(encoded)
    print(f"sending once: tx {tx['hash']}", flush=True)
    body = {"tx_bytes": base64.b64encode(tx["raw"]).decode(), "mode": "BROADCAST_MODE_SYNC"}
    try:
        code = int(http(f"{LCD}/cosmos/tx/v1beta1/txs", body)[0]["tx_response"]["code"])
    except Exception:  # The node may still have accepted it, so look for it and never resend.
        code = None
    # Even a rejection is not proof: it can answer a duplicate delivery of an accepted transaction.
    need(code in (0, 19, None), f"{tx['hash']}: the node answered code {code}", Uncertain)
    wait_for(tx["hash"], tx["timeout_height"])
    readback(tx["hash"], record_path, tx["rate"])


def wait_for(tx_hash, timeout_height, limit=3000, pause=5):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        try:
            height = latest()
            if get_tx(tx_hash):
                return
            if height > timeout_height + INDEX_GRACE:
                raise Uncertain(f"{tx_hash}: past its expiry height with no receipt")
        except Uncertain:
            raise
        except Exception:  # Endpoint trouble says nothing about the transaction.
            pass
        time.sleep(pause)
    raise Uncertain(f"{tx_hash}: no receipt yet")


def get_tx(tx_hash):
    try:
        return lcd(f"/cosmos/tx/v1beta1/txs/{tx_hash}", 0)
    except Unavailable as error:
        if "tx not found" in str(error):
            return None
        raise


def instance_problems(info, config, rate):
    expected = {
        "code_id": (info["code_id"], CODE_ID),
        "creator": (info["creator"], ADMIN),
        "chain-level admin": (info["admin"], ADMIN),
        "label": (info["label"], LABEL),
        "contract admin": (config["admin"], ADMIN),
        "pending_admin": (config["pending_admin"], None),
        "in_denom": (config["in_denom"], IN_DENOM),
        "out_denom": (config["out_denom"], OUT_DENOM),
        "rate": (Decimal(config["rate"]), Decimal(rate)),
    }
    return [f"{name}: {a!r}, expected {b!r}" for name, (a, b) in expected.items() if a != b]


def verify(tx_hash, signed_rate):
    """Record text for a committed, correct instance."""
    check_code(latest() - MAX_NODE_LAG)
    found = get_tx(tx_hash)
    need(found, f"{tx_hash}: no receipt", Uncertain)
    response, messages = found["tx_response"], found["tx"]["body"]["messages"]
    need(response["txhash"].upper() == tx_hash, "receipt is for another transaction")
    need(int(response["code"]) == 0, f"committed but failed with code {response['code']}; no instance")
    rate = messages[0].get("msg", {}).get("rate")
    need(messages == [message(rate)], "receipt is not the one intended instantiate")
    need(signed_rate in (None, rate), "receipt has a different rate")
    events = [e for e in response["events"] if e["type"] == "instantiate"]
    need(len(events) == 1, "receipt does not have exactly one instantiate event")
    event = {a["key"]: a["value"] for a in events[0]["attributes"]}
    need(event["code_id"] == CODE_ID, f"instantiated code {event['code_id']}")
    contract, at = event["_contract_address"], int(response["height"])
    info = lcd(f"/cosmwasm/wasm/v1/contract/{contract}", at)["contract_info"]
    query = base64.urlsafe_b64encode(b'{"config":{}}').decode()
    config = lcd(f"/cosmwasm/wasm/v1/contract/{contract}/smart/{query}", at)["data"]
    balances = lcd(f"/cosmos/bank/v1beta1/balances/{contract}", at)["balances"]
    problems = instance_problems(info, config, rate)
    need(not problems, f"{contract} is wrong, do not fund it:\n  " + "\n  ".join(problems))
    return render(response, contract, info, config, balances)


def readback(tx_hash, record_path, signed_rate=None):
    try:
        text = verify(tx_hash, signed_rate)
    except (Refused, Uncertain):
        raise
    except Exception as error:
        detail = error if isinstance(error, Unavailable) else type(error).__name__
        raise Uncertain(f"{tx_hash}: could not read it back: {detail}") from None
    print(text)
    with open(record_path, "x") as stream:
        stream.write(text)


def render(response, contract, info, config, balances):
    run = "local readback"
    if "GITHUB_RUN_ID" in os.environ:
        run = "{GITHUB_SERVER_URL}/{GITHUB_REPOSITORY}/actions/runs/{GITHUB_RUN_ID}".format_map(os.environ)
    held = ", ".join(f"{b['amount']} {b['denom']}" for b in balances) or "none"
    return f"""# XION Mainnet one_way_swap Deployment

USDC.noble -> VERONA (`{OUT_DENOM}`) at an admin-set rate.

- Network: `{CHAIN_ID}`
- Code ID: `{CODE_ID}`, stored by governance proposal 68
- SHA-256: `{CHECKSUM.lower()}`
- Contract: `{contract}`
- Label: `{info['label']}`
- Instantiate transaction: `{response['txhash']}` (height `{response['height']}`, `{response['timestamp']}`)
- Creator: `{info['creator']}`
- Contract admin: `{config['admin']}`; pending admin: none
- Chain-level admin: `{info['admin']}`
- `in_denom`: `{config['in_denom']}` (`transfer/channel-2/uusdc`, `noble-1`)
- `out_denom`: `{config['out_denom']}`
- `rate`: `{config['rate']}` VERONA per USDC, CoinGecko USDC/USD divided by VERONA/USD
- Balance at readback: {held}
- Verified by: {run}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("--out", required=True)
    commands.add_parser("check")
    commands.add_parser("send").add_argument("--record", required=True)
    r = commands.add_parser("record")
    r.add_argument("--tx-hash", required=True)
    r.add_argument("--record", required=True)
    args = parser.parse_args()
    signed = os.environ.pop("SIGNED_TX", "")
    try:
        if args.command == "prepare":
            prepare(args.out)
        elif args.command == "check":
            check(signed)
        elif args.command == "send":
            send(signed, args.record)
        else:
            need(re.fullmatch(r"[0-9A-Fa-f]{64}", args.tx_hash), "--tx-hash must be 64 hex characters")
            readback(args.tx_hash.upper(), args.record)
    except Uncertain as error:
        print(f"UNKNOWN: tx {error}", file=sys.stderr)
        print("The index can lag. Do not send or sign again; run `record`.", file=sys.stderr)
        sys.exit(3)
    except (Refused, Unavailable) as error:
        sys.exit(f"REFUSED: {error}")
    except Exception as error:  # A traceback or message could quote signed data.
        sys.exit(f"REFUSED: unexpected {type(error).__name__}")


if __name__ == "__main__":
    main()
