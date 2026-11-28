#!/usr/bin/env bash
# The Linux jobs of .github/workflows/ci.yml for `tools.localci --linux` (GUIDE §8): run inside Docker on a copy of
# the working tree in /work, with the commands of the workflow. Keep them in step when ci.yml changes.
#
#   linux       manylinux_2_28 image: portable build, runtime dependencies (glibc <= 2.28), smoke check, pytest
#               with the coverage floor (job "Linux (manylinux_2_28, GCC 14)")
#   sanitizers  Ubuntu 24.04, GCC: ASan + UBSan build, bench signature, pytest without slow/timing
#               (job "Linux ASan + UBSan (GCC)")
#   libfuzzer   Ubuntu 24.04, Clang: libFuzzer + ASan/UBSan, the three targets for CI's times
#               (job "Fuzzing (libFuzzer + ASan/UBSan, Clang)")
set -euo pipefail
job=${1:?usage: localci_linux.sh linux|sanitizers|libfuzzer}
cd /work
git config --global --add safe.directory /work

expected_bench() { git log --format=%B | sed -n 's/^Bench: \([0-9][0-9]*\)$/\1/p' | head -n 1; }

case "$job" in
linux)
    export UV_PYTHON=/opt/python/cp312-cp312/bin/python3.12
    command -v ninja >/dev/null || pipx install ninja >/dev/null
    g++ --version | head -1
    cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++ -DREGENCE_PORTABLE=ON
    cmake --build build
    objdump -p build/bin/regence_engine | grep NEEDED | tee needed.txt
    if grep -vE 'NEEDED +(lib(c|m|pthread|dl|rt)\.so\.[0-9]+|ld-linux-x86-64\.so\.2)$' needed.txt; then
        echo "unexpected shared library dependency" >&2
        exit 1
    fi
    max=$(objdump -T build/bin/regence_engine | grep -oE 'GLIBC_[0-9.]+' | sort -uV | tail -1)
    echo "highest glibc symbol version: $max"
    if [ "$(printf '%s\n' "$max" GLIBC_2.28 | sort -V | tail -1)" != GLIBC_2.28 ]; then
        objdump -T build/bin/regence_engine | grep -E 'GLIBC_2\.(29|[3-9][0-9])' >&2
        exit 1
    fi
    out=$(printf 'uci\nisready\nposition startpos\nperft 5\nbench\n' | ./build/bin/regence_engine)
    echo "$out" | grep -E '^(perft|bench) '
    echo "$out" | grep -qx uciok
    echo "$out" | grep -qx readyok
    echo "$out" | grep -q '"nodes":4865609'
    uv sync --locked
    # The test tablebases of tests/test_syzygy.py (SHA-256 pinned in tools/pins.py), as in ci.yml.
    REGENCE_SYZYGY_PATH=$(uv run python -m tools.fetch syzygy-test)
    export REGENCE_SYZYGY_PATH
    uv run pytest -q --cov --cov-report=term
    ;;
sanitizers)
    cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_CXX_COMPILER=g++ \
        -DREGENCE_SANITIZE=address,undefined
    cmake --build build
    expected=$(expected_bench)
    test -n "$expected" || { echo "no Bench: line in the history"; exit 1; }
    out=$(printf 'position startpos\nperft 5\nbench\n' |
        ASAN_OPTIONS=detect_leaks=1:abort_on_error=1 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1 \
            ./build/bin/regence_engine)
    echo "$out" | grep -E '^(perft|bench) '
    echo "$out" | grep -q '"nodes":4865609'
    echo "$out" | grep -q "^bench {\"depth\":10,\"positions\":8,\"nodes\":$expected," ||
        { echo "bench differs from Bench: $expected"; exit 1; }
    uv sync --locked
    REGENCE_SYZYGY_PATH=$(uv run python -m tools.fetch syzygy-test)
    export REGENCE_SYZYGY_PATH
    mkdir -p sanitizer-logs
    REGENCE_ENGINE_PATH=/work/build/bin/regence_engine \
        ASAN_OPTIONS=detect_leaks=1:abort_on_error=1:log_path=/work/sanitizer-logs/asan \
        UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1:log_path=/work/sanitizer-logs/ubsan \
        uv run pytest -q -m "not slow and not timing"
    if ls sanitizer-logs/* >/dev/null 2>&1; then cat sanitizer-logs/*; exit 1; fi
    ;;
libfuzzer)
    clang++ --version | head -1
    cmake -B build-fuzz -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_CXX_COMPILER=clang++ \
        -DREGENCE_FUZZ=ON -DREGENCE_LIBFUZZER=ON -DREGENCE_SANITIZE=address,undefined
    cmake --build build-fuzz --target fuzz_json fuzz_uci fuzz_book
    mkdir -p work/json work/uci work/book artifacts
    export ASAN_OPTIONS=detect_leaks=1 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1
    ./build-fuzz/bin/fuzz_json -max_total_time=120 -timeout=10 -artifact_prefix=artifacts/ work/json fuzz/corpus/json
    ./build-fuzz/bin/fuzz_uci -max_total_time=240 -timeout=10 -rss_limit_mb=4096 -artifact_prefix=artifacts/ \
        work/uci fuzz/corpus/uci
    ./build-fuzz/bin/fuzz_book -max_total_time=60 -timeout=10 -artifact_prefix=artifacts/ work/book fuzz/corpus/book
    ;;
*)
    echo "unknown job: $job" >&2
    exit 2
    ;;
esac
