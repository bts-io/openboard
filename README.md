# OpenBoard

OpenBoard is a work in progress. The goal is a desktop app where a small team can see its projects, jobs and results in one place.

This repository holds a small demo with invented data. It is not the product.

The project's tests and builds will move here.

![The Island map board with the ferry route job selected](island.png)

Select a job to read its brief and see the result beside the list. Use the button at the top right to switch between light and dark mode.

## Build and run

We built, tested and started the demo on Linux, on a virtual X11 display. We also built it and ran the tests on Windows.

On Ubuntu 24.04 with an X11 display, install these packages:

```sh
sudo apt-get update -q
sudo apt-get install -y build-essential libxcb1 libxkbcommon-x11-0 libvulkan1 mesa-vulkan-drivers
```

With rustup installed, run these commands from the repository root:

```sh
rustup toolchain install
cargo build --locked
cargo test --locked
cargo run --locked
```

To save a picture without opening a window, run:

```sh
cargo run --locked --features snapshot -- --snap board.png
```

## Open source code and font

Cargo downloads [Rune](https://github.com/anomalyco/rune) under the [MIT License](https://github.com/anomalyco/rune/blob/1b03928e806150bd57155a6361e612a6f43629d9/LICENSE). Rune supplies the Inter font under the [SIL Open Font License 1.1](https://github.com/anomalyco/rune/blob/1b03928e806150bd57155a6361e612a6f43629d9/crates/rune-text-fonts/assets/Inter-LICENSE.txt).
