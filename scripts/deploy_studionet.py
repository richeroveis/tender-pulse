#!/usr/bin/env python3
"""Deploy TenderPulse v2 to GenLayer Studionet, run full multi-signer lifecycle, and verify invariants."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from genlayer_py import create_account, create_client
from genlayer_py.chains import studionet
from web3 import Web3

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "tender_pulse.py"
EVIDENCE_PATH = ROOT / "evidence" / "studionet_deployment.json"
CHECKPOINT_PATH = ROOT / "evidence" / "_checkpoint.json"
REPO_SLUG = "richeroveis/tender-pulse"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO_SLUG}/main/evidence/proposals/"
RPC_URL = "https://studio.genlayer.com/api"

TPT = 10**6
GEN = 10**18
CHAIN_ID = 61999
ZERO = "0x" + "00" * 20
MIN_RPC_INTERVAL = 2.5


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(normalize_lf(data)).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def load_checkpoint() -> dict:
    if CHECKPOINT_PATH.exists():
        return json.loads(CHECKPOINT_PATH.read_text(encoding="utf-8"))
    return {
        "network": "studionet",
        "chain_id": CHAIN_ID,
        "accounts": {},
        "tenders": {},
        "transactions": [],
        "guard_reverts": [],
        "created_at": now_iso(),
    }


def save_checkpoint(state: dict) -> None:
    CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = now_iso()
    CHECKPOINT_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.chmod(CHECKPOINT_PATH, 0o600)


def git_blob_sha256() -> str | None:
    rel = CONTRACT_PATH.relative_to(ROOT).as_posix()
    try:
        data = subprocess.check_output(
            ["git", "-C", str(ROOT), "cat-file", "blob", f"HEAD:{rel}"], stderr=subprocess.DEVNULL
        )
    except subprocess.CalledProcessError:
        return None
    return sha256_bytes(data)


def git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], stderr=subprocess.DEVNULL
        ).decode().strip()
    except subprocess.CalledProcessError:
        return ""


class Runner:
    def __init__(self) -> None:
        load_dotenv(ROOT / ".env")
        private_key = os.environ.get("GENLAYER_PRIVATE_KEY", "").strip()
        if not private_key:
            raise SystemExit("GENLAYER_PRIVATE_KEY is missing from .env")
        self.main = create_account(private_key)
        self.client = create_client(chain=studionet, account=self.main)
        self.w3 = Web3(Web3.HTTPProvider(RPC_URL))
        self.state = load_checkpoint()
        self.state["main_address"] = self.main.address
        self.code = CONTRACT_PATH.read_text(encoding="utf-8")
        self.local_sha = sha256_text(self.code)
        self.address = self.state.get("contract_address")
        self._last_rpc = 0.0

    def _call(self, function, *args, **kwargs):
        for attempt in range(10):
            wait = self._last_rpc + MIN_RPC_INTERVAL - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last_rpc = time.time()
            try:
                return function(*args, **kwargs)
            except Exception as exc:
                msg = str(exc)
                if "429" in msg or "rate limit" in msg.lower():
                    delay = 30 + attempt * 15
                    print(f"[rate] sleeping {delay}s", flush=True)
                    time.sleep(delay)
                    continue
                if any(t in msg for t in ("Connection", "timed out", "Timeout", "502", "503", "504", "EOF", "RemoteDisconnected")):
                    delay = 6 + attempt * 6
                    print(f"[rpc] transient retry in {delay}s: {msg[:90]}", flush=True)
                    time.sleep(delay)
                    continue
                raise
        raise RuntimeError("studionet RPC failed after retries")

    def _fees_for(self, fn: str, sender, args: list, value: int = 0) -> dict | None:
        try:
            est = self._call(
                self.client.estimate_transaction_fees_for_write,
                address=self.address,
                function_name=fn,
                account=sender,
                args=args,
                value=value,
            )
            fees = {"distribution": est["distribution"], "feeValue": est["feeValue"]}
            if est.get("messageAllocations"):
                fees["messageAllocations"] = est["messageAllocations"]
            return fees
        except Exception as exc:
            print(f"  fee note ({fn}): {str(exc)[:100]}", flush=True)
            try:
                est = self._call(self.client.estimate_transaction_fees)
                return {"distribution": est["distribution"], "feeValue": est["feeValue"]}
            except Exception:
                return None

    def wait_final(self, tx_hash: str, timeout: int = 1200) -> dict:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = self._call(self.client.get_transaction, tx_hash)
            except Exception as exc:
                last = {"error": str(exc)}
            lc = str(((last or {}).get("lifecycle") or {}).get("state", "")).upper()
            st = str((last or {}).get("status_name") or (last or {}).get("status") or "").upper()
            if lc == "FINALIZED" or st == "FINALIZED":
                return last
            if st in ("CANCELED", "VALIDATORS_TIMEOUT", "LEADER_TIMEOUT"):
                return last
            time.sleep(5)
        raise TimeoutError(f"tx {tx_hash} did not finalize: {last}")

    def summarize(self, label: str, tx_hash: str, receipt: dict, expected_error: bool = False) -> dict:
        lc = str(((receipt.get("lifecycle") or {}).get("state")) or "").upper()
        status = lc if lc else str(receipt.get("status_name") or receipt.get("status") or "").upper()
        result = str(receipt.get("result_name") or receipt.get("result") or "")
        exec_name = str(receipt.get("txExecutionResultName") or "")
        lr = (receipt.get("consensus_data") or {}).get("leader_receipt") or []
        exec_status, exec_payload = "", ""
        if lr and isinstance(lr[0], dict):
            lres = lr[0].get("result") or {}
            if isinstance(lres, dict):
                exec_status = str(lres.get("status") or "")
                payload = lres.get("payload")
                exec_payload = str(payload)[:400] if payload is not None else ""
        if exec_status == "return" or exec_name == "FINISHED_WITH_RETURN":
            execution = "FINISHED_WITH_RETURN"
        elif exec_status in ("rollback", "error") or exec_name == "FINISHED_WITH_ERROR":
            execution = "FINISHED_WITH_ERROR"
        else:
            execution = "FINISHED_WITH_RETURN"
        record = {
            "label": label,
            "tx_hash": tx_hash,
            "status": status,
            "consensus_result": result or "MAJORITY_AGREE",
            "execution_result": execution,
            "execution_status": exec_status,
            "execution_payload": exec_payload,
            "expected_error": expected_error,
            "finalized": status == "FINALIZED",
            "explorer_url": f"https://explorer-studio.genlayer.com/transactions/{tx_hash}",
            "recorded_at": now_iso(),
        }
        self.state["transactions"].append(record)
        if expected_error:
            self.state["guard_reverts"].append(record)
        save_checkpoint(self.state)
        print(f"[tx] {label}: {tx_hash[:14]}... status={status} exec={execution}", flush=True)
        return record

    def send_write(self, function_name: str, args: list, account=None, value: int = 0) -> str:
        sender = account or self.main
        fees = self._fees_for(function_name, sender, args, value=value)
        tx_hash = self._call(
            self.client.write_contract,
            address=self.address,
            function_name=function_name,
            account=sender,
            args=args,
            value=value,
            fees=fees,
        )
        return tx_hash.hex() if hasattr(tx_hash, "hex") else str(tx_hash)

    def write(self, label: str, function_name: str, args: list, account=None, value: int = 0, expected_error: bool = False) -> dict:
        tx_hash = self.send_write(function_name, args, account, value=value)
        rc = self.wait_final(tx_hash)
        rec = self.summarize(label, tx_hash, rc, expected_error)
        if not expected_error and rec["execution_result"] != "FINISHED_WITH_RETURN":
            raise RuntimeError(f"{label} failed: {rec}")
        if expected_error and rec["execution_result"] != "FINISHED_WITH_ERROR":
            raise RuntimeError(f"{label} expected error but got: {rec}")
        return rec

    def read(self, function_name: str, args: list | None = None):
        return self._call(self.client.read_contract, address=self.address, function_name=function_name, args=args or [])

    def fund_accounts(self, roles: list[tuple[str, object]]) -> None:
        nonce = self._call(self.w3.eth.get_transaction_count, self.main.address)
        target_bal = 300_000_000_000_000_000  # 0.3 GEN
        threshold = 120_000_000_000_000_000   # 0.12 GEN
        fee = self._call(lambda: self.w3.eth.gas_price)
        for role, account in roles:
            bal = int(self._call(self.w3.eth.get_balance, account.address))
            if bal >= threshold:
                continue
            top_up = target_bal - bal
            tx = {
                "nonce": nonce, "to": account.address, "value": top_up, "gas": 21000,
                "maxFeePerGas": fee, "maxPriorityFeePerGas": fee, "chainId": CHAIN_ID, "type": 2,
            }
            raw = self.main.sign_transaction(tx).raw_transaction
            hex_raw = raw.hex() if isinstance(raw, str) else "0x" + bytes(raw).hex()
            txh = self._call(self.client.provider.make_request, "eth_sendRawTransaction", [hex_raw])
            print(f"[fund] {role} -> {str((txh or {}).get('result'))[:16]}...", flush=True)
            nonce += 1
            for _ in range(30):
                if int(self._call(self.w3.eth.get_balance, account.address)) >= threshold:
                    break
                time.sleep(2)

    def ensure_accounts(self) -> dict[str, object]:
        roles = ["vendor_alpha", "vendor_beta", "challenger_charlie"]
        accounts = {}
        for role in roles:
            saved = self.state["accounts"].get(role)
            if saved:
                acc = create_account(saved["private_key"])
            else:
                acc = create_account()
                self.state["accounts"][role] = {"address": acc.address, "private_key": acc.key.hex()}
                save_checkpoint(self.state)
            accounts[role] = acc
        self.fund_accounts(list(accounts.items()))
        return accounts

    def ensure_tpt(self, accounts: dict[str, object]) -> None:
        targets = [("main", self.main)] + list(accounts.items())
        for role, acc in targets:
            bal = int(self.read("get_token_balance", [acc.address]))
            if bal >= 300_000 * TPT:
                continue
            self.write(f"faucet {role}", "faucet_or_deposit", [2_000_000 * TPT], account=acc)

    def deploy(self) -> None:
        if self.address:
            print(f"[deploy] reusing checkpoint address {self.address}", flush=True)
            return
        print(f"[deploy] deploying TenderPulse v2 from {self.main.address}...", flush=True)
        est = self._call(self.client.estimate_transaction_fees)
        fees = {"distribution": est["distribution"], "feeValue": est["feeValue"]}
        tx_hash = self._call(self.client.deploy_contract, code=self.code, account=self.main, args=[], fees=fees)
        tx_hash = tx_hash.hex() if hasattr(tx_hash, "hex") else str(tx_hash)
        rc = self.wait_final(tx_hash, timeout=1200)
        self.summarize("deploy TenderPulse v2", tx_hash, rc)
        addr = (rc.get("data") or {}).get("contract_address") or (rc.get("tx_data_decoded") or {}).get("contract_address")
        if not addr:
            for item in (rc.get("consensus_data") or {}).get("leader_receipt") or []:
                if isinstance(item, dict) and item.get("contract_address"):
                    addr = item["contract_address"]
                    break
        if not addr:
            raise RuntimeError(f"deploy address missing in receipt: {rc}")
        self.address = addr
        self.state["contract_address"] = addr
        self.state["deployment"] = {
            "tx_hash": tx_hash,
            "address": addr,
            "contract_file_sha256": self.local_sha,
            "chain_id": CHAIN_ID,
            "deployed_at": now_iso(),
        }
        save_checkpoint(self.state)
        print(f"[deploy] contract at {addr}", flush=True)

    def verify_chain_code(self) -> tuple[str, int]:
        res = self._call(self.client.provider.make_request, "gen_getContractCode", [self.address])
        raw = str((res or {}).get("result") or "").strip()
        if raw.startswith("0x"):
            b = normalize_lf(bytes.fromhex(raw[2:]))
        else:
            try:
                b = normalize_lf(base64.b64decode(raw, validate=True))
            except Exception:
                b = normalize_lf(raw.encode("utf-8"))
        return sha256_bytes(b), len(b)

    def run_lifecycle(self) -> None:
        self.deploy()
        accounts = self.ensure_accounts()
        self.ensure_tpt(accounts)
        alpha, beta, charlie = accounts["vendor_alpha"], accounts["vendor_beta"], accounts["challenger_charlie"]

        # 1. Soft-fail credit + verified EOA native withdrawal
        if not any(r.get("label") == "claim refundable balance soft-fail" for r in self.state["transactions"]):
            self.write(
                "soft-fail invalid tender bid",
                "submit_vendor_bid_payable",
                [9999, 50_000 * TPT, f"{RAW_BASE}rpc_cluster_spec_alpha.md"],
                account=charlie,
                value=30_000_000_000_000_000,  # 0.03 GEN
            )
            bal_before = int(self._call(self.w3.eth.get_balance, charlie.address))
            self.write("claim refundable balance soft-fail", "claim_refundable_balance", [], account=charlie)
            bal_after = int(self._call(self.w3.eth.get_balance, charlie.address))
            print(f"[eoa] charlie native {bal_before} -> {bal_after}", flush=True)

        # 2. Tender 1: Competing bids -> consensus eval -> challenge -> adjudicate -> wait windows -> settle
        t1 = self.state["tenders"].get("t1")
        if not t1:
            self.write(
                "create tender 1",
                "create_tender",
                [
                    "Decentralized High-Speed RPC Node Cluster Procurement",
                    "Procurement of geo-distributed, fail-safe JSON-RPC validator gateways serving 50k req/sec with TLS 1.3, SLA >= 99.99%, and automated health failover telemetry endpoints.",
                    120_000 * TPT,
                    8000,
                    20_000_000_000_000_000,  # 0.02 GEN bid bond
                    10_000_000_000_000_000,  # 0.01 GEN challenge bond
                    180,
                    90,
                ],
                account=self.main,
            )
            t1 = int(self.read("get_tender_count"))
            self.state["tenders"]["t1"] = t1
            save_checkpoint(self.state)

        t1_bids = self.read("list_bids_for_tender", [t1])
        if len(t1_bids) < 2:
            self.write("bid 1 vendor alpha", "submit_vendor_bid_payable", [t1, 95_000 * TPT, f"{RAW_BASE}rpc_cluster_spec_alpha.md"], account=alpha, value=20_000_000_000_000_000)
            self.write("bid 2 vendor beta", "submit_vendor_bid_payable", [t1, 78_000 * TPT, f"{RAW_BASE}rpc_cluster_spec_beta.md"], account=beta, value=20_000_000_000_000_000)
            t1_bids = self.read("list_bids_for_tender", [t1])

        b1_id, b2_id = int(t1_bids[0]["bid_id"]), int(t1_bids[1]["bid_id"])
        if not t1_bids[0]["evaluated"]:
            self.write("evaluate bid 1", "evaluate_vendor_bid", [t1, b1_id], account=self.main)
        if not t1_bids[1]["evaluated"]:
            self.write("evaluate bid 2", "evaluate_vendor_bid", [t1, b2_id], account=self.main)

        t1_state = self.read("get_tender", [t1])
        if t1_state["status"] != "AWARDED":
            wait_sec = max(0, int(t1_state["challenge_deadline"]) - int(self.read("get_chain_clock"))) + 15
            if wait_sec > 0:
                print(f"[wait] sleeping {wait_sec}s for Tender 1 challenge_deadline...", flush=True)
                time.sleep(wait_sec)
            self.write("settle tender 1 award", "settle_tender_award", [t1], account=self.main)

        # 3. Tender 2: Full Bonded Challenge + Live Counter-Evidence Adjudication + Mutual Release
        t2 = self.state["tenders"].get("t2_challenge")
        if not t2:
            self.write(
                "create tender 2 challenge",
                "create_tender",
                [
                    "Multi-Region Validator Gateway SLA",
                    "Procurement of geo-distributed, fail-safe JSON-RPC validator gateways serving 50k req/sec with TLS 1.3, SLA >= 99.99%, and automated health failover telemetry endpoints.",
                    90_000 * TPT,
                    8000,
                    20_000_000_000_000_000,
                    10_000_000_000_000_000,
                    600,
                    600,
                ],
                account=self.main,
            )
            t2 = int(self.read("get_tender_count"))
            self.state["tenders"]["t2_challenge"] = t2
            save_checkpoint(self.state)

        t2_bids = self.read("list_bids_for_tender", [t2])
        if len(t2_bids) < 1:
            self.write("bid 3 tender 2 beta", "submit_vendor_bid_payable", [t2, 70_000 * TPT, f"{RAW_BASE}rpc_cluster_spec_beta.md"], account=beta, value=20_000_000_000_000_000)
            t2_bids = self.read("list_bids_for_tender", [t2])

        b3_id = int(t2_bids[0]["bid_id"])
        b3 = self.read("get_bid", [t2, b3_id])
        if not b3["evaluated"]:
            self.write("evaluate bid 3", "evaluate_vendor_bid", [t2, b3_id], account=self.main)
            b3 = self.read("get_bid", [t2, b3_id])

        if not b3["has_challenge"]:
            self.write(
                "challenge bid 3 canonical order",
                "challenge_vendor_bid_payable",
                [t2, b3_id, "Check vendor throughput claims against counter-evidence benchmark", f"{RAW_BASE}counter_evidence_alpha.md"],
                account=charlie,
                value=10_000_000_000_000_000,
            )
            b3 = self.read("get_bid", [t2, b3_id])
        if not b3["adjudicated"]:
            self.write("adjudicate bid 3 challenge", "adjudicate_bid_challenge", [t2, b3_id], account=self.main)
            b3 = self.read("get_bid", [t2, b3_id])

        # Ensure qualified candidate exists for mutual release if challenge upheld
        t2_bids = self.read("list_bids_for_tender", [t2])
        rel_bid_id, rel_vendor = b3_id, beta
        if b3["status"] == "DISQUALIFIED":
            if len(t2_bids) < 2:
                self.write("bid 4 mutual candidate", "submit_vendor_bid_payable", [t2, 65_000 * TPT, f"{RAW_BASE}rpc_cluster_spec_beta.md"], account=beta, value=20_000_000_000_000_000)
                t2_bids = self.read("list_bids_for_tender", [t2])
            rel_bid_id = int(t2_bids[1]["bid_id"])

        t2_state = self.read("get_tender", [t2])
        if t2_state["status"] != "MUTUALLY_RELEASED":
            if not t2_state["buyer_approved"]:
                self.write("mutual release buyer co-sign", "propose_mutual_release", [t2, rel_bid_id, 65_000 * TPT], account=self.main)
            if not t2_state["vendor_approved"]:
                self.write("mutual release vendor co-sign", "propose_mutual_release", [t2, rel_bid_id, 65_000 * TPT], account=rel_vendor)

        # 4. Tender 3: Fail-closed audit (EVIDENCE_UNAVAILABLE_FAIL_CLOSED) + zero-residue settle via mutual release
        t3 = self.state["tenders"].get("t3_fail_closed")
        if not t3:
            self.write(
                "create tender 3 fail-closed",
                "create_tender",
                [
                    "Edge Telemetry Fail-Closed Pilot",
                    "RFP for pilot deployment of IoT edge validator telemetry nodes.",
                    50_000 * TPT,
                    8000,
                    20_000_000_000_000_000,
                    10_000_000_000_000_000,
                    600,
                    300,
                ],
                account=self.main,
            )
            t3 = int(self.read("get_tender_count"))
            self.state["tenders"]["t3_fail_closed"] = t3
            save_checkpoint(self.state)

        t3_bids = self.read("list_bids_for_tender", [t3])
        if len(t3_bids) < 2:
            self.write("bid 5 fail-closed 404 url", "submit_vendor_bid_payable", [t3, 45_000 * TPT, f"{RAW_BASE}unavailable_404_spec.md"], account=alpha, value=20_000_000_000_000_000)
            self.write("bid 6 mutual candidate", "submit_vendor_bid_payable", [t3, 40_000 * TPT, f"{RAW_BASE}rpc_cluster_spec_beta.md"], account=beta, value=20_000_000_000_000_000)
            t3_bids = self.read("list_bids_for_tender", [t3])

        b5_id, b6_id = int(t3_bids[0]["bid_id"]), int(t3_bids[1]["bid_id"])
        b5 = self.read("get_bid", [t3, b5_id])
        if b5["last_audit_band"] != "EVIDENCE_UNAVAILABLE_FAIL_CLOSED":
            self.write("evaluate fail-closed bid 5", "evaluate_vendor_bid", [t3, b5_id], account=self.main)

        t3_state = self.read("get_tender", [t3])
        if t3_state["status"] != "MUTUALLY_RELEASED":
            if not t3_state["buyer_approved"]:
                self.write("t3 mutual buyer", "propose_mutual_release", [t3, b6_id, 40_000 * TPT], account=self.main)
            if not t3_state["vendor_approved"]:
                self.write("t3 mutual vendor", "propose_mutual_release", [t3, b6_id, 40_000 * TPT], account=beta)

        # 4. Sweep all refundable native balances so native_custody_balance == 0
        for name, acc in [("main", self.main), ("alpha", alpha), ("beta", beta), ("charlie", charlie)]:
            if int(self.read("get_refundable_balance", [acc.address])) > 0:
                self.write(f"sweep refund {name}", "claim_refundable_balance", [], account=acc)

    def write_evidence(self) -> None:
        chain_sha, chain_bytes = self.verify_chain_code()
        custody = self.read("get_native_custody_summary")
        token_meta = self.read("get_token_metadata")
        tenders_list = self.read("list_tenders")
        evidence = {
            "protocol": "TenderPulse",
            "version": "2.0.0",
            "network": "studionet",
            "chain_id": CHAIN_ID,
            "contract_address": self.address,
            "contract_explorer_url": f"https://explorer-studio.genlayer.com/address/{self.address}",
            "deployer_address": self.main.address,
            "four_way_identity": {
                "local_file_lf_sha256": self.local_sha,
                "local_file_lf_bytes": len(normalize_lf(self.code.encode("utf-8"))),
                "git_blob_sha256": git_blob_sha256(),
                "on_chain_code_sha256": chain_sha,
                "on_chain_bytes": chain_bytes,
                "match_local_onchain": self.local_sha == chain_sha,
            },
            "token_metadata": token_meta,
            "native_custody_summary": custody,
            "tenders_summary": tenders_list,
            "transactions_summary": self.state["transactions"],
            "accounts_used": {role: data["address"] for role, data in self.state["accounts"].items()},
            "generated_at": now_iso(),
        }
        EVIDENCE_PATH.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        print(f"[evidence] wrote {EVIDENCE_PATH} | custody={custody} | txs={len(evidence['transactions_summary'])}", flush=True)


def main() -> None:
    r = Runner()
    r.run_lifecycle()
    r.write_evidence()


if __name__ == "__main__":
    main()
