#!/usr/bin/env python3
"""gas-guard - estimate gas properly and never hardcode 21000.

Two jobs:

  estimate  ask the node for eth_estimateGas, add a safety buffer, and refuse to
            return a limit that sits below the estimate. Detects EIP-7702
            delegated accounts, where even a 0-value self transfer costs ~21062
            gas, so a 21000 limit runs out of gas.

  scan      walk a source tree and flag hardcoded gas limits, so the 21000s can
            be reviewed before they explode in production.

Usage:
  python3 gas_guard.py estimate --rpc https://eth.llamarpc.com \\
      --from 0xYourAddr --to 0xToken --data 0xa9059cbb... --gas-limit 21000

  python3 gas_guard.py scan ./src ./scripts --json
"""
import argparse
import json
import math
import os
import re
import sys
import urllib.request

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
DELEGATED_PREFIX = "0xef0100"
TX_BASE_GAS = 21000
# code-size / calldata overhead pushes a plain transfer on a delegated account
# to ~21062; anything at or below the base cost is a red flag, not a limit.
DELEGATED_MIN_GAS = 21062

GAS_LITERAL = re.compile(
    r"""(?ix)
    \bgas(?:_?limit|limit_?|_?price)?\b   # gas, gasLimit, gas_limit, gasLimitWei
    \s*[:=]\s*
    (?P<num>\d[\d_]*)                    # the literal
    """
)
BARE_21000 = re.compile(r"\b21[_]?000\b")


class RPCError(RuntimeError):
    pass


def rpc(url, method, params, timeout):
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "gas-guard"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode())
    if "error" in body:
        raise RPCError(body["error"].get("message") or str(body["error"]))
    return body["result"]


def hexint(value):
    return int(value, 16)


def estimate(args):
    tx = {"from": args.sender}
    if args.to:
        tx["to"] = args.to
    if args.data:
        tx["data"] = args.data
    if args.value is not None:
        tx["value"] = hex(args.value)

    try:
        raw = rpc(args.rpc, "eth_estimateGas", [tx], args.timeout)
        code = rpc(args.rpc, "eth_getCode", [args.sender, "latest"], args.timeout)
    except (RPCError, OSError, ValueError) as exc:
        print(f"FAIL rpc {args.rpc}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    est = hexint(raw)
    recommended = int(math.ceil(est * args.buffer))
    delegated = isinstance(code, str) and code.lower().startswith(DELEGATED_PREFIX)
    delegate = None
    if delegated and len(code) >= 48:      # 0x + ef0100 + 20-byte address
        delegate = "0x" + code[8:48]

    problems = []
    warnings = []
    if delegated:
        warnings.append(
            f"EIP-7702 delegated account (delegate {delegate}); a 0-value self "
            f"transfer already costs ~{DELEGATED_MIN_GAS} gas, never assume 21000"
        )
    if est <= TX_BASE_GAS:
        warnings.append(
            f"estimate {est} is at or below the {TX_BASE_GAS} base cost - double "
            "check the account is not delegated before trusting it"
        )
    if args.gas_limit is not None:
        if args.gas_limit <= TX_BASE_GAS:
            problems.append(
                f"gas limit {args.gas_limit} is the hardcoded base cost; "
                f"estimate is {est}, recommended {recommended}"
            )
        elif args.gas_limit < est:
            problems.append(
                f"gas limit {args.gas_limit} is below the estimate {est} - "
                "the transaction will run out of gas"
            )
        elif args.gas_limit < recommended:
            warnings.append(
                f"gas limit {args.gas_limit} covers the estimate {est} but not "
                f"the {args.buffer:g}x buffer ({recommended})"
            )

    out = {
        "rpc": args.rpc,
        "from": args.sender,
        "to": args.to,
        "estimate": est,
        "buffer": args.buffer,
        "recommended": recommended,
        "gas_limit": args.gas_limit,
        "delegated": delegated,
        "delegate": delegate,
        "problems": problems,
        "warnings": warnings,
    }

    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"from      {args.sender}")
        print(f"to        {args.to or '(create)'}")
        print(f"estimate  {est}")
        print(f"buffer    {args.buffer:g}x -> recommended {recommended}")
        if args.gas_limit is not None:
            print(f"limit     {args.gas_limit}")
        if delegated:
            print(f"delegated yes, delegate {delegate}")
        for w in warnings:
            print(f"WARN  {w}")
        for p in problems:
            print(f"FAIL  {p}")
        if not problems:
            print("OK")
    return 1 if problems else 0


