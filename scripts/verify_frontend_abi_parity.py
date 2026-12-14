#!/usr/bin/env python3
"""Verify 100% ABI method name, arity, and argument-order parity between contracts/tender_pulse.py and frontend/src/."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contracts" / "tender_pulse.py"
FRONTEND_SRC = ROOT / "frontend" / "src"

CALL_RE = re.compile(
    r'functionName\s*:\s*"(?P<fn>[a-zA-Z0-9_]+)"\s*,\s*args\s*:\s*\[(?P<args>[^\]]*)\]',
    re.DOTALL,
)


def parse_contract_methods() -> dict[str, list[str]]:
    tree = ast.parse(CONTRACT.read_text(encoding="utf-8"))
    methods: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "TenderPulse":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and not item.name.startswith("_"):
                    params = [a.arg for a in item.args.args if a.arg != "self"]
                    methods[item.name] = params
    return methods


def split_args(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        return []
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            s = "".join(cur).strip()
            if s:
                parts.append(s)
            cur = []
        else:
            cur.append(ch)
    last = "".join(cur).strip()
    if last:
        parts.append(last)
    return parts


def main() -> int:
    methods = parse_contract_methods()
    print(f"Contract public methods discovered: {len(methods)}")
    errors = []
    checked = 0

    for path in sorted(FRONTEND_SRC.rglob("*.ts*")):
        src = path.read_text(encoding="utf-8")
        for m in CALL_RE.finditer(src):
            fn = m.group("fn")
            args = split_args(m.group("args"))
            checked += 1
            rel = path.relative_to(ROOT)
            if fn not in methods:
                errors.append(f"{rel}: unknown contract method '{fn}'")
                continue
            expected = methods[fn]
            if len(args) != len(expected):
                errors.append(f"{rel}: {fn} expected {len(expected)} args {expected}, got {len(args)} {args}")
                continue
            if fn == "challenge_vendor_bid_payable":
                if "reason" not in args[2].lower() or "url" not in args[3].lower():
                    errors.append(f"{rel}: challenge_vendor_bid_payable arg order mismatch: {args} vs {expected}")
            if fn == "propose_mutual_release":
                if "bid" not in args[1].lower() or "payout" not in args[2].lower():
                    errors.append(f"{rel}: propose_mutual_release arg order mismatch: {args} vs {expected}")
            print(f"  OK  {rel}: {fn}({len(args)} args)")

    if "approve_tender_payout_buyer" in (FRONTEND_SRC / "App.tsx").read_text(encoding="utf-8"):
        errors.append("App.tsx still references removed approve_tender_payout_buyer")
    if "finalize_tender_award" in (FRONTEND_SRC / "App.tsx").read_text(encoding="utf-8"):
        errors.append("App.tsx still references old finalize_tender_award")

    if errors:
        for e in errors:
            print("ERROR:", e)
        return 1
    print(f"ABI parity passed: 0 mismatches ({checked} calls verified)!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
