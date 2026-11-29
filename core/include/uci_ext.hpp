#pragma once
// Standard UCI protocol plus single-line JSON extensions for coaching and bots.
//
// Extension commands (each answers with exactly one line "<keyword> <json>"):
//   eval_json [weighted]                    -> eval_json {EvalTrace}   (alias: trace)
//   perft <depth>                           -> perft {"depth","nodes","time_ms","nps"}
//   divide <depth>                          -> divide {"depth","nodes","moves":{uci:count}}
//   analyse [depth N] [movetime MS] [nodes N] [multipv K] [traces]
//                                           -> analysis {...candidates, complexity...}
//   analyze_move move <uci> [depth N] [multipv K] [movetime MS]
//                                           -> analyze_move {...best/played leaf traces, delta_trace...}
//   explain <uci> [depth N] [movetime MS]   -> explain {...user vs best, traces...}   (legacy)
//   set_personality json <compact-json>     -> personality {...full effective personality...}
//   d                                       -> fen <fen>
//   see <uci>                               -> see {"move","value"}      (static exchange evaluation)
//   allocs                                  -> allocs {"count"}          (heap allocations since start)
//   bench [depth N]                         -> bench {"depth","positions","nodes","time_ms","nps","per_position"}
//   book [elo N]                            -> book {"loaded","band","total","moves":[{"move","san","count"}]}
// Standard UCI also handled: go ponder + ponderhit, options Ponder, Move Overhead, Threads (1),
// UCI_LimitStrength + UCI_Elo (the bot model), UCI_Chess960.
// Failures answer with: error {"command": ..., "message": ...}

// The handlers live in several units: uci_ext.cpp (dispatch, options, go), uci_position.cpp (position, replay),
// uci_analysis.cpp (analyse, analyze_move, explain), uci_bot.cpp (set_personality, book, bot_sample) and
// uci_tools.cpp (evaluation, perft, see, bench). Parsing is in uci_parse.hpp, the analyses in analysis.hpp and the
// JSON writer in json_writer.hpp.

#include <atomic>
#include <cstdint>
#include <functional>
#include <istream>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <chess.hpp>

#include "analysis.hpp"
#include "book.hpp"
#include "bot_sampler.hpp"
#include "personality.hpp"
#include "search.hpp"

namespace regence {

#ifndef REGENCE_VERSION
#error "REGENCE_VERSION is defined by CMake from the VERSION file"
#endif
inline constexpr const char* ENGINE_NAME = "Regence " REGENCE_VERSION;
inline constexpr int PROTOCOL_VERSION = 1;  // wire protocol major version (ARCHITECTURE §6.2)
inline constexpr int PROTOCOL_MINOR = 3;    // 1: request ids (`id <n> <command>`), 2: motifs, 3: tablebase (§6)
inline constexpr std::uint64_t MAX_REQUEST_ID = (std::uint64_t{1} << 53U) - 1;  // exact in every JSON reader
inline constexpr const char* ENGINE_AUTHOR = "Regence Engine Authors";
inline constexpr std::size_t DEFAULT_HASH_MB = 16;
inline constexpr int BENCH_DEFAULT_DEPTH = 10;
inline constexpr int BENCH_MAX_DEPTH = 20;
inline constexpr long long DEFAULT_MOVE_OVERHEAD_MS = 10;
inline constexpr long long MAX_MOVE_OVERHEAD_MS = 5000;
inline constexpr int MAX_TB_PIECES = 7;  // SyzygyProbeLimit range: 0..7 pieces

class UciEngine {
public:
    // `hash_mb`: the transposition table size before any `setoption name Hash` (the fuzz target uses 1 MB).
    explicit UciEngine(std::size_t hash_mb = DEFAULT_HASH_MB);
    ~UciEngine();

    // Reads commands until EOF or `quit`.
    void loop(std::istream& in);

    // Handles one command line. Returns false when the engine should exit.
    bool handle(const std::string& line);

private:
    void cmd_uci();
    void cmd_setoption(const std::vector<std::string>& tokens);
    void cmd_position(const std::vector<std::string>& tokens);
    void cmd_replay(const std::vector<std::string>& tokens);
    void cmd_eval_params(const std::vector<std::string>& tokens);
    void cmd_eval_coeffs();
    bool read_start_position(const std::vector<std::string>& tokens, const char* command, std::size_t& i,
                             chess::Board& b);
    void cmd_go(const std::vector<std::string>& tokens);
    void cmd_analyse(const std::vector<std::string>& tokens);
    void cmd_explain(const std::vector<std::string>& tokens);
    void cmd_analyze_move(const std::vector<std::string>& tokens);
    void cmd_motifs(const std::vector<std::string>& tokens);
    void cmd_set_personality(const std::string& line);
    void cmd_eval_json(const std::vector<std::string>& tokens);
    void cmd_perft(const std::vector<std::string>& tokens, bool divide);
    void cmd_see(const std::vector<std::string>& tokens);
    void cmd_bench(const std::vector<std::string>& tokens);
    void cmd_book(const std::vector<std::string>& tokens);
    void cmd_bot_sample(const std::vector<std::string>& tokens);
    // Bot mode: answers `go` from the human book when the position is in it; true when it did.
    bool play_book_move();

    void launch(std::function<void()> job);
    void wait_search();
    void emit(const std::string& line);
    void emit_error(const std::string& command, const std::string& message);
    void reseed();

    // UCI text of a move: king-takes-rook castling when UCI_Chess960 is on, e1g1-style otherwise.
    [[nodiscard]] std::string move_str(const chess::Move& m) const;

    chess::Board board_;
    Searcher searcher_;
    Personality personality_;
    Book book_;
    int multipv_ = 1;
    int threads_ = 1;  // Lazy SMP threads for `go` (analysis commands stay single-threaded)
    std::size_t hash_mb_ = DEFAULT_HASH_MB;
    long long move_overhead_ = DEFAULT_MOVE_OVERHEAD_MS;
    bool chess960_ = false;

    std::thread worker_;
    std::atomic<bool> stop_requested_{false};
    std::atomic<bool> infinite_running_{false};
    std::atomic<bool> ponder_running_{false};  // `go ponder` is running and has not seen ponderhit
    std::mutex out_mutex_;
    BotRng rng_;  // the bot's stream (§5.5): one draw per bot move
};

// Leaf count of the legal move tree to `depth` (exposed for reuse and testing).
[[nodiscard]] std::uint64_t perft(chess::Board& board, int depth);

}  // namespace regence
