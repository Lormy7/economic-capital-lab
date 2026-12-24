#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if command -v cargo >/dev/null 2>&1; then
  cargo build --release --locked --manifest-path calculator/Cargo.toml
elif [ -x ../toolchain/cargo/bin/cargo ]; then
  task_tools=$(cd ../toolchain && pwd)
  RUSTUP_HOME="$task_tools/rustup" CARGO_HOME="$task_tools/cargo" "$task_tools/cargo/bin/cargo" build --release --locked --manifest-path calculator/Cargo.toml
else
  echo 'Для сборки установите Rust с https://rustup.rs и повторите scripts/build.sh.'
  exit 1
fi
mkdir -p bin
cp calculator/target/release/ec-calculator bin/ec-calculator.new
chmod +x bin/ec-calculator.new
mv -f bin/ec-calculator.new bin/ec-calculator
