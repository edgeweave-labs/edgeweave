# Test fixtures

`boards/*.toml` are copies of the board profiles of the real boards the platform's tests use as examples (a 200x200 e-paper, a touch bar, a colour e-paper, a PDA).
The originals belong to the board packs (`edgeweave-board-<id>`, the device product); the platform never reads those repositories. The split tool refreshes these copies from
the source tree; change a profile in its board pack, not here (that includes its `[device]` table: the flashing facts `weave device` reads, with the real values of the boards). `node_limits_e1002.h` is the same kind of copy (capacities of one board, used to build a test node).
