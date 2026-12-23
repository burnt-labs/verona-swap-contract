# AGENTS.md

## Learned rules

<!-- tribunal:learned-rules:start -->

- When changing the mainnet instantiation script or its workflow, run `/usr/bin/python3 -m unittest -v test_instantiate` from `contracts/one_way_swap/scripts` with `python3-cryptography` installed; keep these offline tests runnable on pull requests without secrets or a deployment environment.
- When documenting mainnet funding or swaps, link the transaction receipt, record its block height and fee, and corroborate before/after balances with height-pinned queries from both Burnt and Polkachu; distinguish simulated output from an executed swap.

- Tribunal's data for this repository (review guidance, memory notes and feedback records) is kept at https://github.com/burnt-labs/verona-swap-contract/tree/tribunal/data; what is kept and who can read it: https://github.com/burnt-labs/tribunal/blob/main/docs/data-policy.md. It is private: ask a Tribunal maintainer for read access.

<!-- tribunal:learned-rules:end -->
