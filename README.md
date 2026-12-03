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

## Build

```bash
cargo test --locked
just optimize   # cosmwasm/optimizer:0.17.0, digest-pinned; writes artifacts/ and checksums.txt
```

`rust-toolchain.toml` pins Rust 1.86.0, the optimizer's own version, so code that cannot be released
fails the cheap checks first.
