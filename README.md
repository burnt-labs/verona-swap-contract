# verona-swap-contract

CosmWasm contract `one_way_swap`: anyone can swap a deprecated native denom (USDC.noble) for $VERONA
at a rate the admin sets, and receives the output in the same transaction. Moved here from
[burnt-labs/contracts](https://github.com/burnt-labs/contracts) (introduced in
[contracts#146](https://github.com/burnt-labs/contracts/pull/146), which has the full design notes).

The rate is kept in line with the market by
[verona-swap-rate-worker](https://github.com/burnt-labs/verona-swap-rate-worker), a Cloudflare Worker
cron that sends `UpdateRate` through an authz grant limited to `update_rate`.
`contracts/one_way_swap/scripts/update_rate.py` is the original standalone example of the same loop.

## Messages

| Message | Who | Behavior |
|---|---|---|
| `Instantiate { in_denom, out_denom, rate }` | anyone (sender becomes admin) | Rejects empty or whitespace denoms, equal denoms, zero rate |
| `Swap { min_out: Option<Uint128> }` | anyone | Exactly one coin of in_denom; `MinOutNotMet` below `min_out`, `SwapTooSmall` if the output rounds to zero |
| `UpdateRate { rate }` | admin | Non-zero |
| `ProposeAdmin { admin }` / `AcceptAdmin {}` | admin / nominee | Two-step transfer |
| `Withdraw { denom, amount: Option<Uint128> }` | admin | `None` withdraws the full balance, paid to the admin |
| Query `Config {}` / `Simulate { amount }` | | |

`rate` is a `Decimal`: out_denom base units per 1 in_denom base unit; output is `floor(in_amount * rate)`.
The admin funds the contract with a plain bank send of out_denom; withdrawing it all pauses swaps.

## Denoms

| | in_denom (USDC.noble) | out_denom |
|---|---|---|
| `xion-mainnet-1` | `ibc/F082B65C88E4B6D5EF1DB243CDA1D331D002759E938A0F5CD3FFDC5D53B3E349` (`transfer/channel-2`, `noble-1`) | `uxion` |
| `xion-testnet-2` | `ibc/6490A7EAB61059BFC1CDDEB05917DD70BDF3A611654162A1A47DB930D40D8AF4` (`transfer/channel-3`, `grand-1`) | `uxion` |

Never use `uverona` (a display alias of `uxion` that holds no balance). Both tokens use 6 decimals.

## Deployments

Records are in [`deployments/`](deployments/).

### Create the mainnet instance

Proposal 68 stored code 70. The proposer signs locally and serves as both contract and recovery admin.
The [manual workflow](.github/workflows/instantiate-mainnet.yml) creates one instance with no funds
attached. The only cost is the 250 uxion transaction fee. Funding and rate updates are separate.

1. Confirm that only `main` can deploy to the GitHub `mainnet` environment. Use a private directory
   outside the checkout for transaction files. The signing key stays on the operator's machine.
2. Follow the [local commands](contracts/one_way_swap/scripts/instantiate.py) to prepare, review, sign,
   encode and check the transaction. Verify the denoms, both admin roles and the fresh CoinGecko
   USDC/USD ÷ VERONA/USD rate before signing. The transaction expires after 1,200 blocks.
3. Run `gh secret set SIGNED_INSTANTIATE_TX --repo burnt-labs/verona-swap-contract --env mainnet < signed.b64`.
   Never put the signed bytes in a dispatch input or pull request.
4. Run **Instantiate on mainnet** from `main` with `check`. After it passes, run `send` once.
   Save the printed transaction hash. Remove `SIGNED_INSTANTIATE_TX` when the run finishes.
5. Check the receipt and live configuration in the deployment record before funding. Add the verified
   record to `deployments/` in a pull request.

If the result is uncertain, run `record` with the transaction hash. Do not sign or send again until
the result is known. The index can lag even after the transaction expires.

## Build

```bash
cargo test --locked
just optimize   # cosmwasm/optimizer:0.17.0, digest-pinned; writes artifacts/ and checksums.txt
```

`rust-toolchain.toml` pins Rust 1.86.0, the optimizer's own version, so code that cannot be released
fails the cheap checks first.
