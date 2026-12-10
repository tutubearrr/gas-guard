# gas-guard

Estimate EVM gas properly, and never hardcode `21000` again.

A plain transfer costs 21000 gas. Almost nothing else does. The classic bug is
pinning `gasLimit: 21000` on a transaction that is not a plain transfer - a
token call, a contract interaction, or any transaction from an **EIP-7702
delegated account**, where even a 0-value self transfer costs ~21062 because the
delegation designator adds calldata and code-path cost. The transaction then
runs out of gas, and the error surfaces as an opaque revert.

`gas-guard` does two things:

- `estimate` - calls `eth_estimateGas`, applies a safety buffer, detects 7702
  delegation, and tells you when the limit you plan to send is too low.
- `scan` - walks a source tree and flags hardcoded gas limits, so the `21000`s
  can be reviewed before they explode in production.

Dependency free: Python 3.8+, standard library only.

## estimate

```bash
python3 gas_guard.py estimate \
  --rpc https://eth.llamarpc.com \
  --from 0xYourAddress \
  --to 0xTokenAddress \
  --data 0xa9059cbb000000000000000000000000... \
  --gas-limit 21000
```

Output:

```
from      0xYourAddress
to        0xTokenAddress
estimate  51843
buffer    1.2x -> recommended 62212
limit     21000
WARN  EIP-7702 delegated account (delegate 0x6900...e139); a 0-value self
      transfer already costs ~21062 gas, never assume 21000
FAIL  gas limit 21000 is the hardcoded base cost; estimate is 51843, recommended 62212
```

Exit codes: `0` clean, `1` problems found, `2` RPC failure. Drops straight into
CI or cron.

Options:

- `--buffer 1.2` safety multiplier (default 1.2)
- `--value 0` value in wei (accepts `0x` hex or decimal)
- `--json` machine-readable output
- `--timeout 10` RPC timeout in seconds

Delegated accounts are detected from `eth_getCode(from)`: an EIP-7702 account
returns `0xef0100 || address` instead of bytecode.

## scan

```bash
python3 gas_guard.py scan ./src ./scripts --ext ts tsx sol py
```

Flags lines like:

```
HIGH src/swap.ts:42  gas=21000  const tx = { gasLimit: 21000 };
note src/bridge.ts:88  gas=300000  gas: 300_000,
```

Only literals that look like gas *limits* are reported - a bare `maxFeePerGas:
30` (gwei) is ignored. `HIGH` means the literal is exactly the 21000 base cost,
which is the one that is almost always wrong. Skips `.git`, `node_modules`,
`.venv`, `dist`, `build`, `.next`, `target`.

Exit code is `1` if any `HIGH` hit exists, so it works as a pre-commit or CI gate.

## Why 7702 matters here

Under [EIP-7702](https://eips.ethereum.org/EIPS/eip-7702) an EOA can delegate to
smart-account code. After that, `eth_getCode(from)` is no longer `0x`, the
account has a code path, and the intrinsic gas floor rises above 21000. Wallets
and bots that hardcoded 21000 - which was safe for a decade - start failing. The
fix is always the same: `eth_estimateGas`, then buffer.

## Tests

```bash
python3 -m pytest tests/ -q
```

## License

MIT
