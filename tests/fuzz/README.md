# Fuzzing

Every harness feeds arbitrary bytes to one runtime's `AccumulatingReader`, for all five
profiles, split across two `add_data` calls and byte by byte (stream mode, system messages
delivered). They share the message table in `corpus.py`, and `make_seed_corpus.py` writes
seed streams that pass the checksum, so mutations reach the deeper parser paths.

| Runtime | Harness | Engine |
|---|---|---|
| C | `tests/c/fuzz_parser.c` | libFuzzer + ASan/UBSan |
| C++ | `tests/cpp/fuzz_parser.cpp` | libFuzzer + ASan/UBSan |
| Python | `tests/py/fuzz_parser.py` | atheris |
| Rust | `tests/rust/fuzz/fuzz_targets/parser.rs` | cargo-fuzz |
| JavaScript / TypeScript | `tests/fuzz/js/fuzz_parser.js` | Jazzer.js |
| C# | `tests/fuzz/csharp/Harness/Program.cs` | SharpFuzz + libfuzzer-dotnet |

`.github/workflows/fuzz.yml` runs each one for 60 s on every push and pull request, and for
30 minutes every night. The nightly runs keep the corpus each harness grows in the Actions
cache, so coverage builds up from night to night; crashes are uploaded as artifacts. Run it
by hand (Actions, *Fuzz*, *Run workflow*) with any number of seconds.

`tests/test_stream_cross_lang.py` complements the fuzzers: it feeds the same clean,
corrupted and mutated streams to every runtime and requires identical output.

## Running locally

Seed a corpus first: `python tests/fuzz/make_seed_corpus.py corpus`.

```bash
# C / C++ (clang with libFuzzer; on macOS use Homebrew's llvm)
clang -O1 -g -fsanitize=fuzzer,address,undefined -I src/struct_frame/boilerplate/c \
      tests/c/fuzz_parser.c -o fuzz_c && ./fuzz_c -max_total_time=60 -max_len=4096 corpus

# Python
pip install atheris && python tests/py/fuzz_parser.py -max_total_time=60 -max_len=4096 corpus

# Rust (nightly)
cd tests/rust/fuzz && cargo +nightly fuzz run parser -- -max_total_time=60

# JavaScript / TypeScript
cd tests/fuzz/js && npm ci && python ../make_seed_corpus.py corpus
npx jazzer fuzz_parser corpus --sync -- -max_total_time=60 -max_len=4096

# C# (Linux: libfuzzer-dotnet ships Linux and Windows binaries)
dotnet tool install --global SharpFuzz.CommandLine --version 2.3.0
dotnet build tests/fuzz/csharp/Harness -c Release -o out
sharpfuzz out/StructFrame.Runtime.dll
./libfuzzer-dotnet --target_path=out/Harness -max_total_time=60 -max_len=4096 corpus
```

The C# harness also replays a directory without any engine, on any OS:
`dotnet run --project tests/fuzz/csharp/Harness -- --replay corpus` (use an uninstrumented
build: an assembly instrumented by `sharpfuzz` only runs under the fuzzer).

To reproduce a crash, pass the crash file instead of the corpus directory (libFuzzer,
atheris, cargo-fuzz and Jazzer.js), or put it in a directory and `--replay` it (C#).
