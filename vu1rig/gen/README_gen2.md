# gen2: timing-resolved VU1 programs (patch 0057)

gen2.py simulates the VU1 interpreter's timing model (interlock stalls, Q/flag/clip pipelines, branch delay
slots, the VI branch hazard, XGKICK) at generation time along every path from each entry point, and emits
straight C++ with no per-cycle bookkeeping. MAC flags are only computed where a flag read can see them, and
operand normalisation is skipped for registers proven clean. Programs it can't handle are skipped and keep
using the old compiled path.

    g++ -std=c++20 -O1 -msse4.1 -I ../inc -I $R/include dumpdec.cpp vu1.o -o dumpdec
    ./dumpdec progs/vu1prog_<hash>.bin > dec_<hash>.jsonl          # the interpreter's own decode + latencies
    python3 gen2.py ps2_vu1_fast.inc . <hash>:<entry,entry,...> ...  # -> ps2xRuntime/src/lib/vu/ps2_vu1_fast.inc
    python3 vudis.py <hash> <entries> full                          # disassembly listing

Verify with rig built against the patched VU files: IGNFLAGS=1 ./rig 1 must report 0 mismatches.
Toggle in game: F1 (compiled+fast / interpreter); PS2X_VU1_FAST=0 turns only the fast programs off.
