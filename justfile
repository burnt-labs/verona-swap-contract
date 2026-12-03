fmt:
    cargo fmt --all

lint:
    cargo clippy --all-targets --all-features --locked -- -D warnings

test:
    cargo test --locked

# Release artifacts into artifacts/. Keep the image in step with the workflows and
# rust-toolchain.toml; the digest is what pins it.
optimize:
    docker run --rm -v "$(pwd)":/code \
    --mount type=volume,source="$(basename "$(pwd)")_cache",target=/target \
    --mount type=volume,source=registry_cache,target=/usr/local/cargo/registry \
    cosmwasm/optimizer:0.17.0@sha256:7e0b9229c1a4118d0c9a2af2e7f5d95a91f264c26a2ce5681c779926e74d7f85
