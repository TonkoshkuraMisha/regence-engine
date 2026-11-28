// Fuzz target: the command handler (UciEngine::handle), fed one input line by line.
//
// Each input is a small script of protocol commands run against a fresh engine. Commands whose cost
// depends on an unbounded argument are kept cheap so that one input never runs for seconds:
//   - `go` gets a trailing `depth 1` (the last depth wins) and loses `infinite`, `ponder` and `perft`;
//   - perft-like commands and searches with their own limits (analyse, analyze_move, explain, bench)
//     are skipped, as are `setoption name Hash` (allocation size) and `quit`;
//   - a request id prefix (`id <n> <command>`) is kept and the same rules apply to <command>.
// Protocol output is discarded. A crash, an abort or (in a sanitizer build) a memory error is a finding.

#include <cstddef>
#include <cstdint>
#include <iostream>
#include <sstream>
#include <streambuf>
#include <string>
#include <vector>

#include "uci_ext.hpp"

namespace {

class NullBuffer : public std::streambuf {
protected:
    int_type overflow(int_type c) override { return traits_type::not_eof(c); }
    std::streamsize xsputn(const char*, std::streamsize n) override { return n; }
};

std::string lower(std::string s) {
    for (char& c : s)
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    return s;
}

std::vector<std::string> words(const std::string& line) {
    std::istringstream in(line);
    std::vector<std::string> out;
    for (std::string w; in >> w;) out.push_back(w);
    return out;
}

// `line` after its first two words and the blanks around them (the raw text, so a JSON payload keeps its spaces).
std::string after_two_words(const std::string& line) {
    std::size_t i = 0;
    const auto blank = [&](std::size_t k) { return line[k] == ' ' || line[k] == '\t' || line[k] == '\r'; };
    for (int n = 0; n < 2; ++n) {
        while (i < line.size() && blank(i)) ++i;
        while (i < line.size() && !blank(i)) ++i;
    }
    while (i < line.size() && blank(i)) ++i;
    return line.substr(i);
}

// The line to run instead of `line`, or an empty string to skip it.
std::string tame(const std::string& line) {
    const auto w = words(line);
    if (w.empty()) return line;
    const std::string cmd = lower(w[0]);
    // A request id prefix (`id <n> <command>`) runs <command>: tame it the same way, keep the prefix.
    if (cmd == "id" && w.size() >= 3) {
        const std::string rest = tame(after_two_words(line));
        return rest.empty() ? std::string() : "id " + w[1] + " " + rest;
    }
    if (cmd == "quit" || cmd == "perft" || cmd == "divide" || cmd == "bench" || cmd == "analyse" || cmd == "analyze" ||
        cmd == "analyze_move" || cmd == "explain")
        return {};
    if (cmd == "setoption" && lower(line).find("hash") != std::string::npos) return {};
    if (cmd == "go") {
        std::string out = "go";
        for (std::size_t i = 1; i < w.size(); ++i) {
            const std::string k = lower(w[i]);
            if (k == "perft") return {};
            if (k == "infinite" || k == "ponder") continue;
            out += ' ' + w[i];
        }
        return out + " depth 1";
    }
    return line;
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static NullBuffer null_buffer;
    std::streambuf* const saved = std::cout.rdbuf(&null_buffer);
    {
        regence::UciEngine engine(1);  // 1 MB from the start: a 16 MB table per input dominated the run time
        std::istringstream script(std::string(reinterpret_cast<const char*>(data), size));
        for (std::string line; std::getline(script, line);) {
            const std::string run = tame(line);
            if (!run.empty()) engine.handle(run);
        }
        engine.handle("stop");  // joins a running search before the engine is destroyed
    }
    std::cout.rdbuf(saved);
    return 0;
}
