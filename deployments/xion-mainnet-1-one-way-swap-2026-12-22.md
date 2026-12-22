# XION mainnet one-way swap deployment

The `one_way_swap` contract on `xion-mainnet-1` exchanges USDC.noble for VERONA.
The accepted denom traces to `transfer/channel-2/uusdc` from `noble-1`.

## Instance

| Field | Value |
| --- | --- |
| [Contract](https://api.xion-mainnet-1.burnt.com/cosmwasm/wasm/v1/contract/xion1sq4ykuxghl949knh7fjdrx2ux04sn8znpl3wv4js2ldk2f0tlyrshdxhm4) | `xion1sq4ykuxghl949knh7fjdrx2ux04sn8znpl3wv4js2ldk2f0tlyrshdxhm4` |
| Label | `one-way-swap-usdc-verona` |
| Code ID | `70` from [governance proposal 68](https://api.xion-mainnet-1.burnt.com/cosmos/gov/v1/proposals/68) |
| Creator and chain-level admin | `xion1qc8wmrvppsrpamn0yxn6sjfaz3722hqzhps4ld` |
| Contract admin | `xion1qc8wmrvppsrpamn0yxn6sjfaz3722hqzhps4ld` |
| Pending admin | None |
| Input denom | `ibc/F082B65C88E4B6D5EF1DB243CDA1D331D002759E938A0F5CD3FFDC5D53B3E349` |
| Output denom | `uxion` |
| Initial rate | `11.150969278409065912` VERONA per USDC.noble |

The initial rate used the CoinGecko USDC/USD price divided by the VERONA/USD price.
The rate stays fixed until an admin updates it. No automated rate updates were enabled at deployment.

## Transactions on December 22, 2026

| Action | Block | Time (UTC) | Fee | Transaction |
| --- | --- | --- | --- | --- |
| Instantiate with no funds | 27324745 | 16:14:22 | 250 uxion | [`F101C103D1883E46F1E1A60CF69C73DD5AEE0795188B42F2702E55E5DB4DE58D`](https://api.xion-mainnet-1.burnt.com/cosmos/tx/v1beta1/txs/F101C103D1883E46F1E1A60CF69C73DD5AEE0795188B42F2702E55E5DB4DE58D) |
| Send 12 VERONA | 27324838 | 16:16:59 | 200 uxion | [`A10308FC560509C63E13DF62E39F35E9F2E8E36404D9CE39B62809CB66E93BC8`](https://api.xion-mainnet-1.burnt.com/cosmos/tx/v1beta1/txs/A10308FC560509C63E13DF62E39F35E9F2E8E36404D9CE39B62809CB66E93BC8) |

## Verification

- The [optimized build](https://github.com/burnt-labs/verona-swap-contract/actions/runs/51103965555) of
  [the unchanged Rust source](https://github.com/burnt-labs/verona-swap-contract/commit/82e595cace53b8ffc01be37ec03f075c9f70f194)
  matched mainnet code `70` and [testnet code `2332`](xion-testnet-2-one-way-swap-2026-11-30.md).
  The 281,929-byte `one_way_swap.wasm` has SHA-256
  `e6e3e10f2149686763a3b2643a4def44dc1731bb8746922943f057bb6e201df4`.
- The [deployment workflow](https://github.com/burnt-labs/verona-swap-contract/actions/runs/51106240141)
  verified the instance. Burnt and Polkachu returned the same admin roles and
  [configuration](https://api.xion-mainnet-1.burnt.com/cosmwasm/wasm/v1/contract/xion1sq4ykuxghl949knh7fjdrx2ux04sn8znpl3wv4js2ldk2f0tlyrshdxhm4/smart/eyJjb25maWciOnt9fQ==).
- Both assets use six decimal places. Simulating 1 USDC.noble returned `11150969` uxion
  (11.150969 VERONA). No live swap was submitted during verification.
- Both providers reported an empty balance before funding and `12000000` uxion immediately
  after funding. Public swaps can change the [available balance](https://api.xion-mainnet-1.burnt.com/cosmos/bank/v1beta1/balances/xion1sq4ykuxghl949knh7fjdrx2ux04sn8znpl3wv4js2ldk2f0tlyrshdxhm4).
