# VU1 replay rig and static VU1 recompiler

Replays the VU1 batches captured in-game (F12 writes `ps2_debug_dumps/vu1_batches.bin`, patch 0051) through the
runtime's VU1 interpreter, outside the game, and compares the result with the capture: VU1 state, VU1 data memory
and every GS packet the VU1 kicked. Used to profile the interpreter and to verify optimisations and the static VU1
recompiler (patch 0054) bit for bit before they go into a game build.

Build (Linux or WSL, g++ 13+), from this folder, with the runtime sources one level up in `tools/PS2Recomp`:

    R=../tools/PS2Recomp/ps2xRuntime
    g++ -std=c++20 -O2 -msse4.1 -I inc -I $R/include -c $R/src/lib/vu/ps2_vu1_all.cpp -o vu1.o
    g++ -std=c++20 -O2 -msse4.1 -I inc -I $R/include rig.cpp vu1.o -o rig

Run from a folder holding `vu1_batches.bin` and `progs/vu1prog_<hash>.bin` (the program images from
`ps2_debug_dumps`):

    ./rig 60                         # replay every batch 60 times: time per run + mismatches against the capture
    IGNFLAGS=1 ./rig 1               # ignore MAC/status in the state comparison (patch 0052 skips them when unread)
    PS2X_VU1_COMPILED=0 ./rig 60     # interpreter only, for comparison

`inc/` holds small stand-ins for the runtime's GS and PS2Memory: the interpreter only calls
`GS::processGIFPacket` and `PS2Memory::submitGifPacket`. Put `inc/` first on the include path.

## Static VU1 recompiler (patch 0054)

`gen/gen.cpp` is built against the interpreter (it is a friend of `VU1Interpreter` and decodes with the
interpreter's own decoder). For each program image it writes one `Vu1Compiled::program<N>` function into
`ps2_vu1_compiled.inc`: every reachable pair without an E/D/T bit becomes straight C++ that does exactly what
`VU1Interpreter::run()` does for that pair (stall, execute, scoreboard, branch, one cycle), with the instruction
word as a template argument of the per-op code in `ps2_vu1_compiled_ops.inc`. Scoreboard reads that can never
stall (proved inside a block from the latencies) are left out.

    g++ -std=c++20 -O1 -msse4.1 -I inc -I $R/include gen/gen.cpp vu1.o -o gen/gen
    ./gen/gen $R/src/lib/vu/ps2_vu1_compiled.inc $(cat gen/progs.txt)

`gen/progs.txt` lists each program image with its entry points (the `[vu1prog] <hash> entry` lines in
run_log.txt). To add a program: dump it in game (patch 0050 writes every new one), add it to the list, rerun.

`fuzz.cpp` runs every listed program from each entry with randomised registers, data and cycle budgets and
prints a hash per run. Build it once against an interpreter-only object (move `ps2_vu1_compiled.inc` away while
compiling `vu1.o`) and once with the compiled programs; the two outputs must be identical:

    ./fuzz_interp 300 > a.txt; ./fuzz_compiled 300 > b.txt; cmp a.txt b.txt
