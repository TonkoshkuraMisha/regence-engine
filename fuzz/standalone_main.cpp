// Driver for the fuzz targets where libFuzzer is unavailable (GCC, MinGW).
//
//   fuzz_x [-runs=N] [-seed=S] [-max_len=L] [-timeout=SECONDS] [-save_each=1] <file-or-directory>...
//
// Replays every input file, then runs N seeded mutations of those inputs (byte flips, inserts, deletes,
// duplicated ranges, splices, dictionary tokens). Deterministic for a given seed and corpus.
// On a crash (abort, segfault, illegal instruction, FP error) the input is written to `crash-input`;
// when one input runs longer than the timeout (default 10 s) it is written to `timeout-input` and the
// process exits with status 70. Either file reproduces the failure when passed back as an input.
// Some crashes leave no chance to write (stack overflow): -save_each=1 writes every input to
// `current-input` before it runs (slow on Windows; use it to replay a failing seed).

#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <random>
#include <string>
#include <thread>
#include <vector>

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size);

namespace {

namespace fs = std::filesystem;
using Bytes = std::vector<std::uint8_t>;

Bytes read_file(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

// The input being executed, for the crash handler and the watchdog.
std::atomic<const Bytes*> g_current{nullptr};
std::atomic<std::uint64_t> g_started{0};   // runs started
std::atomic<std::uint64_t> g_finished{0};  // runs finished

void dump(const char* name) {
    // Plain C stdio: this runs in a signal handler or on the watchdog thread.
    const Bytes* b = g_current.load();
    if (b == nullptr) return;
    if (std::FILE* f = std::fopen(name, "wb")) {
        std::fwrite(b->data(), 1, b->size(), f);
        std::fclose(f);
    }
}

extern "C" void on_crash(int sig) {
    dump("crash-input");
    std::signal(sig, SIG_DFL);
    std::raise(sig);
}

void run(const Bytes& b) {
    g_current.store(&b);
    g_started.fetch_add(1);
    LLVMFuzzerTestOneInput(b.data(), b.size());
    g_finished.fetch_add(1);
}

void watchdog(std::uint64_t timeout_s) {
    std::uint64_t seen = 0;
    auto since = std::chrono::steady_clock::now();
    for (;;) {
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
        const std::uint64_t done = g_finished.load();
        if (done != seen || g_started.load() == done) {
            seen = done;
            since = std::chrono::steady_clock::now();
            continue;
        }
        if (std::chrono::steady_clock::now() - since > std::chrono::seconds(timeout_s)) {
            dump("timeout-input");
            std::fprintf(stderr, "timeout: one input ran longer than %llu s (saved to timeout-input)\n",
                         static_cast<unsigned long long>(timeout_s));
            std::fflush(stderr);
            std::_Exit(70);
        }
    }
}

// Tokens that reach deeper parser states than random bytes do.
const char* const DICTIONARY[] = {
    "{",
    "}",
    "[",
    "]",
    "\"",
    ":",
    ",",
    "\\u",
    "\\uD83D",
    "\\uDE00",
    "true",
    "false",
    "null",
    "-0",
    "1e308",
    "1e-400",
    "9223372036854775808",
    "\n",
    "position ",
    "startpos",
    "fen ",
    " moves ",
    "e2e4 ",
    "e1g1 ",
    "e1h1 ",
    "a7a8q ",
    "go ",
    "setoption name ",
    " value ",
    "UCI_Chess960",
    "Move Overhead",
    "Threads",
    "Ponder",
    "true",
    "set_personality json ",
    "{\"weights\":{\"mobility\":",
    "\"bot\":{",
    "eval_json ",
    "see ",
    "ponderhit",
    "stop",
    "isready",
    "ucinewgame",
    "8/8/8/8/8/8/8/8 w - - 0 1",
    "HFhf",
    "KQkq",
    " w ",
    " b ",
    "-",
    "depth ",
    "movetime ",
    "nodes ",
    "wtime ",
    "searchmoves ",
    "mate ",
    "multipv ",
};

class Mutator {
public:
    Mutator(std::uint64_t seed, std::size_t max_len) : rng_(seed), max_len_(max_len) {}

    Bytes mutate(const std::vector<Bytes>& corpus) {
        Bytes b = corpus[pick(corpus.size())];
        const int steps = 1 + static_cast<int>(pick(4));
        for (int i = 0; i < steps; ++i) step(b, corpus);
        if (b.size() > max_len_) b.resize(max_len_);
        return b;
    }

private:
    std::size_t pick(std::size_t n) { return n == 0 ? 0 : std::uniform_int_distribution<std::size_t>(0, n - 1)(rng_); }

    void step(Bytes& b, const std::vector<Bytes>& corpus) {
        switch (pick(7)) {
            case 0:  // flip a bit
                if (!b.empty()) b[pick(b.size())] ^= static_cast<std::uint8_t>(1u << pick(8));
                break;
            case 1:  // random byte inserted
                b.insert(b.begin() + static_cast<std::ptrdiff_t>(pick(b.size() + 1)),
                         static_cast<std::uint8_t>(pick(256)));
                break;
            case 2: {  // delete a range
                if (b.empty()) break;
                const std::size_t at = pick(b.size());
                const std::size_t len = 1 + pick(std::min<std::size_t>(16, b.size() - at));
                b.erase(b.begin() + static_cast<std::ptrdiff_t>(at), b.begin() + static_cast<std::ptrdiff_t>(at + len));
                break;
            }
            case 3: {  // duplicate a range
                if (b.empty()) break;
                const std::size_t at = pick(b.size());
                const std::size_t len = 1 + pick(std::min<std::size_t>(32, b.size() - at));
                const Bytes piece(b.begin() + static_cast<std::ptrdiff_t>(at),
                                  b.begin() + static_cast<std::ptrdiff_t>(at + len));
                b.insert(b.begin() + static_cast<std::ptrdiff_t>(pick(b.size() + 1)), piece.begin(), piece.end());
                break;
            }
            case 4: {  // splice with another input
                const Bytes& other = corpus[pick(corpus.size())];
                if (other.empty()) break;
                const std::size_t from = pick(other.size());
                b.resize(pick(b.size() + 1));
                b.insert(b.end(), other.begin() + static_cast<std::ptrdiff_t>(from), other.end());
                break;
            }
            case 5: {  // dictionary token
                const std::string tok = DICTIONARY[pick(std::size(DICTIONARY))];
                b.insert(b.begin() + static_cast<std::ptrdiff_t>(pick(b.size() + 1)), tok.begin(), tok.end());
                break;
            }
            default:  // overwrite a byte with an interesting value
                if (!b.empty()) {
                    static constexpr std::uint8_t interesting[] = {0, 0x7f, 0x80, 0xff, '0', '9', ' ', '\r'};
                    b[pick(b.size())] = interesting[pick(std::size(interesting))];
                }
                break;
        }
    }

    std::mt19937_64 rng_;
    std::size_t max_len_;
};

bool flag(const std::string& arg, const char* name, std::uint64_t& out) {
    const std::string prefix = std::string("-") + name + "=";
    if (arg.rfind(prefix, 0) != 0) return false;
    out = std::stoull(arg.substr(prefix.size()));
    return true;
}

}  // namespace

int main(int argc, char** argv) try {
    std::uint64_t runs = 0, seed = 1, max_len = 4096, timeout_s = 10, save_each = 0;
    std::vector<Bytes> corpus;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (flag(arg, "runs", runs) || flag(arg, "seed", seed) || flag(arg, "max_len", max_len) ||
            flag(arg, "timeout", timeout_s) || flag(arg, "save_each", save_each))
            continue;
        const fs::path p(arg);
        if (fs::is_directory(p)) {
            std::vector<fs::path> files;
            for (const auto& e : fs::directory_iterator(p))
                if (e.is_regular_file()) files.push_back(e.path());
            std::sort(files.begin(), files.end());  // deterministic order
            for (const auto& f : files) corpus.push_back(read_file(f));
        } else {
            corpus.push_back(read_file(p));
        }
    }
    if (corpus.empty()) corpus.emplace_back();

    for (int sig : {SIGABRT, SIGSEGV, SIGILL, SIGFPE}) std::signal(sig, on_crash);
    std::thread(watchdog, timeout_s).detach();

    for (const Bytes& b : corpus) run(b);
    std::cerr << "replayed " << corpus.size() << " inputs\n";

    Mutator mutator(seed, static_cast<std::size_t>(max_len));
    for (std::uint64_t r = 0; r < runs; ++r) {
        const Bytes b = mutator.mutate(corpus);
        if (save_each != 0) {
            std::ofstream out("current-input", std::ios::binary | std::ios::trunc);
            out.write(reinterpret_cast<const char*>(b.data()), static_cast<std::streamsize>(b.size()));
        }
        run(b);
        if ((r + 1) % 10000 == 0) std::cerr << "runs " << (r + 1) << "\n";
    }
    g_current.store(nullptr);
    std::cerr << "done: " << runs << " mutated runs, seed " << seed << "\n";
    return 0;
} catch (const std::exception& e) {
    // Bad command-line values (std::stoull) or unreadable inputs; target failures abort instead.
    std::cerr << "fuzz driver error: " << e.what() << "\n";
    return 2;
}
