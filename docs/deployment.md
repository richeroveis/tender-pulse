# TenderPulse Studionet v2 Deployment

- **Contract Address**: `0xEaaa0648f25f14EbD5ab520692d51924bD04D3a5`
- **Network**: GenLayer Studionet (Chain ID `61999`, `https://studio.genlayer.com/api`)
- **Explorer URL**: https://explorer-studio.genlayer.com/address/0xEaaa0648f25f14EbD5ab520692d51924bD04D3a5
- **Live DApp**: https://richeroveis.github.io/tender-pulse/
- **Runner Pin**: `py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6`
- **Baseline Commit (v1)**: `5d1717f54b6b9f41210b2521f6b54c93106f07d7`

## Verified Live Lifecycle (`evidence/studionet_deployment.json`)

- **Total Finalized Transactions**: 33 across deployer, Vendor Alpha, Vendor Beta, and Challenger Charlie.
- **Native Custody Conservation**: `native_custody_balance = 0`, `active_bid_bonds = 0`, `active_challenge_bonds = 0`, `total_refundable_balances = 0`, `treasury_reserve = 0`, `conservation_ok = true`.
- **Tender 1 (`AWARDED`)**: Competing bids evaluated via live LLM consensus; initial non-compliant bid slashed once; post-window settlement awarded Vendor Beta at 78,000 TPT with 42,000 TPT refunded to buyer.
- **Tender 2 (`MUTUALLY_RELEASED`)**: Verified bonded challenge (`challenge_vendor_bid_payable(tender_id, bid_id, challenge_reason, counter_evidence_url)`), live counter-evidence adjudication (`adjudicate_bid_challenge`), and 2-party co-sign settlement via `propose_mutual_release`.
- **Tender 3 (`EVIDENCE_UNAVAILABLE_FAIL_CLOSED` + `MUTUALLY_RELEASED`)**: Verified fail-closed audit holding `evaluated = false` and bid bond intact without slashing, followed by mutual release and complete bond sweep.
