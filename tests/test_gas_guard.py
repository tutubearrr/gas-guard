import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "gas_guard",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gas_guard.py"),
)
gas_guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gas_guard)


def fake_rpc(responses):
    def _rpc(url, method, params, timeout):
        return responses[method]
    return _rpc


class EstimateTests(unittest.TestCase):
    def make_args(self, **kw):
        base = dict(
            rpc="http://node", sender="0xabc", to="0xdef", data=None, value=None,
            buffer=1.2, gas_limit=None, timeout=5, json=True,
        )
        base.update(kw)
        return mock.Mock(**base)

    def test_plain_eoa_estimate(self):
        with mock.patch.object(gas_guard, "rpc", fake_rpc({
            "eth_estimateGas": hex(50000), "eth_getCode": "0x",
        })):
            with mock.patch("builtins.print") as out:
                code = gas_guard.estimate(self.make_args())
        self.assertEqual(code, 0)
        payload = json.loads(out.call_args[0][0])
        self.assertEqual(payload["estimate"], 50000)
        self.assertEqual(payload["recommended"], 60000)
        self.assertFalse(payload["delegated"])

    def test_hardcoded_21000_is_a_problem(self):
        with mock.patch.object(gas_guard, "rpc", fake_rpc({
            "eth_estimateGas": hex(50000), "eth_getCode": "0x",
        })):
            with mock.patch("builtins.print"):
                code = gas_guard.estimate(self.make_args(gas_limit=21000))
        self.assertEqual(code, 1)

    def test_limit_below_estimate_is_a_problem(self):
        with mock.patch.object(gas_guard, "rpc", fake_rpc({
            "eth_estimateGas": hex(50000), "eth_getCode": "0x",
        })):
            with mock.patch("builtins.print"):
                code = gas_guard.estimate(self.make_args(gas_limit=40000))
        self.assertEqual(code, 1)

    def test_limit_above_estimate_but_under_buffer_is_only_a_warning(self):
        with mock.patch.object(gas_guard, "rpc", fake_rpc({
            "eth_estimateGas": hex(50000), "eth_getCode": "0x",
        })):
            with mock.patch("builtins.print") as out:
                code = gas_guard.estimate(self.make_args(gas_limit=55000))
        self.assertEqual(code, 0)
        payload = json.loads(out.call_args[0][0])
        self.assertTrue(payload["warnings"])
        self.assertFalse(payload["problems"])

    def test_7702_delegated_account_is_detected(self):
        delegated_code = "0xef0100" + "69" * 20
        with mock.patch.object(gas_guard, "rpc", fake_rpc({
            "eth_estimateGas": hex(21062), "eth_getCode": delegated_code,
        })):
            with mock.patch("builtins.print") as out:
                code = gas_guard.estimate(self.make_args(gas_limit=21000))
        self.assertEqual(code, 1)
        payload = json.loads(out.call_args[0][0])
        self.assertTrue(payload["delegated"])
        self.assertEqual(payload["delegate"], "0x" + "69" * 20)

    def test_rpc_failure_exits_2(self):
        def boom(*a, **k):
            raise gas_guard.RPCError("execution reverted")
        with mock.patch.object(gas_guard, "rpc", boom):
            with mock.patch("sys.stderr"):
                code = gas_guard.estimate(self.make_args())
        self.assertEqual(code, 2)


class ScanTests(unittest.TestCase):
    def run_scan(self, files, args_list=None):
        tmp = tempfile.mkdtemp()
        for name, content in files.items():
            path = os.path.join(tmp, name)
            os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
            with open(path, "w") as fh:
                fh.write(content)
        argv = ["scan", tmp] + (args_list or [])
        with mock.patch("sys.argv", ["gas_guard.py"] + argv):
            with mock.patch("builtins.print") as out:
                code = gas_guard.main()
        printed = "\n".join(str(c[0][0]) for c in out.call_args_list if c[0])
        return code, printed

    def test_finds_hardcoded_21000(self):
        code, printed = self.run_scan({"a.ts": "const tx = { gasLimit: 21000 };\n"})
        self.assertEqual(code, 1)
        self.assertIn("21000", printed)

    def test_ignores_small_gas_price(self):
        code, _ = self.run_scan({"a.ts": "const maxFeePerGas = 30; // gwei\n"})
        self.assertEqual(code, 0)

    def test_clean_tree(self):
        code, printed = self.run_scan({"a.py": "estimate = node.estimate_gas(tx)\n"})
        self.assertEqual(code, 0)

    def test_underscore_literal(self):
        code, _ = self.run_scan({"a.sol": "uint256 gasLimit = 21_000;\n"})
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
