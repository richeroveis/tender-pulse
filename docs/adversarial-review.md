# TenderPulse v2 Adversarial Security Review

- **Contract**: `contracts/tender_pulse.py` (`37,368 bytes` LF normalized, `< 37,500 bytes`)
- **Deployed Address**: `0xEaaa0648f25f14EbD5ab520692d51924bD04D3a5` (GenLayer Studionet, Chain ID `61999`)
- **Open Findings**: `0 OPEN`

## Remediated Findings Matrix

| Finding | Remediation in v2 | Verification | Status |
| :--- | :--- | :--- | :--- |
| Premature award settlement | `settle_tender_award` requires `now > bid_deadline` and `now > challenge_deadline` | `test_64` - `test_67` | RESOLVED |
| Unevaluated competing bids / pending challenges | `settle_tender_award` and `propose_mutual_release` block until all bids evaluated and all pending challenges adjudicated | `test_68` - `test_70`, `test_95` | RESOLVED |
| Post-settlement mutability | Terminal statuses (`AWARDED`, `MUTUALLY_RELEASED`, `REFUNDABLE_ZERO_WINNERS`, `EXPIRED_REFUNDED`) block all mutations and soft-fail payables | `test_71` - `test_75` | RESOLVED |
| Double-slashed / stranded native bonds | Exact-once `bond_settled` and `challenge_bond_settled` flags via `_release_or_slash_bid_bond` / `_release_or_slash_challenge_bond` | `test_76` - `test_81`, live 0-wei sweep | RESOLVED |
| Hardcoded audit criteria & ignored challenge context | Snapshots submitted `title`, `rfp_spec`, `min_qualification_bps`, stored `challenge_reason`, and live fetched `counter_evidence_url` into consensus prompts | `test_82` - `test_84` | RESOLVED |
| Zero-address challenger & argument order | Explicit `has_challenge: bool` + non-zero challenger enforcement; canonical `(tender_id, bid_id, challenge_reason, counter_evidence_url)` order in contract and UI | `test_85` - `test_86`, `verify_frontend_abi_parity.py` | RESOLVED |
| Fail-closed audit lockouts | `EVIDENCE_UNAVAILABLE_FAIL_CLOSED` preserves `evaluated = False` / `challenge_status = "PENDING"` and intact bonds for retry | `test_87` - `test_88` | RESOLVED |
| Frontend mutual release & stale handlers | Wired UI to `propose_mutual_release(tender_id, bid_id, agreed_payout_tpt)` and `settle_tender_award(tender_id)` with 0 ABI mismatches | `verify_frontend_abi_parity.py` | RESOLVED |