def scan(args):
    exts = {e.lower() if e.startswith(".") else "." + e.lower() for e in args.ext}
    hits = []
    for root in args.paths:
        if os.path.isfile(root):
            walk = [(os.path.dirname(root), [], [os.path.basename(root)])]
        else:
            walk = os.walk(root)
        for dirpath, dirnames, filenames in walk:
            dirnames[:] = [
                d for d in dirnames
                if d not in {".git", "node_modules", "__pycache__", ".venv", "venv",
                             "dist", "build", ".next", "target"}
            ]
            for name in filenames:
                if exts and os.path.splitext(name)[1].lower() not in exts:
                    continue
                path = os.path.join(dirpath, name)
                try:
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        for lineno, line in enumerate(fh, 1):
                            hits.extend(_scan_line(path, lineno, line))
                except OSError:
                    continue

    hits.sort(key=lambda h: (not h["hardcoded_base"], h["path"], h["line"]))
    if args.json:
        print(json.dumps(hits[: args.max] if args.max else hits, indent=2))
    else:
        if not hits:
            print("OK no hardcoded gas limits found")
        for h in hits[: args.max] if args.max else hits:
            tag = "HIGH" if h["hardcoded_base"] else "note"
            print(f"{tag} {h['path']}:{h['line']}  gas={h['value']}  {h['text']}")
        if hits:
            print(f"\n{len(hits)} hit(s), {sum(h['hardcoded_base'] for h in hits)} at the 21000 base cost")
    return 1 if any(h["hardcoded_base"] for h in hits) else 0


def _scan_line(path, lineno, line):
    stripped = line.strip()
    if not stripped or stripped.startswith(("//", "#", "*", "/*")):
        return []
    found = []
    for match in GAS_LITERAL.finditer(line):
        value = int(match.group("num").replace("_", ""))
        if value < 1000:      # gas price in gwei or a tiny constant, not a limit
            continue
        found.append({
            "path": path,
            "line": lineno,
            "value": value,
            "hardcoded_base": value == TX_BASE_GAS,
            "text": stripped[:160],
        })
    if not found and BARE_21000.search(line) and re.search(r"(?i)gas", line):
        found.append({
            "path": path,
            "line": lineno,
            "value": TX_BASE_GAS,
            "hardcoded_base": True,
            "text": stripped[:160],
        })
    return found


def main():
    ap = argparse.ArgumentParser(description="Estimate gas properly, never hardcode 21000.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("estimate", help="estimate gas for a transaction via eth_estimateGas")
    e.add_argument("--rpc", required=True, help="EVM RPC endpoint URL")
    e.add_argument("--from", dest="sender", required=True, help="sender address")
    e.add_argument("--to", help="recipient or contract address")
    e.add_argument("--data", help="calldata, 0x-prefixed")
    e.add_argument("--value", type=lambda v: int(v, 0), help="value in wei")
    e.add_argument("--buffer", type=float, default=1.2, help="safety multiplier (default 1.2)")
    e.add_argument("--gas-limit", type=lambda v: int(v, 0), help="limit you plan to send")
    e.add_argument("--timeout", type=float, default=10.0)
    e.add_argument("--json", action="store_true")
    e.set_defaults(func=estimate)

    s = sub.add_parser("scan", help="flag hardcoded gas limits in a source tree")
    s.add_argument("paths", nargs="+")
    s.add_argument("--ext", nargs="*", default=[], help="only these extensions, e.g. ts sol py")
    s.add_argument("--max", type=int, default=0, help="cap the number of hits printed")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=scan)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
